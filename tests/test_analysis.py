import unittest
from dataclasses import astuple

from lab_review.analysis import Context, default_registry
from lab_review.intake import MemorySubmissions
from lab_review.models import Assignment, parse_submission
from test_intake import FIRST


class AnalyzerTests(unittest.TestCase):
    def test_analyzer_contract(self):
        submission = parse_submission(FIRST)
        before = astuple(submission)
        context = Context(Assignment("lab-example", ("import math",)), MemorySubmissions())
        registry = default_registry()
        for name in ("length", "template"):
            with self.subTest(analyzer=name):
                report = registry.run(name, submission, context)
                self.assertEqual(report.submission_id, submission.submission_id)
                self.assertEqual(report.analyzer_id, name)
                self.assertTrue(report.analyzer_version)
                self.assertEqual(astuple(submission), before)
                for match in report.similarity:
                    for evidence in match.evidence:
                        size = len(getattr(submission, evidence.source).splitlines())
                        self.assertTrue(1 <= evidence.start_line <= evidence.end_line <= size)
        length = registry.run("length", submission, context)
        self.assertIsNone(length.rubric_feedback[0].score)
        template = registry.run("template", submission, context)
        self.assertEqual(template.similarity[0].evidence[0].start_line, 1)
        self.assertIn("разрешённым", template.similarity[0].explanation)

    def test_analyzer_error(self):
        class Broken:
            def analyze(self, submission, context):
                raise RuntimeError("ошибка")

        registry = default_registry()
        registry.register("broken", Broken)
        context = Context(Assignment("lab-example"), MemorySubmissions())
        with self.assertRaisesRegex(RuntimeError, "ошибка"):
            registry.run("broken", parse_submission(FIRST), context)

    def test_timing_keeps_metadata(self):
        from lab_review.timing import timed

        samples = []

        @timed(samples.append)
        def increment(number: int) -> int:
            return number + 1

        self.assertEqual(increment(2), 3)
        self.assertEqual(increment.__name__, "increment")
        self.assertEqual(increment.__annotations__, {"number": int, "return": int})
        self.assertGreaterEqual(samples[0], 0)
