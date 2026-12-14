import argparse
import json
from dataclasses import asdict
from pathlib import Path

from .analysis import load_assignments
from .intake import JSONLSource
from .similarity import compare, feature_stream


def read_corpus(directory: Path) -> tuple[dict, list, dict]:
    manifest = json.loads((directory / "corpus_manifest.json").read_text())
    pairs = json.loads((directory / "pairs.json").read_text())
    assignments = load_assignments(directory / "assignments.json")
    with JSONLSource(directory / "corpus.jsonl") as source:
        corpus = {
            item.submission.submission_id: item
            for item in feature_stream(source, {key: value.template for key, value in assignments.items()})
        }
    by_id = {row["submission_id"]: row for row in manifest}
    if set(corpus) != set(by_id) or len(by_id) != len(manifest):
        raise ValueError("ID в корпусе и манифесте не совпадают")
    families = {split: set() for split in ("tune", "test")}
    for row in manifest:
        if row["assignment_id"] != corpus[row["submission_id"]].submission.assignment_id:
            raise ValueError("Задание в манифесте не совпадает с корпусом")
        families[row["split"]].add(row["family_id"])
    if families["tune"] & families["test"]:
        raise ValueError("Семейства пересекаются")
    for pair in pairs:
        left, right = by_id[pair["left"]], by_id[pair["right"]]
        if left["split"] != right["split"]:
            raise ValueError("Пара пересекает границу разбиения")
    return corpus, pairs, by_id


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path("data"))
    args = parser.parse_args()
    corpus, pairs, manifest = read_corpus(args.data)
    for method in ("tokens", "ast"):
        for pair in pairs:
            left, right = pair["left"], pair["right"]
            report = compare(corpus[left], corpus[right], method)
            print(json.dumps({
                **pair, "split": manifest[left]["split"], "method": method,
                "score": report.score, "explanation": report.explanation,
                "evidence": [asdict(item) for item in report.evidence],
                "template_lines": {key: corpus[key].template_lines for key in (left, right)},
            }, ensure_ascii=False))


if __name__ == "__main__":
    main()
