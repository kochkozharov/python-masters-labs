import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import Protocol

from .intake import SubmissionRepository
from .models import AnalysisReport, Assignment, Evidence, Feedback, Similarity, Submission


@dataclass(frozen=True)
class Context:
    assignment: Assignment
    submissions: SubmissionRepository


class Analyzer(Protocol):
    def analyze(self, submission: Submission, context: Context) -> AnalysisReport: ...


class AnalyzerRegistry:
    def __init__(self) -> None:
        self.factories: dict[str, Callable[[], Analyzer]] = {}

    def register(self, analyzer_id: str, factory: Callable[[], Analyzer]) -> None:
        if analyzer_id in self.factories:
            raise ValueError(f"Анализатор уже зарегистрирован: {analyzer_id}")
        self.factories[analyzer_id] = factory

    def run(self, analyzer_id: str, submission: Submission, context: Context) -> AnalysisReport:
        try:
            factory = self.factories[analyzer_id]
        except KeyError as error:
            raise ValueError(f"Неизвестный анализатор: {analyzer_id}") from error
        report = factory().analyze(submission, context)
        if report.analyzer_id != analyzer_id or report.submission_id != submission.submission_id:
            raise ValueError("ID в отчёте не совпадают с заданием")
        return report

    def load_plugins(self, names: Iterable[str]) -> None:
        plugins = {item.name: item for item in entry_points(group="lab_review.analyzers")}
        for name in names:
            if name not in plugins:
                raise ValueError(f"Плагин не установлен: {name}")
            self.register(name, plugins[name].load())


class LengthAnalyzer:
    version = "1"

    def analyze(self, submission: Submission, context: Context) -> AnalysisReport:
        text = sum(bool(line.strip()) for line in submission.text.splitlines())
        code = sum(bool(line.strip()) for line in submission.code.splitlines())
        feedback = Feedback("length", f"Непустых строк текста: {text}, кода: {code}")
        return AnalysisReport(submission.submission_id, "length", self.version, rubric_feedback=(feedback,))


class TemplateAnalyzer:
    version = "1"

    def analyze(self, submission: Submission, context: Context) -> AnalysisReport:
        template = set(context.assignment.template)
        matches = tuple(
            Evidence(source, number, number, submission.submission_id)
            for source in ("text", "code")
            for number, line in enumerate(getattr(submission, source).splitlines(), 1)
            if line in template
        )
        explanation = "Совпадение с разрешённым шаблоном" if matches else "Шаблон не найден"
        report = Similarity(float(bool(matches)), explanation, matches)
        return AnalysisReport(submission.submission_id, "template", self.version, similarity=(report,))


def default_registry(plugins: Iterable[str] = ()) -> AnalyzerRegistry:
    registry = AnalyzerRegistry()
    registry.register("length", LengthAnalyzer)
    registry.register("template", TemplateAnalyzer)
    registry.load_plugins(plugins)
    return registry


def load_assignments(path: str | Path) -> dict[str, Assignment]:
    records = json.loads(Path(path).read_text(encoding="utf-8"))
    return {
        item["assignment_id"]: Assignment(item["assignment_id"], tuple(item.get("template", ())))
        for item in records
    }
