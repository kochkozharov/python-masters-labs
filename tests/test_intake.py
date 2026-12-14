import json
import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from lab_review.intake import JSONLSource, MemorySource, MemorySubmissions, import_submissions
from lab_review.models import SubmissionError, parse_submission, validate_submission


DATA = Path(__file__).resolve().parents[1] / "data"
FIRST = (DATA / "submissions.jsonl").read_text().splitlines()[0]


class IntakeTests(unittest.TestCase):
    def test_import_contract(self):
        path = DATA / "invalid_submissions.jsonl"
        with JSONLSource(path) as jsonl:
            for source in (jsonl, MemorySource(path.read_text().splitlines())):
                with self.subTest(source=type(source).__name__):
                    repo = MemorySubmissions()
                    result = import_submissions(source, repo)
                    self.assertEqual((result["accepted"], result["duplicate"]), (2, 1))
                    self.assertEqual(
                        [(error["line"], error["code"]) for error in result["errors"]],
                        [(3, "conflict"), (4, "format"), (5, "schema")],
                    )
                    self.assertEqual(repo.get_submission("example-1"), parse_submission(FIRST))

    def test_validation(self):
        for name, value in (
            ("timestamp", "2026-01-01T10:00:00"),
            ("student_id", ""),
            ("text", []),
            ("unexpected", True),
        ):
            with self.subTest(field=name), self.assertRaises(SubmissionError) as caught:
                validate_submission({**json.loads(FIRST), name: value})
            self.assertEqual(caught.exception.field, name)
        with self.assertRaises(SubmissionError) as caught:
            validate_submission({**json.loads(FIRST), "ai_declaration": {"used": 1, "description": ""}})
        self.assertEqual(caught.exception.field, "ai_declaration.used")

    def test_immutable_data(self):
        data = json.loads(FIRST)
        original = deepcopy(data)
        submission = validate_submission(data)
        self.assertEqual(data, original)
        with self.assertRaises(FrozenInstanceError):
            submission.text = "изменение"

    def test_duplicate_and_conflict(self):
        repo = MemorySubmissions()
        original = parse_submission(FIRST)
        repo.accept(original)
        self.assertIs(repo.accept(parse_submission(FIRST))[0], original)
        with self.assertRaises(SubmissionError):
            repo.accept(replace(original, text="другой текст"))
        self.assertIs(repo.get_submission(original.submission_id), original)

    def test_source_closes_after_break_and_error(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "items.jsonl"
            path.write_text(FIRST)
            with JSONLSource(path) as source:
                for _ in source:
                    break
            self.assertTrue(source.file.closed)
            with self.assertRaises(RuntimeError), JSONLSource(path) as source:
                next(iter(source))
                raise RuntimeError("прерван")
            self.assertTrue(source.file.closed)
