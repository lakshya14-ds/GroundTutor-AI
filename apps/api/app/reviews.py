"""Spaced repetition scheduling rules and explicit UTC clock helpers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

ReviewStage = Literal[1, 2, 3]
INTERVAL_DAYS: dict[int, int] = {1: 1, 2: 3, 3: 7}
Clock = Callable[[], datetime]


class ReviewError(Exception):
    """Typed spaced-repetition failure with a safe learner-facing message."""

    def __init__(self, code: str, public_message: str) -> None:
        super().__init__(public_message)
        self.code = code
        self.public_message = public_message


@dataclass(frozen=True)
class ReviewSchedule:
    """Persistent spaced-repetition state for one weak topic."""

    stage: int
    due_at: datetime
    cycle_id: UUID

    @property
    def interval_days(self) -> int:
        return interval_for_stage(self.stage)


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def ensure_utc(value: datetime) -> datetime:
    """Normalize a timezone-aware datetime to UTC; reject naive timestamps."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamps must be timezone-aware UTC datetimes")
    return value.astimezone(UTC)


def interval_for_stage(stage: int) -> int:
    """Return the cadence in days for review stage 1, 2, or 3."""
    if stage not in INTERVAL_DAYS:
        raise ValueError(f"Unknown review stage: {stage}")
    return INTERVAL_DAYS[stage]


def is_review_due(due_at: datetime, now: datetime) -> bool:
    """Return True when the scheduled UTC due instant is at or before ``now``."""
    return ensure_utc(due_at) <= ensure_utc(now)


def schedule_initial_review(
    now: datetime, *, cycle_id: UUID | None = None
) -> ReviewSchedule:
    """Schedule a topic's first review 1 day after it becomes weak."""
    ts = ensure_utc(now)
    return ReviewSchedule(
        stage=1,
        due_at=ts + timedelta(days=1),
        cycle_id=cycle_id or uuid4(),
    )


def advance_review_schedule(
    current: ReviewSchedule,
    score: float | None,
    now: datetime,
    *,
    next_cycle_id: UUID | None = None,
) -> ReviewSchedule:
    """Compute the next review schedule after a graded review attempt.

    - ``score is None`` (ungradable): schedule, due_at, and cycle_id stay unchanged.
    - ``score >= 60``: advances 1 -> 2 (+3 days), 2 -> 3 (+7 days), 3 -> 3 (+7 days).
    - ``score < 60``: resets to stage 1 (+1 day).
    """
    if score is None:
        return current
    ts = ensure_utc(now)
    if score >= 60:
        next_stage = min(current.stage + 1, 3)
        return ReviewSchedule(
            stage=next_stage,
            due_at=ts + timedelta(days=interval_for_stage(next_stage)),
            cycle_id=next_cycle_id or uuid4(),
        )
    return ReviewSchedule(
        stage=1,
        due_at=ts + timedelta(days=1),
        cycle_id=next_cycle_id or uuid4(),
    )
