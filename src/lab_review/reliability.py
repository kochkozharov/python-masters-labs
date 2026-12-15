import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from random import random
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .storage import AnalysisJob


TRANSIENT_CODES = frozenset({"dependency_unavailable", "timeout", "worker_exit"})


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    backoff: float = .05
    jitter: float = .02

    def __post_init__(self) -> None:
        if not 1 <= self.max_attempts <= 20:
            raise ValueError("Число попыток должно быть от 1 до 20")
        if not all(math.isfinite(value) and 0 <= value <= 60 for value in (self.backoff, self.jitter)):
            raise ValueError("Backoff и jitter должны быть числами от 0 до 60 секунд")

    @classmethod
    def from_config(cls, config: dict) -> "RetryPolicy":
        return cls(**config.get("retry", {}))

    def schedule(self, attempt: int, draw: Callable[[], float] = random) -> str:
        delay = min(self.backoff * 2 ** (attempt - 1), 60) + self.jitter * draw()
        return (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()

    def should_retry(self, attempt: int, error_code: str) -> bool:
        return attempt < self.max_attempts and error_code in TRANSIENT_CODES


def log_event(
    job: "AnalysisJob", status: str, duration_ms: int, error_code: str | None,
    analyzer_version: str | None,
) -> str:
    return json.dumps({
        "correlation_id": job.job_id, "job_id": job.job_id, "attempt_no": job.attempt_no,
        "status": status, "duration_ms": duration_ms, "error_code": error_code,
        "analyzer_version": analyzer_version,
    }, ensure_ascii=False)
