import json
import selectors
import subprocess
import sys
import unittest
from dataclasses import replace
from importlib.metadata import entry_points
from pathlib import Path
from tempfile import TemporaryDirectory

from lab_review.analysis import Context, default_registry
from lab_review.intake import MemorySubmissions
from lab_review.models import AIDeclaration, Assignment, parse_submission
from test_intake import DATA, FIRST


HAS_PLUGIN = "ai-declaration" in entry_points(group="lab_review.analyzers").names


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.database = self.directory / "class.sqlite"

    def cli(self, *args, database=None, code=0):
        result = subprocess.run(
            [sys.executable, "-m", "lab_review.cli", "--db", str(database or self.database), *args],
            text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def test_decision_history_student_view_and_backup(self):
        submission_path = self.directory / "submission.json"
        submission_path.write_text(FIRST, encoding="utf-8")
        self.cli("submit", str(submission_path))
        self.cli("import", str(DATA / "submissions.jsonl"))
        result = self.cli("analyze", "example-1", "--analyzer", "tokens", "--key", "test")
        job = result["job_id"]
        report = self.cli("report", job)
        self.assertEqual(report["decisions"], [])
        self.assertEqual(report["report"]["similarity"][0]["candidate_id"], "example-2")
        denied = self.cli("student-report", job, "--student-id", "demo-2", code=2)
        self.assertEqual(denied["error"], "Отчёт недоступен")
        self.cli("decide", job, "--teacher-id", "t1", "policy_violation", "--rationale", "  ", code=2)
        first = self.cli("decide", job, "--teacher-id", "t1", "needs_clarification", "--rationale", "Нужны пояснения")
        second = self.cli("decide", job, "--teacher-id", "t2", "no_issue")
        self.assertNotEqual(first["decision_id"], second["decision_id"])
        student = self.cli("student-report", job, "--student-id", "demo-1")
        self.assertEqual([item["outcome"] for item in student["decisions"]], ["needs_clarification", "no_issue"])
        self.assertNotIn("example-2", json.dumps(student))
        self.assertNotIn("teacher_id", json.dumps(student))
        backup, restored = self.directory / "backup.sqlite", self.directory / "restored.sqlite"
        self.cli("backup", str(backup))
        self.cli("restore", str(backup), database=restored)
        self.assertEqual(
            self.cli("report", job, database=restored),
            {**report, "decisions": [first, second]},
        )
        self.cli("restore", str(backup), database=restored, code=2)

    @unittest.skipUnless(HAS_PLUGIN, "Установите wheel из examples/plugins")
    def test_external_plugin_contract_and_failure_isolation(self):
        registry = default_registry(("ai-declaration",))
        original = parse_submission(FIRST)
        submission = replace(original, ai_declaration=AIDeclaration(True, ""))
        assignment = Assignment(submission.assignment_id)
        context = Context(assignment, MemorySubmissions())
        report = registry.run("ai-declaration", submission, context)
        self.assertEqual(report.submission_id, submission.submission_id)
        self.assertEqual(report.analyzer_id, "ai-declaration")
        self.assertTrue(report.analyzer_version)
        self.assertTrue(report.review_required)
        self.assertFalse(registry.run("ai-declaration", original, context).review_required)

        self.cli("import", str(DATA / "submissions.jsonl"))
        self.cli("analyze", "example-1", "--enqueue-only", "--analyzer", "broken", "--plugin", "broken")
        self.cli("analyze", "example-1", "--enqueue-only", "--analyzer", "ai-declaration", "--plugin", "ai-declaration")
        self.cli("analyze", "example-2", "--enqueue-only", "--analyzer", "unavailable",
                 "--plugin", "unavailable", "--max-attempts", "2", "--backoff", "0", "--jitter", "0")
        jobs = {job["analyzer_id"]: job for job in self.cli("work", "--concurrency", "2", "--queue-limit", "1")}
        self.assertEqual(jobs["broken"]["status"], "failed")
        self.assertEqual(jobs["broken"]["attempt_no"], 1)
        self.assertEqual(jobs["ai-declaration"]["status"], "succeeded")
        self.assertEqual(jobs["unavailable"]["attempt_no"], 2)
        self.assertEqual(jobs["unavailable"]["error_code"], "dependency_unavailable")

    @unittest.skipUnless(HAS_PLUGIN, "Установите wheel из examples/plugins")
    def test_running_job_cancelled_from_separate_cli(self):
        self.cli("import", str(DATA / "submissions.jsonl"))
        job = self.cli(
            "analyze", "example-1", "--enqueue-only", "--analyzer", "slow",
            "--plugin", "slow", "--timeout", "60",
        )
        command = [sys.executable, "-m", "lab_review.cli", "--db", str(self.database), "work"]
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as worker:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(worker.stderr, selectors.EVENT_READ)
                    self.assertTrue(selector.select(timeout=10))
                event = json.loads(worker.stderr.readline())
                self.assertEqual(event["status"], "running")
                self.assertEqual(event["job_id"], job["job_id"])
                self.assertTrue(self.cli("cancel", job["job_id"])["cancelled"])
                output, _ = worker.communicate(timeout=10)
            finally:
                if worker.poll() is None:
                    worker.kill()
                    worker.communicate()
        self.assertEqual(worker.returncode, 0)
        self.assertEqual(json.loads(output)[0]["status"], "cancelled")
        status = self.cli("status", job["job_id"])
        self.assertEqual(status["attempts"][0]["status"], "cancelled")
