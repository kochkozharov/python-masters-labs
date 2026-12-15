import json
import sqlite3
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from lab_review.intake import MemorySubmissions
from lab_review.models import AnalysisReport, SubmissionError, parse_submission
from lab_review.storage import SQLiteStore
from test_intake import DATA, FIRST


class StoreTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "database.sqlite"
        self.store = SQLiteStore(self.path)
        self.submission = parse_submission(FIRST)

    def test_submission_contract(self):
        for store in (MemorySubmissions(), self.store):
            with self.subTest(store=type(store).__name__):
                self.assertEqual(store.accept(self.submission), (self.submission, False))
                self.assertEqual(store.accept(self.submission), (self.submission, True))
                with self.assertRaises(SubmissionError):
                    store.accept(replace(self.submission, text="новый текст"))
                self.assertEqual(store.get_submission(self.submission.submission_id), self.submission)

    def job(self):
        self.store.accept(self.submission)
        return self.store.enqueue(self.submission, "length", {"timeout": 1}, "one")

    def test_idempotency_and_conflict(self):
        job = self.job()
        duplicate = self.store.enqueue(self.submission, "length", {"timeout": 1}, "one")
        self.assertEqual(duplicate.job_id, job.job_id)
        with self.assertRaises(SubmissionError) as caught:
            self.store.enqueue(self.submission, "length", {"timeout": 2}, "one")
        self.assertEqual(caught.exception.code, "conflict")
        started = self.store.start(job.job_id)
        self.store.save_failure(started, 0, "analyzer_error")
        other = self.store.enqueue(self.submission, "length", {"timeout": 1}, "two")
        self.assertNotEqual(job.job_id, other.job_id)

    def test_atomic_save_and_reopen(self):
        job = self.store.start(self.job().job_id)
        report = AnalysisReport(self.submission.submission_id, "length", "1")
        with self.store.connection(write=True) as connection:
            connection.execute(
                """CREATE TRIGGER broken BEFORE INSERT ON reports BEGIN
                   SELECT RAISE(ABORT, 'ошибка записи'); END"""
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.save_success(job, report, 10)
        self.assertEqual(self.store.get_job(job.job_id).status, "running")
        self.assertIsNone(self.store.get_report(job.job_id))
        self.assertEqual(self.store.attempts(job.job_id)[0]["status"], "running")
        with self.store.connection(write=True) as connection:
            connection.execute("DROP TRIGGER broken")
        self.assertTrue(self.store.save_success(job, report, 10))
        reopened = SQLiteStore(self.path)
        self.assertEqual(reopened.get_report(job.job_id), report)
        self.assertEqual(reopened.get_job(job.job_id).status, "succeeded")
        self.assertFalse(reopened.save_success(job, report, 11))

    def test_queued_cancel_is_persistent(self):
        job = self.job()
        self.assertTrue(self.store.cancel(job.job_id))
        self.assertIsNone(self.store.start(job.job_id))
        self.assertFalse(self.store.cancel(job.job_id))
        self.assertEqual(SQLiteStore(self.path).get_job(job.job_id).status, "cancelled")

    def run_cli(self, *args):
        process = subprocess.run(
            [sys.executable, "-m", "lab_review.cli", "--db", str(self.path), *args],
            text=True, capture_output=True, check=True,
        )
        return json.loads(process.stdout)

    def test_cli_separate_processes(self):
        self.assertEqual(self.run_cli("import", str(DATA / "submissions.jsonl"))["accepted"], 2)
        job = self.run_cli("analyze", "example-1", "--key", "persist")
        self.assertEqual(job["status"], "succeeded")
        duplicate = self.run_cli("analyze", "example-1", "--key", "persist")
        self.assertEqual(job["job_id"], duplicate["job_id"])
        self.assertEqual(self.run_cli("report", job["job_id"])["report"]["analyzer_id"], "length")
        self.assertEqual(len(self.run_cli("status", job["job_id"])["attempts"]), 1)

    def test_persistent_queue_capacity(self):
        self.store.accept(self.submission)
        args = ("analyze", self.submission.submission_id, "--enqueue-only")
        queued = self.run_cli(*args, "--key", "one", "--queue-limit", "1")
        self.assertEqual(self.run_cli(*args, "--key", "one")["job_id"], queued["job_id"])
        failure = subprocess.run(
            [sys.executable, "-m", "lab_review.cli", "--db", str(self.path), *args, "--key", "two"],
            text=True, capture_output=True,
        )
        self.assertEqual(failure.returncode, 2)
        self.assertEqual(json.loads(failure.stdout)["error"]["code"], "queue_full")
        self.assertEqual(self.store.get_submission(self.submission.submission_id), self.submission)
        self.assertEqual(self.store.queued(10), [queued["job_id"]])
        self.run_cli("cancel", queued["job_id"])
        self.assertEqual(self.run_cli(*args, "--key", "two")["status"], "queued")

    def test_worker_restart_recovers_interrupted_attempt(self):
        self.store.accept(self.submission)
        job = self.run_cli("analyze", self.submission.submission_id, "--enqueue-only")
        job_id = job["job_id"]
        code = (
            "import os, sys\n"
            "from lab_review.storage import SQLiteStore\n"
            "store = SQLiteStore(sys.argv[1])\n"
            "with store.worker_lock():\n"
            "    assert store.start(sys.argv[2]) is not None\n"
            "    os._exit(73)"
        )
        crashed = subprocess.run([sys.executable, "-c", code, str(self.path), job_id])
        self.assertEqual(crashed.returncode, 73)
        self.assertEqual(self.run_cli("work")[0]["status"], "succeeded")
        self.assertEqual([row["status"] for row in self.store.attempts(job_id)], ["interrupted", "succeeded"])
        self.assertEqual(self.run_cli("report", job_id)["report"]["submission_id"], self.submission.submission_id)
        self.assertEqual(self.run_cli("work"), [])
