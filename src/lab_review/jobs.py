import asyncio
import math
from collections.abc import Iterator
from dataclasses import dataclass, replace

from .analysis import Context, default_registry
from .executor import Executor
from .intake import MemorySubmissions
from .models import AnalysisReport, Assignment, Submission
from .process import run_process
from .similarity import SimilarityAnalyzer
from .storage import AnalysisJob, SQLiteStore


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
    return replace(report, config_hash=job.config_hash)


def config_for(
    assignment: Assignment,
    timeout: float,
    threshold: float,
    plugins: list[str],
    candidates: Iterator[Submission],
) -> dict:
    if not math.isfinite(timeout) or timeout <= 0 or not 0 <= threshold <= 1:
        raise ValueError("Проверьте тайм-аут и порог")
    return {
        "template": assignment.template, "timeout": float(timeout), "threshold": float(threshold),
        "plugins": sorted(set(plugins)),
        "candidate_ids": sorted(item.submission_id for item in candidates),
    }


class JobRunner:
    def __init__(self, store: SQLiteStore) -> None:
        self.store = store

    def request(self, job: AnalysisJob) -> Request:
        submission = self.store.get_submission(job.submission_id)
        if submission is None or submission.content_hash != job.submission_hash:
            raise ValueError("Сдача задания отсутствует или изменилась")
        candidates = tuple(
            item for identifier in job.config["candidate_ids"]
            if (item := self.store.get_submission(identifier)) is not None
        )
        return Request(job, submission, candidates)

    async def work(self, job_ids: list[str], concurrency: int, queue_limit: int) -> list[AnalysisJob]:
        async with Executor[AnalysisReport](concurrency, queue_limit) as executor:
            semaphore = asyncio.Semaphore(concurrency + queue_limit)

            async def run(job_id: str) -> None:
                async with semaphore:
                    await self._run(executor, job_id)

            async with asyncio.TaskGroup() as group:
                for job_id in job_ids:
                    group.create_task(run(job_id))
        return [self.store.get_job(job_id) for job_id in job_ids]

    async def _run(self, executor: Executor[AnalysisReport], job_id: str) -> None:
        original = self.store.get_job(job_id)
        job = None

        async def run() -> AnalysisReport | None:
            nonlocal job
            job = self.store.start(job_id)
            if job is None:
                return None
            return await run_process(
                analyze_request, self.request(job),
                cancelled=lambda: self.store.get_job(job_id).status == "cancelled",
            )

        result = await executor.submit_wait(job_id, run, original.config["timeout"])
        if job is None:
            return
        if result.status == "cancelled":
            self.store.cancel(job_id)
        elif result.value is not None:
            self.store.save_success(job, result.value, result.duration_ms)
        else:
            self.store.save_failure(job, result.duration_ms, result.error_code or "analyzer_error")
