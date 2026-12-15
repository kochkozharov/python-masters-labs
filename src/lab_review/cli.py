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
from .storage import SQLiteStore, copy_database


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
    decide = commands.add_parser("decide")
    decide.add_argument("job_id")
    decide.add_argument("--teacher-id", required=True)
    decide.add_argument("outcome", choices=("no_issue", "needs_clarification", "policy_violation"))
    decide.add_argument("--rationale", default="")
    student = commands.add_parser("student-report")
    student.add_argument("job_id")
    student.add_argument("--student-id", required=True)
    for name in ("backup", "restore"):
        command = commands.add_parser(name)
        command.add_argument("file", type=Path)
    return root


def execute(args: argparse.Namespace) -> object:
    if args.command == "import":
        repository = SQLiteStore(args.db) if args.db else MemorySubmissions()
        with JSONLSource(args.file) as source:
            return import_submissions(source, repository)

    database = args.db or Path("lab-review.sqlite")
    if args.command in {"backup", "restore"}:
        source, destination = (database, args.file) if args.command == "backup" else (args.file, database)
        copy_database(source, destination)
        return {"source": str(source), "destination": str(destination)}

    store = SQLiteStore(database)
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
    if args.command == "decide":
        return asdict(store.decide(args.job_id, args.teacher_id, args.outcome, args.rationale))
    if args.command == "student-report":
        return student_report(store, args.job_id, args.student_id)
    job = store.get_job(args.job_id)
    if args.command == "status":
        return {"job": asdict(job), "attempts": store.attempts(job.job_id)}
    if args.command == "cancel":
        return {"job_id": job.job_id, "cancelled": store.cancel(job.job_id)}
    report = store.get_report(job.job_id)
    if report is None:
        raise ValueError("Отчёт ещё не готов")
    return {
        "report_id": job.job_id, "report": asdict(report),
        "decisions": [asdict(decision) for decision in store.decisions(job.job_id)],
    }


def student_report(store: SQLiteStore, job_id: str, student_id: str) -> dict:
    try:
        job = store.get_job(job_id)
    except ValueError:
        raise ValueError("Отчёт недоступен") from None
    submission = store.get_submission(job.submission_id)
    report = store.get_report(job_id)
    if submission is None or submission.student_id != student_id or report is None:
        raise ValueError("Отчёт недоступен")
    return {
        "report_id": job_id,
        "submission_id": report.submission_id,
        "review_required": report.review_required,
        "rubric_feedback": [asdict(item) for item in report.rubric_feedback],
        "similarity": [
            {
                "score": item.score, "explanation": item.explanation,
                "evidence": [asdict(row) for row in item.evidence if row.submission_id == job.submission_id],
            }
            for item in report.similarity
        ],
        "decisions": [
            {"outcome": decision.outcome, "rationale": decision.rationale, "created_at": decision.created_at}
            for decision in store.decisions(job_id)
        ],
    }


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
