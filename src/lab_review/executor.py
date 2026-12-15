import asyncio
import math
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import perf_counter
from typing import Generic, Self, TypeVar


Value = TypeVar("Value")


class QueueFull(RuntimeError):
    pass


class TransientFailure(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Result(Generic[Value]):
    status: str
    value: Value | None = None
    error_code: str | None = None
    duration_ms: int = 0


@dataclass
class Work(Generic[Value]):
    job_id: str
    operation: Callable[[], Awaitable[Value]]
    timeout: float
    future: asyncio.Future[Result[Value]]


class Executor(Generic[Value]):
    def __init__(self, concurrency_limit: int, queue_limit: int) -> None:
        if concurrency_limit < 1 or queue_limit < 1:
            raise ValueError("Лимиты должны быть положительными")
        self.concurrency_limit = concurrency_limit
        self.queue_limit = queue_limit
        self.pending: deque[Work[Value]] = deque()
        self.running: dict[str, asyncio.Task] = {}
        self.jobs: dict[str, Work[Value]] = {}
        self.ready = asyncio.Event()
        self.space = asyncio.Event()
        self.space.set()
        self.workers: list[asyncio.Task] = []
        self.closed = False

    async def __aenter__(self) -> Self:
        self.workers = [asyncio.create_task(self._worker()) for _ in range(self.concurrency_limit)]
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.closed = True
        self.space.set()
        if exc[0] is not None:
            for job_id in tuple(self.jobs):
                self.cancel(job_id)
        self.ready.set()
        await asyncio.gather(*self.workers)

    def submit(
        self, job_id: str, operation: Callable[[], Awaitable[Value]], timeout: float,
    ) -> asyncio.Future[Result[Value]]:
        if not self.workers or self.closed:
            raise RuntimeError("Исполнитель закрыт")
        if job_id in self.jobs:
            raise ValueError("Задание уже в исполнителе")
        if len(self.pending) >= self.queue_limit:
            raise QueueFull("Очередь заполнена")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Тайм-аут должен быть положительным")
        future = asyncio.get_running_loop().create_future()
        work = Work(job_id, operation, timeout, future)
        self.jobs[job_id] = work
        self.pending.append(work)
        if len(self.pending) == self.queue_limit:
            self.space.clear()
        self.ready.set()
        return future

    async def submit_wait(
        self, job_id: str, operation: Callable[[], Awaitable[Value]], timeout: float,
    ) -> Result[Value]:
        while True:
            await self.space.wait()
            try:
                future = self.submit(job_id, operation, timeout)
            except QueueFull:
                continue
            return await future

    def cancel(self, job_id: str) -> bool:
        work = self.jobs.get(job_id)
        if work is None:
            return False
        if job_id in self.running:
            self.running[job_id].cancel()
        else:
            self.pending.remove(work)
            self.space.set()
            self._finish(work, Result("cancelled", error_code="cancelled"))
        return True

    def _finish(self, work: Work[Value], result: Result[Value]) -> None:
        self.jobs.pop(work.job_id)
        if not work.future.done():
            work.future.set_result(result)

    async def _run(self, work: Work[Value]) -> Result[Value]:
        start = perf_counter()
        status, value, error_code = "succeeded", None, None
        try:
            value = await asyncio.wait_for(work.operation(), timeout=work.timeout)
        except TimeoutError:
            status, error_code = "failed", "timeout"
        except TransientFailure as error:
            status, error_code = "failed", error.code
        except asyncio.CancelledError:
            raise
        except Exception:
            status, error_code = "failed", "analyzer_error"
        return Result(status, value, error_code, round((perf_counter() - start) * 1000))

    async def _worker(self) -> None:
        while True:
            if not self.pending:
                if self.closed:
                    return
                self.ready.clear()
                await self.ready.wait()
                continue
            work = self.pending.popleft()
            self.space.set()
            task = asyncio.create_task(self._run(work))
            self.running[work.job_id] = task
            try:
                result = await task
            except asyncio.CancelledError:
                worker = asyncio.current_task()
                if worker is not None and worker.cancelling():
                    raise
                result = Result("cancelled", error_code="cancelled")
            finally:
                del self.running[work.job_id]
            self._finish(work, result)
