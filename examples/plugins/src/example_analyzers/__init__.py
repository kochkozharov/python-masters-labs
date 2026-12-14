from lab_review.analysis import Context
from lab_review.models import AnalysisReport, Feedback, Submission


class DeclarationAnalyzer:
    def analyze(self, submission: Submission, context: Context) -> AnalysisReport:
        declaration = submission.ai_declaration
        missing = declaration.used and not declaration.description.strip()
        explanation = "Нужно заполнить описание" if missing else "Декларация заполнена"
        return AnalysisReport(
            submission.submission_id,
            "ai-declaration",
            "1",
            rubric_feedback=(Feedback("ai_declaration", explanation),),
            review_required=missing,
        )
