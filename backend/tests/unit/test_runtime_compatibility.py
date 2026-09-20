import sys
from datetime import UTC, datetime, timedelta, timezone

import pytest

from travel_partner.core.clock import FixedClock, SystemUtcClock


def test_python_runtime_is_cpython_314_standard_gil() -> None:
    assert sys.version_info[:2] == (3, 14)
    assert sys.implementation.name == "cpython"
    # CPython 3.14 exposes _is_gil_enabled(); Batch A requires the standard GIL build.
    assert sys._is_gil_enabled() is True


def test_system_utc_clock_returns_aware_utc() -> None:
    now = SystemUtcClock().now()
    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)


def test_fixed_clock_enforces_utc_and_advances() -> None:
    start = datetime(2026, 9, 20, 10, 0, tzinfo=UTC)
    clock = FixedClock(start)

    assert clock.now() == start
    assert clock.advance(timedelta(minutes=5)) == start + timedelta(minutes=5)
    assert clock.now() == start + timedelta(minutes=5)


def test_fixed_clock_rejects_naive_or_non_utc_datetime() -> None:
    with pytest.raises(ValueError, match="UTC"):
        FixedClock(datetime(2026, 9, 20, 10, 0))

    bangkok = timezone(timedelta(hours=7))
    with pytest.raises(ValueError, match="UTC"):
        FixedClock(datetime(2026, 9, 20, 10, 0, tzinfo=bangkok))
