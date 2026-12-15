import asyncio
import json
import subprocess
import sys
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from unittest.mock import patch

from lab_review.executor import TransientFailure
from lab_review.jobs import JobRunner, config_for
from lab_review.models import AnalysisReport, Assignment, SubmissionError, parse_submission
from lab_review.reliability import RetryPolicy
from lab_review.storage import SQLiteStore
from test_intake import FIRST


class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "database.sqlite"
        self.store = SQLiteStore(self.path)
        self.submission = replace(parse_submission(FIRST), code="secret-submission")
        self.store.accept(self.submission)

    def job(self, key, attempts=3):
        config = config_for(
            Assignment("lab-example"), 5, .25, [], iter(()), RetryPolicy(attempts, 0, 0), "1",
        )
        return self.store.enqueue(self.submission, "length", config, key)

    def test_jitter_is_injected_and_backoff_increases(self):
        policy = RetryPolicy(4, 2, .5)
        reference = datetime.now(timezone.utc)
        first = datetime.fromisoformat(policy.schedule(1, lambda: .5))
        third = datetime.fromisoformat(policy.schedule(3, lambda: .5))
        self.assertAlmostEqual((first - reference).total_seconds(), 2.25, delta=.02)
        self.assertAlmostEqual((third - first).total_seconds(), 6, delta=.02)

    def test_transient_exhaustion_permanent_failure_and_secret_free_logs(self):
        transient, permanent, healthy = (self.job(key) for key in ("secret-key", "bad", "healthy"))
        messages = []

        async def sample(operation, request, **kwargs):
            if request.job.job_id == transient.job_id:
                raise TransientFailure("dependency_unavailable")
            if request.job.job_id == permanent.job_id:
                raise ValueError("secret-submission secret-token")
            return AnalysisReport(request.submission.submission_id, request.job.analyzer_id, "1")

        with patch("lab_review.jobs.run_process", side_effect=sample):
            result = asyncio.run(
                JobRunner(self.store, log=messages.append, draw=lambda: 0).work(
                    [item.job_id for item in (transient, permanent, healthy)], 2, 1,
                )
            )
        self.assertEqual([(job.status, job.attempt_no) for job in result], [
            ("failed", 3), ("failed", 1), ("succeeded", 1),
        ])
        self.assertEqual([attempt["error_code"] for attempt in self.store.attempts(transient.job_id)],
                         ["dependency_unavailable"] * 3)
        self.assertEqual(self.store.diagnostics()["retries"], 2)
        text = "\n".join(messages)
        for secret in ("secret-submission", "secret-token", "secret-key"):
            self.assertNotIn(secret, text)
        self.assertEqual(
            set(json.loads(messages[0])),
            {"correlation_id", "job_id", "attempt_no", "status", "duration_ms", "error_code", "analyzer_version"},
        )

    def crash(self, job_id, point):
        source = dedent("""
            import asyncio, os, sys
            from lab_review.jobs import JobRunner
            from lab_review.storage import SQLiteStore

            store = SQLiteStore(sys.argv[1])
            def crash(point):
                if point == sys.argv[3]:
                    os._exit(73)

            with store.worker_lock():
                asyncio.run(JobRunner(store, checkpoint=crash).work([sys.argv[2]], 1, 1))
        """)
        process = subprocess.run(
            [sys.executable, "-c", source, str(self.path), job_id, point],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(process.returncode, 73, process.stderr)

    def test_crash_before_commit_and_after_commit(self):
        first, second = self.job("first"), self.job("second")
        self.crash(first.job_id, "before_save")
        self.crash(second.job_id, "after_save")
        self.assertIsNone(self.store.get_report(first.job_id))
        saved = self.store.get_report(second.job_id)
        self.assertIsNotNone(saved)
        process = subprocess.run(
            [sys.executable, "-m", "lab_review.cli", "--db", str(self.path), "recover"],
            capture_output=True, text=True, check=True, timeout=15,
        )
        recovery = json.loads(process.stdout)
        self.assertEqual((recovery["requeued"], recovery["acknowledged"]), (1, 1))
        self.assertEqual([attempt["status"] for attempt in self.store.attempts(first.job_id)],
                         ["interrupted", "succeeded"])
        self.assertEqual(len(self.store.attempts(second.job_id)), 1)
        self.assertEqual(self.store.get_report(second.job_id), saved)
        self.assertEqual(JobRunner(self.store).recover(), {"requeued": 0, "exhausted": 0, "acknowledged": 0})

    def test_no_retry_after_last_interrupted_attempt(self):
        last = self.job("last", attempts=1)
        self.store.start(last.job_id)
        recovery = JobRunner(self.store).recover()
        self.assertEqual(recovery["exhausted"], 1)
        self.assertEqual(self.store.get_job(last.job_id).status, "failed")
        self.assertEqual(self.store.attempts(last.job_id)[0]["status"], "interrupted")

    def test_worker_and_recovery_cannot_run_together(self):
        with self.store.worker_lock(), self.assertRaisesRegex(ValueError, "уже запущены"):
            with SQLiteStore(self.path).worker_lock():
                self.fail("Получена вторая блокировка")

    def test_existing_job_key_survives_release_defaults(self):
        config = config_for(
            Assignment("lab-example"), 5, .25, [], iter(()), RetryPolicy(), "1",
        )
        old = {key: value for key, value in config.items() if key not in {"retry", "analyzer_version"}}
        job = self.store.enqueue(self.submission, "length", old, "existing")
        repeated = self.store.enqueue(self.submission, "length", config, "existing")
        self.assertEqual(job, repeated)
        changed = {**config, "retry": {"max_attempts": 2, "backoff": .05, "jitter": .02}}
        with self.assertRaises(SubmissionError):
            self.store.enqueue(self.submission, "length", changed, "existing")
