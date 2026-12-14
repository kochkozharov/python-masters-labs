import argparse
import cProfile
import io
import json
import platform
import pstats
import random
import tracemalloc
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import asdict, replace
from itertools import combinations
from pathlib import Path
from statistics import median

from .analysis import load_assignments
from .intake import JSONLSource, MemorySource
from .models import Submission
from .similarity import CodeFeatures, compare, feature_stream, jaccard, jaccard_original
from .timing import timed


SEED = 42
SIZES = (100, 1000, 5000)
GROUP_SIZE = 25
REPEATS = 3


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


def metrics(rows: list[dict], threshold: float) -> dict:
    tp = fp = tn = fn = unknown = 0
    for row in rows:
        score = row["score"]
        actual = row["derivation_relation"]
        if score is None:
            unknown += 1
        elif score >= threshold:
            tp += actual
            fp += not actual
        else:
            fn += actual
            tn += not actual
    precision = tp / (tp + fp) if tp + fp else 0
    recall = tp / (tp + fn) if tp + fn else 0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0
    return {
        "tp": tp, "fp": fp, "tn": tn, "fn": fn,
        "precision": precision, "recall": recall, "f1": f1,
        "unknown": unknown, "unknown_fraction": unknown / len(rows) if rows else 0,
    }


def evaluate(directory: Path, pairs_out: Path | None = None) -> dict:
    corpus, pairs, manifest = read_corpus(directory)
    result = {"submissions": len(corpus), "pairs": len(pairs), "methods": {}}
    records = []
    for method in ("tokens", "ast"):
        splits = {"tune": [], "test": []}
        for pair in pairs:
            report = compare(corpus[pair["left"]], corpus[pair["right"]], method)
            split = manifest[pair["left"]]["split"]
            splits[split].append({**pair, "score": report.score})
            if pairs_out is not None:
                records.append({
                    **pair, "split": split, "method": method, "score": report.score,
                    "explanation": report.explanation, "evidence": [asdict(item) for item in report.evidence],
                    "template_lines": {
                        key: corpus[key].template_lines for key in (pair["left"], pair["right"])
                    },
                })
        tune = splits["tune"]
        grid = (0.25, 0.4, 0.55, 0.7, 0.85, 1.0)
        threshold = max(grid, key=lambda value: (metrics(tune, value)["f1"], value))
        test = splits["test"]
        mistakes = [
            row for row in test
            if row["score"] is None or (row["score"] >= threshold) != row["derivation_relation"]
        ]
        result["methods"][method] = {
            "threshold": threshold, "tune": metrics(tune, threshold),
            "test": metrics(test, threshold), "errors": mistakes,
        }
    if pairs_out is not None:
        with pairs_out.open("w", encoding="utf-8") as output:
            for record in records:
                print(json.dumps(record, ensure_ascii=False), file=output)
    return result


def synthetic(size: int, examples: tuple[Submission, ...]) -> Iterator[str]:
    randomizer = random.Random(SEED)
    for index in range(size):
        example = randomizer.choice(examples)
        record = replace(
            example, submission_id=f"load-{index}", student_id=f"load-{index}",
            assignment_id=f"group-{index // GROUP_SIZE}",
        )
        yield json.dumps(asdict(record), ensure_ascii=False)


def load_test(
    size: int, examples: tuple[Submission, ...], method: str,
) -> tuple[int, float]:
    groups: dict[str, list[CodeFeatures]] = defaultdict(list)
    templates = {
        f"group-{index}": ("import math",)
        for index in range((size + GROUP_SIZE - 1) // GROUP_SIZE)
    }
    for item in feature_stream(MemorySource(synthetic(size, examples)), templates):
        groups[item.submission.assignment_id].append(item)
    score = 0.0
    count = 0
    for group in groups.values():
        for left, right in combinations(group, 2):
            if method == "ast":
                value = left.tree is not None and left.tree == right.tree
            else:
                compare_tokens = jaccard_original if method == "tokens-original" else jaccard
                value = compare_tokens(left.tokens, right.tokens)
            score += value or 0
            count += 1
    return count, score


def benchmark(directory: Path) -> dict:
    corpus, _, _ = read_corpus(directory)
    examples = tuple(item.submission for item in corpus.values())
    measurements = []
    for size in SIZES:
        before = None
        for method in ("tokens-original", "tokens", "ast"):
            seconds, peaks = [], []
            run = timed(seconds.append)(load_test)
            for _ in range(REPEATS):
                result = run(size, examples, method)
                tracemalloc.start()
                try:
                    memory_result = load_test(size, examples, method)
                    peaks.append(tracemalloc.get_traced_memory()[1])
                finally:
                    tracemalloc.stop()
                if result != memory_result:
                    raise RuntimeError("Результат зависит от режима замера")
                if method == "tokens-original":
                    before = result
                elif method == "tokens" and result != before:
                    raise RuntimeError("Оптимизация изменила результат")
            measurements.append({
                "records": size, "method": method, "comparisons": result[0],
                "wall_seconds": round(median(seconds), 6),
                "peak_mib": round(median(peaks) / 1024 ** 2, 4),
            })
    profile = cProfile.Profile()
    profile.runcall(load_test, 1000, examples, "tokens-original")
    output = io.StringIO()
    pstats.Stats(profile, stream=output).strip_dirs().sort_stats("cumulative").print_stats(14)
    return {
        "python": platform.python_version(), "platform": platform.platform(),
        "seed": SEED, "repeats": REPEATS, "group_size": GROUP_SIZE,
        "measurements": measurements, "profile": output.getvalue(),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--benchmark", action="store_true")
    parser.add_argument("--pairs-out", type=Path)
    args = parser.parse_args()
    result = benchmark(args.data) if args.benchmark else evaluate(args.data, args.pairs_out)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
