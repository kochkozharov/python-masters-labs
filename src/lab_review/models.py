import json
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256


class SubmissionError(ValueError):
    def __init__(self, code: str, field: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.field = field

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "field": self.field, "message": str(self)}


@dataclass(frozen=True)
class AIDeclaration:
    used: bool
    description: str


@dataclass(frozen=True)
class Submission:
    submission_id: str
    assignment_id: str
    student_id: str
    timestamp: str
    text: str
    code: str
    ai_declaration: AIDeclaration

    @property
    def content_hash(self) -> str:
        data = asdict(self)
        del data["submission_id"]
        data["timestamp"] = datetime.fromisoformat(self.timestamp).isoformat()
        return fingerprint(data)


@dataclass(frozen=True)
class Assignment:
    assignment_id: str
    template: tuple[str, ...] = ()


@dataclass(frozen=True)
class Evidence:
    source: str
    start_line: int
    end_line: int
    submission_id: str


@dataclass(frozen=True)
class Similarity:
    score: float | None
    explanation: str
    evidence: tuple[Evidence, ...] = ()
    candidate_id: str | None = None


@dataclass(frozen=True)
class Feedback:
    criterion_id: str
    explanation: str
    score: float | None = None


@dataclass(frozen=True)
class AnalysisReport:
    submission_id: str
    analyzer_id: str
    analyzer_version: str
    similarity: tuple[Similarity, ...] = ()
    rubric_feedback: tuple[Feedback, ...] = ()
    review_required: bool = False
    config_hash: str | None = None


@dataclass(frozen=True)
class TeacherDecision:
    decision_id: str
    report_id: str
    teacher_id: str
    outcome: str
    rationale: str
    created_at: str


def fingerprint(data: object) -> str:
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()


def _fields(data: object, required: tuple[str, ...], prefix: str = "") -> dict:
    if not isinstance(data, dict):
        raise SubmissionError("schema", prefix.rstrip(".") or "$", "Ожидается объект")
    for name in data:
        if name not in required:
            raise SubmissionError("schema", prefix + str(name), "Неизвестное поле")
    for name in required:
        if name not in data:
            raise SubmissionError("schema", prefix + name, "Обязательное поле")
    return data


def _string(data: dict, name: str, *, nonempty: bool = False, prefix: str = "") -> str:
    value = data[name]
    if not isinstance(value, str) or (nonempty and not value.strip()):
        message = "Ожидается непустая строка" if nonempty else "Ожидается строка"
        raise SubmissionError("schema", prefix + name, message)
    try:
        value.encode()
    except UnicodeEncodeError as error:
        raise SubmissionError("schema", prefix + name, "Некорректный Unicode") from error
    return value


def validate_submission(data: object) -> Submission:
    record = _fields(data, (
        "submission_id", "assignment_id", "student_id", "timestamp",
        "text", "code", "ai_declaration",
    ))
    timestamp = _string(record, "timestamp")
    try:
        value = datetime.fromisoformat(timestamp)
        if value.utcoffset() is None:
            raise ValueError
    except ValueError as error:
        raise SubmissionError("schema", "timestamp", "Ожидается ISO 8601 с часовым поясом") from error
    prefix = "ai_declaration."
    declaration = _fields(record["ai_declaration"], ("used", "description"), prefix)
    if type(declaration["used"]) is not bool:
        raise SubmissionError("schema", prefix + "used", "Ожидается true или false")
    return Submission(
        _string(record, "submission_id", nonempty=True),
        _string(record, "assignment_id", nonempty=True),
        _string(record, "student_id", nonempty=True),
        timestamp,
        _string(record, "text"),
        _string(record, "code"),
        AIDeclaration(declaration["used"], _string(declaration, "description", prefix=prefix)),
    )


def parse_submission(line: str | bytes) -> Submission:
    try:
        data = json.loads(line)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise SubmissionError("format", "$", "Некорректный JSON") from error
    return validate_submission(data)
