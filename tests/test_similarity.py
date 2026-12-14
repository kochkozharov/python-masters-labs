import unittest
from dataclasses import replace

from lab_review.intake import MemorySource
from lab_review.models import parse_submission
from lab_review.similarity import (
    compare, feature_stream, features, jaccard, jaccard_original, top_candidates,
)
from test_intake import FIRST


class SimilarityTests(unittest.TestCase):
    def setUp(self):
        self.base = parse_submission(FIRST)

    def item(self, code, name="base", **changes):
        return features(replace(self.base, code=code, submission_id=name, **changes), ("import math",))

    def test_exact_renamed_and_independent(self):
        original = self.item("def total(data):\n    return sum(data)")
        exact = self.item("def total(data):\n    return sum(data)", "exact")
        renamed = self.item("def collect(items):\n    return sum(items)", "renamed")
        independent = self.item("print(7 * 9)", "other")
        self.assertEqual(compare(original, exact, "tokens").score, 1)
        self.assertEqual(compare(original, renamed, "ast").score, 1)
        self.assertLess(compare(original, renamed, "tokens").score, 1)
        self.assertEqual(compare(original, independent, "ast").score, 0)
        self.assertEqual(jaccard(original.tokens, renamed.tokens), jaccard_original(original.tokens, renamed.tokens))

    def test_template_empty_and_invalid(self):
        template = self.item("import math")
        empty = self.item("", "empty")
        invalid = self.item("x = +", "invalid")
        result = compare(template, empty, "tokens")
        self.assertIsNone(result.score)
        self.assertIn("шаблона", result.explanation)
        self.assertEqual(result.evidence[0].start_line, 1)
        self.assertIn("Ошибка разбора AST", compare(template, invalid, "ast").explanation)
        unclosed = self.item("x = (", "broken")
        self.assertIsNone(compare(unclosed, invalid, "tokens").score)

    def test_candidate_filter_and_evidence(self):
        query = self.item("import math\nprint(7 * 9)")
        old = self.item(query.submission.code, "old")
        other = self.item(query.submission.code, "other", assignment_id="other", student_id="different")
        exact = self.item(query.submission.code, "match", student_id="different")
        result, = top_candidates(query, iter((query, old, other, exact)), "tokens", 5)
        self.assertEqual(result.candidate_id, "match")
        self.assertEqual(result.score, 1)
        self.assertTrue(all(1 <= evidence.start_line <= evidence.end_line <= 2 for evidence in result.evidence))

    def test_generator_starts_on_iteration(self):
        source = MemorySource(iter((FIRST, "invalid")))
        stream = feature_stream(source, {})
        self.assertEqual(next(stream).submission, self.base)
