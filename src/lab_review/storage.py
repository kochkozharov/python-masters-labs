import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .intake import check_duplicate
from .models import (
    AnalysisReport, Evidence, Feedback, Similarity, Submission, SubmissionError, TeacherDecision,
    fingerprint, parse_submission,
)
from .reliability import RetryPolicy


SCHEMA = """
CREATE TABLE IF NOT EXISTS queue_settings (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    capacity INTEGER NOT NULL CHECK(capacity > 0)
);
INSERT OR IGNORE INTO queue_settings VALUES (1, 6);
CREATE TABLE IF NOT EXISTS submissions (
    submission_id TEXT PRIMARY KEY,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    submission_id TEXT NOT NULL REFERENCES submissions(submission_id),
    submission_hash TEXT NOT NULL,
    analyzer_id TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    config TEXT NOT NULL,
    status TEXT NOT NULL,
    attempt_no INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    error_code TEXT
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, created_at);
CREATE TABLE IF NOT EXISTS attempts (
    job_id TEXT NOT NULL REFERENCES jobs(job_id),
    attempt_no INTEGER NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    duration_ms INTEGER,
    error_code TEXT,
    PRIMARY KEY (job_id, attempt_no)
);
CREATE TABLE IF NOT EXISTS reports (
    job_id TEXT PRIMARY KEY REFERENCES jobs(job_id),
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS retry_schedule (
    job_id TEXT PRIMARY KEY REFERENCES jobs(job_id),
    due_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS report_ack (
    job_id TEXT PRIMARY KEY REFERENCES reports(job_id),
    confirmed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    decision_id TEXT PRIMARY KEY,
    report_id TEXT NOT NULL REFERENCES reports(job_id),
    teacher_id TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK(outcome IN ('no_issue', 'needs_clarification', 'policy_violation')),
    rationale TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS decisions_report ON decisions(report_id, created_at);
"""


@dataclass(frozen=True)
class AnalysisJob:
    job_id: str
    idempotency_key: str
    submission_id: str
    submission_hash: str
    analyzer_id: str
    config_hash: str
    config: dict
    status: str
    attempt_no: int
    created_at: str
    updated_at: str
    error_code: str | None


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def encode(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def decode_report(data: str) -> AnalysisReport:
    report = json.loads(data)
    report["similarity"] = tuple(
        Similarity(
            row["score"], row["explanation"],
            tuple(Evidence(**item) for item in row["evidence"]), row["candidate_id"],
        )
        for row in report["similarity"]
    )
    report["rubric_feedback"] = tuple(Feedback(**row) for row in report["rubric_feedback"])
    return AnalysisReport(**report)


def _job(row: sqlite3.Row) -> AnalysisJob:
    data = dict(row)
    data["config"] = json.loads(data["config"])
    return AnalysisJob(**data)


def _same_config(previous: AnalysisJob, config: dict, config_hash: str) -> bool:
    if previous.config_hash == config_hash:
        return True
    if "retry" in previous.config or config.get("retry") != asdict(RetryPolicy()):
        return False
    compatible = {key: value for key, value in config.items() if key not in {"retry", "analyzer_version"}}
    return config.get("analyzer_version") in (None, "1") and previous.config_hash == fingerprint(compatible)


def copy_database(source: Path, destination: Path) -> None:
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original:
        table = original.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'submissions'"
        ).fetchone()
        if not table:
            raise ValueError("Файл не является базой lab-review")
        destination.open("xb").close()
        try:
            with closing(sqlite3.connect(destination)) as target:
                original.backup(target)
        except BaseException:
            destination.unlink()
            raise


class SQLiteStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        with self.connection() as connection:
            connection.executescript(SCHEMA)

    @contextmanager
    def connection(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            with connection:
                if write:
                    connection.execute("BEGIN IMMEDIATE")
                yield connection
        finally:
            connection.close()

    @contextmanager
    def worker_lock(self) -> Iterator[None]:
        lock_path = self.path.with_name(self.path.name + ".worker.sqlite")
        connection = sqlite3.connect(lock_path, timeout=0)
        try:
            try:
                connection.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                    raise ValueError("Обработчик или восстановление уже запущены") from error
                raise
            yield
        finally:
            connection.close()

    def get_submission(self, submission_id: str) -> Submission | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT data FROM submissions WHERE submission_id = ?", (submission_id,),
            ).fetchone()
        return parse_submission(row["data"]) if row else None

    def list_submissions(self) -> Iterator[Submission]:
        with self.connection() as connection:
            rows = connection.execute("SELECT data FROM submissions ORDER BY submission_id")
            for row in rows:
                yield parse_submission(row["data"])

    def accept(self, submission: Submission) -> tuple[Submission, bool]:
        with self.connection(write=True) as connection:
            row = connection.execute(
                "SELECT data FROM submissions WHERE submission_id = ?", (submission.submission_id,),
            ).fetchone()
            if row:
                return check_duplicate(parse_submission(row["data"]), submission)
            connection.execute(
                "INSERT INTO submissions VALUES (?, ?)",
                (submission.submission_id, encode(asdict(submission))),
            )
        return submission, False

    def enqueue(
        self, submission: Submission, analyzer: str, config: dict, key: str, queue_limit: int | None = None,
    ) -> AnalysisJob:
        if not key.strip():
            raise ValueError("Ключ идемпотентности должен быть непустым")
        submission_hash, config_hash = submission.content_hash, fingerprint(config)
        with self.connection(write=True) as connection:
            row = connection.execute("SELECT * FROM jobs WHERE idempotency_key = ?", (key,)).fetchone()
            if row:
                previous = _job(row)
                same_submission = (previous.submission_id, previous.submission_hash, previous.analyzer_id) == (
                    submission.submission_id, submission_hash, analyzer,
                )
                if not same_submission or not _same_config(previous, config, config_hash):
                    raise SubmissionError("conflict", "idempotency_key", "Ключ использован с другой нагрузкой")
                return previous
            if queue_limit is not None:
                if queue_limit < 1:
                    raise ValueError("Лимит должен быть положительным")
                connection.execute("UPDATE queue_settings SET capacity = ? WHERE id = 1", (queue_limit,))
            capacity = connection.execute("SELECT capacity FROM queue_settings WHERE id = 1").fetchone()[0]
            occupied = connection.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued', 'running')").fetchone()[0]
            if occupied >= capacity:
                raise SubmissionError("queue_full", "queue_limit", "Очередь заполнена")
            job_id = uuid4().hex
            timestamp = now()
            connection.execute(
                "INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', 0, ?, ?, NULL)",
                (job_id, key, submission.submission_id, submission_hash, analyzer,
                 config_hash, encode(config), timestamp, timestamp),
            )
            return _job(connection.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone())

    def get_job(self, job_id: str) -> AnalysisJob:
        with self.connection() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            raise ValueError(f"Задание не найдено: {job_id}")
        return _job(row)

    def queued(self, limit: int) -> list[str]:
        with self.connection() as connection:
            return [
                row["job_id"] for row in connection.execute(
                    """SELECT jobs.job_id FROM jobs LEFT JOIN retry_schedule USING (job_id)
                       WHERE status = 'queued' ORDER BY COALESCE(due_at, created_at), jobs.job_id LIMIT ?""",
                    (limit,),
                )
            ]

    def start(self, job_id: str) -> AnalysisJob | None:
        timestamp = now()
        with self.connection(write=True) as connection:
            row = connection.execute(
                """UPDATE jobs SET status = 'running', attempt_no = attempt_no + 1,
                   updated_at = ?, error_code = NULL WHERE job_id = ? AND status = 'queued'
                   AND NOT EXISTS (SELECT 1 FROM retry_schedule WHERE job_id = jobs.job_id AND due_at > ?)
                   RETURNING *""",
                (timestamp, job_id, timestamp),
            ).fetchone()
            if row is None:
                return None
            job = _job(row)
            connection.execute("DELETE FROM retry_schedule WHERE job_id = ?", (job_id,))
            connection.execute(
                """INSERT INTO attempts (job_id, attempt_no, status, started_at)
                   VALUES (?, ?, 'running', ?)""", (job_id, job.attempt_no, timestamp),
            )
            return job

    def _finish(
        self, connection: sqlite3.Connection, job: AnalysisJob, status: str,
        duration_ms: int, error_code: str | None, attempt_status: str | None = None,
    ) -> bool:
        timestamp = now()
        changed = connection.execute(
            """UPDATE jobs SET status = ?, updated_at = ?, error_code = ?
               WHERE job_id = ? AND attempt_no = ? AND status = 'running'""",
            (status, timestamp, error_code, job.job_id, job.attempt_no),
        ).rowcount
        if changed:
            connection.execute(
                """UPDATE attempts SET status = ?, ended_at = ?, duration_ms = ?, error_code = ?
                   WHERE job_id = ? AND attempt_no = ?""",
                (attempt_status or status, timestamp, duration_ms, error_code, job.job_id, job.attempt_no),
            )
        return bool(changed)

    def save_success(self, job: AnalysisJob, report: AnalysisReport, duration_ms: int) -> bool:
        with self.connection(write=True) as connection:
            if not self._finish(connection, job, "succeeded", duration_ms, None):
                return False
            connection.execute("INSERT INTO reports VALUES (?, ?)", (job.job_id, encode(asdict(report))))
            return True

    def save_failure(
        self, job: AnalysisJob, duration_ms: int, error: str, due_at: str | None = None,
    ) -> bool:
        status = "queued" if due_at else "failed"
        attempt_status = "interrupted" if error == "interrupted" else "failed"
        with self.connection(write=True) as connection:
            changed = self._finish(connection, job, status, duration_ms, error, attempt_status)
            if changed and due_at:
                connection.execute("INSERT INTO retry_schedule VALUES (?, ?)", (job.job_id, due_at))
            return changed

    def retry_delay(self, job_id: str) -> float:
        with self.connection() as connection:
            row = connection.execute("SELECT due_at FROM retry_schedule WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            return 0
        delay = datetime.fromisoformat(row["due_at"]) - datetime.now(timezone.utc)
        return max(delay.total_seconds(), 0)

    def acknowledge(self, job_id: str) -> bool:
        with self.connection(write=True) as connection:
            return bool(connection.execute(
                "INSERT OR IGNORE INTO report_ack VALUES (?, ?)", (job_id, now()),
            ).rowcount)

    def interrupted(self) -> tuple[list[AnalysisJob], list[AnalysisJob]]:
        with self.connection() as connection:
            running = connection.execute("SELECT * FROM jobs WHERE status = 'running' ORDER BY created_at")
            unconfirmed = connection.execute(
                """SELECT jobs.* FROM jobs JOIN reports USING (job_id)
                   LEFT JOIN report_ack USING (job_id) WHERE confirmed_at IS NULL ORDER BY created_at"""
            )
            return [_job(row) for row in running], [_job(row) for row in unconfirmed]

    def diagnostics(self) -> dict:
        with self.connection() as connection:
            jobs = connection.execute("SELECT status, COUNT(*) AS quantity FROM jobs GROUP BY status")
            durations = connection.execute(
                """SELECT COUNT(*) AS attempts, COALESCE(SUM(attempt_no > 1), 0) AS retries,
                   COALESCE(SUM(duration_ms), 0) AS total_duration_ms,
                   COALESCE(AVG(duration_ms), 0) AS mean_duration_ms FROM attempts"""
            ).fetchone()
            return {"jobs": {row["status"]: row["quantity"] for row in jobs}, **dict(durations)}

    def get_report(self, job_id: str) -> AnalysisReport | None:
        with self.connection() as connection:
            row = connection.execute("SELECT data FROM reports WHERE job_id = ?", (job_id,)).fetchone()
        return decode_report(row["data"]) if row else None

    def decide(self, report_id: str, teacher_id: str, outcome: str, rationale: str) -> TeacherDecision:
        teacher_id, rationale = teacher_id.strip(), rationale.strip()
        if not teacher_id:
            raise ValueError("Нужен ID преподавателя")
        if outcome not in ("no_issue", "needs_clarification", "policy_violation"):
            raise ValueError("Неизвестный результат проверки")
        if outcome == "policy_violation" and not rationale:
            raise ValueError("Для нарушения требуется пояснение")
        decision = TeacherDecision(uuid4().hex, report_id, teacher_id, outcome, rationale, now())
        with self.connection(write=True) as connection:
            if not connection.execute("SELECT 1 FROM reports WHERE job_id = ?", (report_id,)).fetchone():
                raise ValueError("Отчёт ещё не готов")
            connection.execute(
                """INSERT INTO decisions (decision_id, report_id, teacher_id, outcome, rationale, created_at)
                   VALUES (:decision_id, :report_id, :teacher_id, :outcome, :rationale, :created_at)""",
                asdict(decision),
            )
        return decision

    def decisions(self, report_id: str) -> list[TeacherDecision]:
        with self.connection() as connection:
            return [
                TeacherDecision(**row) for row in connection.execute(
                    "SELECT * FROM decisions WHERE report_id = ? ORDER BY created_at, rowid",
                    (report_id,),
                )
            ]

    def attempts(self, job_id: str) -> list[dict]:
        with self.connection() as connection:
            return [
                dict(row) for row in connection.execute(
                    "SELECT * FROM attempts WHERE job_id = ? ORDER BY attempt_no", (job_id,),
                )
            ]

    def cancel(self, job_id: str) -> bool:
        timestamp = now()
        with self.connection(write=True) as connection:
            row = connection.execute(
                """UPDATE jobs SET status = 'cancelled', error_code = 'cancelled', updated_at = ?
                   WHERE job_id = ? AND status IN ('queued', 'running') RETURNING attempt_no""",
                (timestamp, job_id),
            ).fetchone()
            if row is None:
                return False
            connection.execute("DELETE FROM retry_schedule WHERE job_id = ?", (job_id,))
            connection.execute(
                """UPDATE attempts SET status = 'cancelled', ended_at = ?, error_code = 'cancelled'
                   WHERE job_id = ? AND attempt_no = ? AND status = 'running'""",
                (timestamp, job_id, row["attempt_no"]),
            )
            return True
