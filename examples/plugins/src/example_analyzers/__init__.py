from time import sleep

from lab_review.analysis import Context
from lab_review.executor import TransientFailure
from lab_review.models import AnalysisReport, Feedback, Submission


class DeclarationAnalyzer:
    version = "1"

    def analyze(self, submission: Submission, context: Context) -> AnalysisReport:
        declaration = submission.ai_declaration
        missing = declaration.used and not declaration.description.strip()
        explanation = "Нужно заполнить описание" if missing else "Декларация заполнена"
        return AnalysisReport(
            submission.submission_id,
            "ai-declaration",
            self.version,
            rubric_feedback=(Feedback("ai_declaration", explanation),),
            review_required=missing,
        )


class BrokenAnalyzer:
    version = "1"

    def analyze(self, submission: Submission, context: Context) -> AnalysisReport:
        raise ValueError("Ошибка разбора")


class UnavailableAnalyzer:
    version = "1"

    def analyze(self, submission: Submission, context: Context) -> AnalysisReport:
        raise TransientFailure("dependency_unavailable")


class SlowAnalyzer:
    version = "1"

    def analyze(self, submission: Submission, context: Context) -> AnalysisReport:
        sleep(30)
        return AnalysisReport(submission.submission_id, "slow", self.version)
