import ast
import io
import tokenize
from heapq import nsmallest
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from .analysis import Context
from .intake import SubmissionSource
from .models import AnalysisReport, Evidence, Similarity, Submission, fingerprint, parse_submission


DEFAULT_THRESHOLDS = {"tokens": 0.25, "ast": 1.0}


SKIP = {
    tokenize.COMMENT, tokenize.ENCODING, tokenize.ENDMARKER,
    tokenize.INDENT, tokenize.DEDENT, tokenize.NEWLINE, tokenize.NL,
}
Gram = tuple[str, str, str]
Features = dict[Gram, tuple[int, int]]


@dataclass(frozen=True)
class CodeFeatures:
    submission: Submission
    tokens: Features
    tree: str | None
    ast_lines: tuple[int, int] | None
    template_lines: tuple[int, ...]
    token_error: str | None = None
    ast_error: str | None = None


class NormalizeNames(ast.NodeTransformer):
    def __init__(self) -> None:
        self.names: dict[str, str] = {}

    def generic_visit(self, node: ast.AST) -> ast.AST:
        for name in ("id", "arg", "name", "asname"):
            value = getattr(node, name, None)
            if isinstance(value, str) and value.isidentifier():
                setattr(node, name, self.names.setdefault(value, f"v{len(self.names)}"))
        return super().generic_visit(node)


def tokenize_code(code: str) -> Features:
    items = [
        item for item in tokenize.generate_tokens(io.StringIO(code).readline)
        if item.type not in SKIP
    ]
    if any(item.type == tokenize.ERRORTOKEN and not item.string.isspace() for item in items):
        raise ValueError("Некорректный токен")
    items = [item for item in items if item.type != tokenize.ERRORTOKEN]
    grams = {}
    for first, second, third in zip(items, items[1:], items[2:]):
        gram = (first.string, second.string, third.string)
        grams.setdefault(gram, (first.start[0], third.end[0]))
    return grams


def features(submission: Submission, template: tuple[str, ...] = ()) -> CodeFeatures:
    allowed = set(template)
    lines = submission.code.splitlines()
    template_lines = tuple(number for number, line in enumerate(lines, 1) if line in allowed)
    code = "\n".join("" if line in allowed else line for line in lines)
    token_error = ast_error = tree = ast_lines = None
    try:
        tokens = tokenize_code(code)
    except (tokenize.TokenError, SyntaxError, ValueError) as error:
        tokens = {}
        token_error = str(error)
    try:
        module = ast.parse(code)
        if module.body:
            ast_lines = (module.body[0].lineno, module.body[-1].end_lineno)
            tree = ast.dump(NormalizeNames().visit(module), annotate_fields=False)
    except (SyntaxError, ValueError, RecursionError) as error:
        ast_error = str(error)
    return CodeFeatures(submission, tokens, tree, ast_lines, template_lines, token_error, ast_error)


def feature_stream(
    source: SubmissionSource, templates: dict[str, tuple[str, ...]]
) -> Iterator[CodeFeatures]:
    for _, line in source:
        submission = parse_submission(line)
        yield features(submission, templates.get(submission.assignment_id, ()))


def jaccard_original(left: Features, right: Features) -> float | None:
    union = left.keys() | right.keys()
    return len(left.keys() & right.keys()) / len(union) if union else None


def jaccard(left: Features, right: Features) -> float | None:
    common = len(left.keys() & right.keys())
    size = len(left) + len(right) - common
    return common / size if size else None


def compatible(left: CodeFeatures, right: CodeFeatures) -> bool:
    return (
        left.submission.assignment_id == right.submission.assignment_id
        and left.submission.student_id != right.submission.student_id
        and left.submission.submission_id != right.submission.submission_id
    )


def compare(left: CodeFeatures, right: CodeFeatures, method: str) -> Similarity:
    evidence = []
    explanation = "Совпадение токеновых 3-грамм"
    method_used = method
    if method == "ast" and (left.ast_error or right.ast_error):
        method_used = "tokens"
        explanation = "Ошибка разбора AST. Использовано сравнение токенов"
    if method_used == "ast":
        score = None if left.tree is None or right.tree is None else float(left.tree == right.tree)
        explanation = "Сравнение AST после нормализации имён"
        if score == 1:
            for item in (left, right):
                start, end = item.ast_lines
                evidence.append(Evidence("code", start, end, item.submission.submission_id))
    elif method_used == "tokens":
        score = None if left.token_error or right.token_error else jaccard(left.tokens, right.tokens)
        matches = sorted(left.tokens.keys() & right.tokens.keys())[:5] if score else ()
        for item in (left, right):
            for gram in matches:
                start, end = item.tokens[gram]
                evidence.append(Evidence("code", start, end, item.submission.submission_id))
    else:
        raise ValueError(f"Неизвестный метод: {method}")
    if score is None:
        explanation += ". Недостаточно данных"
    if left.template_lines or right.template_lines:
        explanation += ". Строки разрешённого шаблона исключены"
        for item in (left, right):
            for line in item.template_lines:
                evidence.append(Evidence("code", line, line, item.submission.submission_id))
    return Similarity(score, explanation, tuple(dict.fromkeys(evidence)), right.submission.submission_id)


def top_candidates(
    query: CodeFeatures, corpus: Iterator[CodeFeatures], method: str, limit: int,
) -> tuple[Similarity, ...]:
    if limit < 1:
        raise ValueError("limit должен быть положительным")
    reports = (compare(query, item, method) for item in corpus if compatible(query, item))
    return tuple(nsmallest(
        limit,
        reports,
        key=lambda item: (item.score is None, -(item.score or 0), item.candidate_id),
    ))


class SimilarityAnalyzer:
    version = "1"

    def __init__(
        self, method: str, corpus: Callable[[], Iterator[Submission]], threshold: float | None = None,
    ) -> None:
        self.method = method
        self.corpus = corpus
        self.threshold = DEFAULT_THRESHOLDS[method] if threshold is None else threshold

    def analyze(self, submission: Submission, context: Context) -> AnalysisReport:
        template = context.assignment.template
        candidates = (
            features(item, template)
            for item in self.corpus()
            if item.assignment_id == submission.assignment_id
            and item.student_id != submission.student_id
            and item.submission_id != submission.submission_id
        )
        reports = top_candidates(features(submission, template), candidates, self.method, 5)
        review = any(report.score is not None and report.score >= self.threshold for report in reports)
        return AnalysisReport(
            submission.submission_id, self.method, self.version, similarity=reports, review_required=review,
            config_hash=fingerprint((self.method, self.threshold, template)),
        )
