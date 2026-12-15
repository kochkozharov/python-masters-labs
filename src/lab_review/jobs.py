import asyncio
import math
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, replace
from random import random

from .analysis import Context, default_registry
from .executor import Executor
from .intake import MemorySubmissions
from .models import AnalysisReport, Assignment, Submission
from .process import run_process
from .reliability import TRANSIENT_CODES, RetryPolicy, log_event
from .similarity import SimilarityAnalyzer
from .storage import AnalysisJob, SQLiteStore, now


@dataclass(frozen=True)
class Request:
    job: AnalysisJob
    submission: Submission
    candidates: tuple[Submission, ...]


def analyze_request(request: Request) -> AnalysisReport:
    job, submission = request.job, request.submission
    repository = MemorySubmissions()
    repository.accept(submission)
    for item in request.candidates:
        repository.accept(item)
    assignment = Assignment(submission.assignment_id, tuple(job.config["template"]))
    registry = default_registry(job.config["plugins"])
    for method in ("tokens", "ast"):
        registry.register(
            method,
            lambda method=method: SimilarityAnalyzer(
                method, lambda: iter(request.candidates), job.config["threshold"],
            ),
        )
    report = registry.run(job.analyzer_id, submission, Context(assignment, repository))
    version = job.config.get("analyzer_version")
    if version is not None and version != report.analyzer_version:
        raise ValueError("Версия анализатора изменилась")
    return replace(report, config_hash=job.config_hash)


def config_for(
    assignment: Assignment,
    timeout: float,
    threshold: float,
    plugins: list[str],
    candidates: Iterator[Submission],
    retry: RetryPolicy,
    analyzer_version: str | None,
) -> dict:
    if not math.isfinite(timeout) or timeout <= 0 or not 0 <= threshold <= 1:
        raise ValueError("Проверьте тайм-аут и порог")
    return {
        "template": assignment.template, "timeout": float(timeout), "threshold": float(threshold),
        "plugins": sorted(set(plugins)), "candidate_ids": sorted(item.submission_id for item in candidates),
        "retry": asdict(retry), "analyzer_version": analyzer_version,
    }


class JobRunner:
    def __init__(
        self,
        store: SQLiteStore,
        log: Callable[[str], None] | None = None,
        draw: Callable[[], float] = random,
        checkpoint: Callable[[str], None] | None = None,
    ) -> None:
        self.store = store
        self.log = log
        self.draw = draw
        self.checkpoint = checkpoint

    def _emit(
        self, job: AnalysisJob, status: str, duration_ms: int = 0, error_code: str | None = None,
        version: str | None = None,
    ) -> None:
        if self.log is not None:
            self.log(log_event(job, status, duration_ms, error_code, version or job.config.get("analyzer_version")))

    def _checkpoint(self, name: str) -> None:
        if self.checkpoint is not None:
            self.checkpoint(name)

    def request(self, job: AnalysisJob) -> Request:
        submission = self.store.get_submission(job.submission_id)
        if submission is None or submission.content_hash != job.submission_hash:
            raise ValueError("Сдача задания отсутствует или изменилась")
        candidates = tuple(
            item for identifier in job.config["candidate_ids"]
            if (item := self.store.get_submission(identifier)) is not None
        )
        return Request(job, submission, candidates)

    def recover(self) -> dict:
        running, unconfirmed = self.store.interrupted()
        requeued = exhausted = acknowledged = 0
        for job in running:
            policy = RetryPolicy.from_config(job.config)
            retry = job.attempt_no < policy.max_attempts
            changed = self.store.save_failure(job, 0, "interrupted", now() if retry else None)
            if changed:
                requeued += retry
                exhausted += not retry
                self._emit(job, "retry_scheduled" if retry else "failed", error_code="interrupted")
        for job in unconfirmed:
            if self.store.acknowledge(job.job_id):
                acknowledged += 1
                report = self.store.get_report(job.job_id)
                self._emit(job, "acknowledged", version=report.analyzer_version)
        return {"requeued": requeued, "exhausted": exhausted, "acknowledged": acknowledged}

    async def work(self, job_ids: list[str], concurrency: int, queue_limit: int) -> list[AnalysisJob]:
        async with Executor[AnalysisReport | None](concurrency, queue_limit) as executor:
            semaphore = asyncio.Semaphore(concurrency + queue_limit)

            async def run(job_id: str) -> None:
                while True:
                    original = self.store.get_job(job_id)
                    if original.status != "queued":
                        return
                    if (delay := self.store.retry_delay(job_id)) > 0:
                        await asyncio.sleep(min(delay, .1))
                        continue
                    async with semaphore:
                        retry = await self._run(executor, original)
                    if not retry:
                        return

            async with asyncio.TaskGroup() as group:
                for job_id in job_ids:
                    group.create_task(run(job_id))
        return [self.store.get_job(job_id) for job_id in job_ids]

    async def _run(self, executor: Executor[AnalysisReport | None], original: AnalysisJob) -> bool:
        job_id = original.job_id
        job = None

        async def run() -> AnalysisReport | None:
            nonlocal job
            job = self.store.start(job_id)
            if job is None:
                return None
            self._emit(job, "running")
            return await run_process(
                analyze_request, self.request(job),
                cancelled=lambda: self.store.get_job(job_id).status == "cancelled",
            )

        result = await executor.submit_wait(job_id, run, original.config["timeout"])
        if job is None:
            return False
        if result.status == "cancelled":
            self.store.cancel(job_id)
            self._emit(job, "cancelled", result.duration_ms, "cancelled")
            return False
        if result.value is not None:
            self._checkpoint("before_save")
            if self.store.save_success(job, result.value, result.duration_ms):
                self._checkpoint("after_save")
                self.store.acknowledge(job_id)
                self._emit(job, "succeeded", result.duration_ms, version=result.value.analyzer_version)
            return False

        code = result.error_code if result.error_code in TRANSIENT_CODES else "analyzer_error"
        policy = RetryPolicy.from_config(job.config)
        retry = policy.should_retry(job.attempt_no, code)
        due_at = policy.schedule(job.attempt_no, self.draw) if retry else None
        if self.store.save_failure(job, result.duration_ms, code, due_at):
            self._emit(job, "retry_scheduled" if retry else "failed", result.duration_ms, code)
            return retry
        return False
