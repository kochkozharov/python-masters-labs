import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
import json

from lab_review.similarity import DEFAULT_THRESHOLDS, SimilarityAnalyzer

from lab_review.experiment import evaluate, read_corpus


class ExperimentTests(unittest.TestCase):
    def test_grouped_split_and_metrics(self):
        data = Path(__file__).resolve().parents[1] / "data"
        corpus, pairs, manifest = read_corpus(data)
        self.assertGreaterEqual(len(corpus), 30)
        self.assertGreaterEqual(len(pairs), 40)
        self.assertGreaterEqual(sum(pair["template_only"] for pair in pairs), 5)
        for pair in pairs:
            self.assertEqual(manifest[pair["left"]]["split"], manifest[pair["right"]]["split"])
        with TemporaryDirectory() as work:
            output = Path(work) / "pairs.jsonl"
            results = evaluate(data, output)
            records = [json.loads(line) for line in output.read_text().splitlines()]
        self.assertEqual(len(records), 2 * len(pairs))
        for record in records:
            for item in record["evidence"]:
                lines = corpus[item["submission_id"]].submission.code.splitlines()
                self.assertTrue(1 <= item["start_line"] <= item["end_line"] <= len(lines))
        for method, threshold in DEFAULT_THRESHOLDS.items():
            self.assertEqual(results["methods"][method]["threshold"], threshold)
            self.assertEqual(SimilarityAnalyzer(method, lambda: iter(())).threshold, threshold)
        for result in results["methods"].values():
            values = result["test"]
            self.assertEqual(sum(values[key] for key in ("tp", "fp", "tn", "fn", "unknown")), 43)
            self.assertGreater(values["unknown_fraction"], 0)
