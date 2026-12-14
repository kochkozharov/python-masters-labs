import json
from itertools import combinations
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROGRAMS = [
    (
        "def result(values):\n    return sum(value for value in values if value > 0)\n",
        "def result(values):\n    total = 0\n    for value in values:\n        if value > 0:\n            total += value\n    return total\n",
    ),
    (
        "def result(values):\n    return max(values) - min(values)\n",
        "def result(values):\n    ordered = sorted(values)\n    return ordered[-1] - ordered[0]\n",
    ),
    (
        "def result(values):\n    return sum(value * value for value in values)\n",
        "def result(values):\n    return sum(map(lambda value: value ** 2, values))\n",
    ),
    (
        "def result(values):\n    return [value for value in values if value % 2 == 0]\n",
        "def result(values):\n    return list(filter(lambda value: not value % 2, values))\n",
    ),
    (
        "def result(values):\n    return list(reversed(values))\n",
        "def result(values):\n    return values[::-1]\n",
    ),
    (
        "def result(values):\n    return list(dict.fromkeys(values))\n",
        "def result(values):\n    seen = []\n    for value in values:\n        if value not in seen:\n            seen.append(value)\n    return seen\n",
    ),
    (
        "def result(values):\n    return min(values)\n",
        "def result(values):\n    return sorted(values)[0]\n",
    ),
    (
        "def result(values):\n    return max(values)\n",
        "def result(values):\n    return sorted(values)[-1]\n",
    ),
    (
        "def result(values):\n    return all(value >= 0 for value in values)\n",
        "def result(values):\n    for value in values:\n        if value < 0:\n            return False\n    return True\n",
    ),
    (
        "def result(values):\n    return len(set(values))\n",
        "def result(values):\n    distinct = {value: None for value in values}\n    return len(distinct)\n",
    ),
    (
        "def result(values):\n    return [value * 2 for value in values]\n",
        "def result(values):\n    result = []\n    for value in values:\n        result.append(value + value)\n    return result\n",
    ),
    (
        "def result(values):\n    return [value + 1 for value in values]\n",
        "def result(values):\n    return list(map(lambda value: value + 1, values))\n",
    ),
]


def make_corpus() -> None:
    submissions, manifest, pairs, originals = [], [], [], []

    def add(family: int, kind: str, code: str) -> str:
        identifier = f"f{family:02}-{kind}"
        split = "tune" if family in (*range(6), 12, 13) else "test"
        submissions.append({
            "submission_id": identifier,
            "assignment_id": "lab-example",
            "student_id": f"synthetic-{len(submissions):03}",
            "timestamp": "2026-01-01T12:00:00+00:00",
            "text": "",
            "code": code,
            "ai_declaration": {"used": False, "description": ""},
        })
        manifest.append({
            "submission_id": identifier, "assignment_id": "lab-example",
            "family_id": f"f{family:02}", "split": split,
            "variant": kind,
            "origin": f"f{family:02}-original" if kind not in {"original", "template"} else "написан для ЛР",
        })
        return identifier

    def pair(left: str, right: str, derived: bool, template_only: bool = False) -> None:
        pairs.append({
            "left": left, "right": right, "derivation_relation": derived, "template_only": template_only,
        })

    for family, (code, rewrite) in enumerate(PROGRAMS):
        original = add(family, "original", "import math\n" + code)
        originals.append(original)
        pair(original, add(family, "exact", "import math\n" + code), True)
        pair(original, add(family, "format", code.replace("    return", "    # итог\n    return")), True)
        renamed = code.replace("result", "calculate").replace("values", "items").replace("value", "item")
        pair(original, add(family, "renamed", renamed), True)
        pair(original, add(family, "rewrite", "import math\n" + rewrite), True)

    for offset, start in ((0, 0), (2, 6)):
        for left, right in combinations(originals[start:start + 6], 2):
            pair(left, right, False)
        left = add(12 + offset, "template", "import math\n")
        right = add(13 + offset, "template", "import math\n")
        pair(left, right, False, True)
        for candidate in originals[start:start + 3]:
            pair(left, candidate, False, True)

    directory = ROOT / "data"
    (directory / "corpus.jsonl").write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in submissions), encoding="utf-8",
    )
    for name, records in (("corpus_manifest.json", manifest), ("pairs.json", pairs)):
        (directory / name).write_text(json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    make_corpus()
