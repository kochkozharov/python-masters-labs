import asyncio
import math
from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from uuid import uuid4

from .analysis import Context, default_registry
from .executor import Executor
from .intake import JSONLSource, MemorySubmissions, import_submissions
from .models import AnalysisReport, Assignment, Submission, fingerprint
from .process import run_process
from .similarity import DEFAULT_THRESHOLDS, SimilarityAnalyzer


@dataclass(frozen=True)
class AnalysisJob:
    job_id: str
    idempotency_key: str
    submission_id: str
    submission_hash: str
    analyzer_id: str
    config_hash: str
    config: dict
    status: str
    attempt_no: int
    created_at: str
    updated_at: str
    error_code: str | None


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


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


async def batch(args) -> list[dict]:
    repository = MemorySubmissions()
    with JSONLSource(args.file) as source:
        imported = import_submissions(source, repository)
    if imported["errors"]:
        raise ValueError(imported["errors"])
    submissions = [
        repository.get_submission(submission_id)
        for submission_id in args.submission_ids
    ]
    if any(submission is None for submission in submissions):
        raise ValueError("Сдача не найдена")
    requests = []
    for submission in submissions:
        config = config_for(
            Assignment(submission.assignment_id), args.timeout,
            DEFAULT_THRESHOLDS.get(args.analyzer, .25), [], iter(submissions),
        )
        job_id = uuid4().hex
        stamp = now()
        job = AnalysisJob(
            job_id, job_id, submission.submission_id, submission.content_hash,
            args.analyzer, fingerprint(config), config, "queued", 0, stamp, stamp, None,
        )
        requests.append(Request(job, submission, tuple(submissions)))

    async with Executor(args.concurrency, args.queue_limit) as executor:
        async def run(request: Request) -> dict:
            async def analyze() -> AnalysisReport:
                return await run_process(analyze_request, request)
            result = await executor.submit_wait(request.job.job_id, analyze, args.timeout)
            return asdict(replace(
                request.job, status=result.status, attempt_no=1, updated_at=now(),
                error_code=result.error_code,
            ))

        return await asyncio.gather(*(run(request) for request in requests))
