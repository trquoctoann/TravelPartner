from datetime import UTC, datetime, timedelta
from typing import Protocol


class Clock(Protocol):
    """Source of timezone-aware UTC timestamps."""

    def now(self) -> datetime: ...


class SystemUtcClock:
    def now(self) -> datetime:
        return datetime.now(tz=UTC)


class FixedClock:
    """Deterministic UTC clock intended for tests."""

    def __init__(self, initial: datetime) -> None:
        if initial.tzinfo is None or initial.utcoffset() != timedelta(0):
            raise ValueError("FixedClock requires a timezone-aware UTC datetime.")
        self._current = initial.astimezone(UTC)

    def now(self) -> datetime:
        return self._current

    def advance(self, delta: timedelta) -> datetime:
        self._current = self._current + delta
        return self._current
