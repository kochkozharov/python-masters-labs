from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import BinaryIO, Protocol, Self

from .models import Submission, SubmissionError, parse_submission


class SubmissionSource(Protocol):
    def __iter__(self) -> Iterator[tuple[int, str | bytes]]: ...


class JSONLSource:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.file: BinaryIO | None = None

    def __enter__(self) -> Self:
        self.file = self.path.open("rb")
        return self

    def __exit__(self, *exc: object) -> None:
        if self.file is not None:
            self.file.close()

    def __iter__(self) -> Iterator[tuple[int, bytes]]:
        if self.file is None or self.file.closed:
            raise RuntimeError("Откройте источник через with")
        yield from enumerate(self.file, 1)


class MemorySource:
    def __init__(self, lines: Iterable[str]) -> None:
        self.lines = lines

    def __iter__(self) -> Iterator[tuple[int, str]]:
        yield from enumerate(self.lines, 1)


class SubmissionRepository(Protocol):
    def get_submission(self, submission_id: str) -> Submission | None: ...
    def accept(self, submission: Submission) -> tuple[Submission, bool]: ...


def check_duplicate(existing: Submission, current: Submission) -> tuple[Submission, bool]:
    if existing.content_hash != current.content_hash:
        raise SubmissionError("conflict", "submission_id", "Этот ID уже занят другой сдачей")
    return existing, True


class MemorySubmissions:
    def __init__(self) -> None:
        self.submissions: dict[str, Submission] = {}

    def get_submission(self, submission_id: str) -> Submission | None:
        return self.submissions.get(submission_id)

    def accept(self, submission: Submission) -> tuple[Submission, bool]:
        existing = self.get_submission(submission.submission_id)
        if existing is not None:
            return check_duplicate(existing, submission)
        self.submissions[submission.submission_id] = submission
        return submission, False


def import_submissions(source: SubmissionSource, repository: SubmissionRepository) -> dict:
    report = {"accepted": 0, "duplicate": 0, "errors": []}
    for number, line in source:
        try:
            _, duplicate = repository.accept(parse_submission(line))
        except SubmissionError as error:
            report["errors"].append({"line": number, **error.as_dict()})
        else:
            report["duplicate" if duplicate else "accepted"] += 1
    return report
