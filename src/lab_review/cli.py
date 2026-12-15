import argparse
import asyncio
import json
import sqlite3
from contextlib import nullcontext
import sys
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from .analysis import default_registry, load_assignments
from .intake import JSONLSource, MemorySubmissions, import_submissions
from .jobs import JobRunner, config_for
from .models import Assignment, SubmissionError, parse_submission
from .reliability import RetryPolicy
from .similarity import DEFAULT_THRESHOLDS, SimilarityAnalyzer
from .storage import SQLiteStore


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("Ожидается положительное число")
    return number


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser()
    root.add_argument("--db", type=Path)
    commands = root.add_subparsers(dest="command", required=True)
    importer = commands.add_parser("import")
    importer.add_argument("file", type=Path)
    submit = commands.add_parser("submit")
    submit.add_argument("file", type=Path)
    analyze = commands.add_parser("analyze")
    analyze.add_argument("submission_id")
    analyze.add_argument("--analyzer", default="length")
    analyze.add_argument("--assignments", type=Path)
    analyze.add_argument("--plugin", action="append", default=[])
    analyze.add_argument("--key")
    analyze.add_argument("--timeout", type=float, default=5)
    analyze.add_argument("--threshold", type=float)
    analyze.add_argument("--enqueue-only", action="store_true")
    analyze.add_argument("--queue-limit", type=positive)
    analyze.add_argument("--max-attempts", type=positive, default=3)
    analyze.add_argument("--backoff", type=float, default=.05)
    analyze.add_argument("--jitter", type=float, default=.02)
    for name in ("work", "recover"):
        worker = commands.add_parser(name)
        worker.add_argument("--limit", type=positive, default=20)
        worker.add_argument("--concurrency", type=positive, default=3)
        worker.add_argument("--queue-limit", type=positive, default=6)
    commands.add_parser("diagnostics")
    for name in ("status", "report", "cancel"):
        command = commands.add_parser(name)
        command.add_argument("job_id")
    return root


def execute(args: argparse.Namespace) -> object:
    if args.command == "import":
        repository = SQLiteStore(args.db) if args.db else MemorySubmissions()
        with JSONLSource(args.file) as source:
            return import_submissions(source, repository)

    store = SQLiteStore(args.db or Path("lab-review.sqlite"))
    runner = JobRunner(store, log=lambda line: print(line, file=sys.stderr, flush=True))
    if args.command == "submit":
        submission, duplicate = store.accept(parse_submission(args.file.read_bytes()))
        return {"submission_id": submission.submission_id, "duplicate": duplicate}
    if args.command == "analyze":
        submission = store.get_submission(args.submission_id)
        if submission is None:
            raise ValueError(f"Сдача не найдена: {args.submission_id}")
        registry = default_registry(args.plugin)
        if args.analyzer not in (*registry.factories, "tokens", "ast"):
            raise ValueError(f"Неизвестный анализатор: {args.analyzer}")
        assignments = load_assignments(args.assignments) if args.assignments else {}
        assignment = assignments.get(submission.assignment_id, Assignment(submission.assignment_id))
        threshold = args.threshold if args.threshold is not None else DEFAULT_THRESHOLDS.get(args.analyzer, .25)
        candidates = iter(())
        if args.analyzer in {"tokens", "ast"}:
            candidates = (
                item for item in store.list_submissions()
                if item.assignment_id == submission.assignment_id and item.student_id != submission.student_id
            )
        factory = registry.factories.get(args.analyzer, SimilarityAnalyzer)
        policy = RetryPolicy(args.max_attempts, args.backoff, args.jitter)
        config = config_for(
            assignment, args.timeout, threshold, args.plugin, candidates,
            policy, getattr(factory, "version", None),
        )
        key = args.key if args.key is not None else uuid4().hex
        with nullcontext() if args.enqueue_only else store.worker_lock():
            if not args.enqueue_only:
                runner.recover()
            job = store.enqueue(submission, args.analyzer, config, key, args.queue_limit)
            if args.enqueue_only or job.status != "queued":
                return asdict(job)
            return asdict(asyncio.run(runner.work([job.job_id], 1, 1))[0])
    if args.command in {"work", "recover"}:
        with store.worker_lock():
            recovery = runner.recover()
            jobs = [
                asdict(job) for job in asyncio.run(
                    runner.work(store.queued(args.limit), args.concurrency, args.queue_limit)
                )
            ]
        return jobs if args.command == "work" else {**recovery, "jobs": jobs}
    if args.command == "diagnostics":
        return store.diagnostics()
    job = store.get_job(args.job_id)
    if args.command == "status":
        return {"job": asdict(job), "attempts": store.attempts(job.job_id)}
    if args.command == "cancel":
        return {"job_id": job.job_id, "cancelled": store.cancel(job.job_id)}
    report = store.get_report(job.job_id)
    if report is None:
        raise ValueError("Отчёт ещё не готов")
    return {"report_id": job.job_id, "report": asdict(report)}


def main() -> None:
    try:
        result = execute(parser().parse_args())
    except SubmissionError as error:
        print(json.dumps({"error": error.as_dict()}, ensure_ascii=False))
        raise SystemExit(2) from None
    except (ValueError, OSError, sqlite3.Error) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        raise SystemExit(2) from None
    except ExceptionGroup:
        print(json.dumps({"error": "Ошибка работы исполнителя. Проверьте состояние задания"}, ensure_ascii=False))
        raise SystemExit(2) from None
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
