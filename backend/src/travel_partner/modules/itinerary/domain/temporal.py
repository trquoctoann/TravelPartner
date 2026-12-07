"""Pure-Python temporal kernel (ADR-005 / TIME-01).

Proves the three scheduling time bases (`FIXED_INSTANT`, `FIXED_LOCAL`, `RELATIVE_DAY`)
plus calendar-only dates, recurring local rules, and UTC audit instants; exact IANA DST
gap (`NONEXISTENT_LOCAL_TIME`) and fold (`AMBIGUOUS_LOCAL_TIME`) probing; International
Date Line crossings and midnight-crossing spans; device-timezone invariance; two-phase
date materialization preview/apply; and `tzdb_version` upgrade auditing with zero web/DB
or third-party framework imports.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path
from typing import Literal, Protocol
from zoneinfo import TZPATH, ZoneInfo, ZoneInfoNotFoundError, available_timezones

from travel_partner.modules.exploration.domain.entities import compute_jcs_sha256

TIME_RULE_SET_VERSION = "time-rules/v1"

LocalTimeStatus = Literal["UNAMBIGUOUS", "AMBIGUOUS_LOCAL_TIME", "NONEXISTENT_LOCAL_TIME"]
AmbiguousPolicy = Literal["REJECT", "EARLIER", "LATER"]
NonexistentPolicy = Literal["REJECT", "NEXT_VALID", "SHIFT_FORWARD"]
TargetTimeBasis = Literal["FIXED_LOCAL", "FIXED_INSTANT"]


class TimeDomainError(Exception):
    """Base error for TIME-01 temporal domain violations."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class InvalidTimezoneError(TimeDomainError):
    """Raised when a non-IANA or unknown timezone identifier is supplied."""


class AmbiguousLocalTimeError(TimeDomainError):
    """Raised when a fall-back repeated local time is resolved under REJECT policy."""

    def __init__(self, probe: LocalTimeProbe) -> None:
        self.probe = probe
        super().__init__(
            "AMBIGUOUS_LOCAL_TIME",
            f"Local time {probe.local_date.isoformat()}T{probe.local_time.isoformat()} "
            f"in {probe.iana_timezone} occurs twice during DST fall-back.",
        )


class NonexistentLocalTimeError(TimeDomainError):
    """Raised when a spring-forward skipped local time is resolved under REJECT policy."""

    def __init__(self, probe: LocalTimeProbe) -> None:
        self.probe = probe
        super().__init__(
            "NONEXISTENT_LOCAL_TIME",
            f"Local time {probe.local_date.isoformat()}T{probe.local_time.isoformat()} "
            f"in {probe.iana_timezone} does not exist during DST spring-forward.",
        )


class InvalidTemporalSpanError(TimeDomainError):
    """Raised when arrival instant is not strictly after departure instant."""


class MaterializationBlockedError(TimeDomainError):
    """Raised when materialization apply has unresolved DST diagnostics or HardBooking conflicts."""


class TzProvider(Protocol):
    """Abstraction allowing production IANA tzdb and simulated tzdb upgrade audits."""

    @property
    def tzdb_version(self) -> str: ...

    def get_tzinfo(self, iana_timezone: str) -> tzinfo: ...


_TZDB_TOKEN_RE = re.compile(r"\A[A-Za-z0-9._-]+\Z")


def _read_tzdb_version_from_dir(tz_dir: Path) -> str | None:
    """Read an IANA release version from standard Linux/macOS zoneinfo metadata files."""
    tzdata_zi = tz_dir / "tzdata.zi"
    try:
        if tzdata_zi.is_file():
            with tzdata_zi.open("r", encoding="utf-8", errors="ignore") as handle:
                first_line = handle.readline().strip()
            if first_line.lower().startswith("# version "):
                parts = first_line.split()
                if len(parts) >= 3 and _TZDB_TOKEN_RE.fullmatch(parts[2]):
                    return f"iana-{parts[2]}"
    except OSError:
        pass

    plus_version = tz_dir / "+VERSION"
    try:
        if plus_version.is_file():
            with plus_version.open("r", encoding="utf-8", errors="ignore") as handle:
                first_line = handle.readline().strip()
            token = first_line.split()[0] if first_line else ""
            if token and _TZDB_TOKEN_RE.fullmatch(token):
                return f"iana-{token}"
    except OSError:
        pass

    return None


def detect_runtime_tzdb_version(
    *,
    tzpath: Sequence[str | Path] | None = None,
    allow_tzdata_package: bool = True,
) -> str:
    """Return explicit IANA tzdb release string matching zoneinfo search precedence.

    Follows PEP 615 precedence: checks system `zoneinfo.TZPATH` metadata (`tzdata.zi`
    on Linux / `+VERSION` on macOS & BSD) before falling back to the `tzdata` package
    (used on Windows or containers without system zoneinfo), and finally `"system-tzdb"`.
    """
    search_paths = TZPATH if tzpath is None else tzpath
    for entry in search_paths:
        detected = _read_tzdb_version_from_dir(Path(entry))
        if detected is not None:
            return detected

    if allow_tzdata_package:
        try:
            import tzdata  # type: ignore[import-untyped]

            version = getattr(tzdata, "IANA_VERSION", None)
            if isinstance(version, str) and version:
                return f"iana-{version}"
        except ImportError:
            pass
    return "system-tzdb"


class ZoneInfoTzProvider:
    """Standard-library IANA zoneinfo provider with strict canonical-key validation."""

    def __init__(self, tzdb_version: str | None = None) -> None:
        self._tzdb_version = tzdb_version or detect_runtime_tzdb_version()
        self._available = available_timezones() | {"UTC"}

    @property
    def tzdb_version(self) -> str:
        return self._tzdb_version

    def get_tzinfo(self, iana_timezone: str) -> tzinfo:
        if not iana_timezone or iana_timezone != iana_timezone.strip():
            raise InvalidTimezoneError(
                "INVALID_IANA_TIMEZONE", f"Invalid timezone: {iana_timezone!r}"
            )
        if iana_timezone not in self._available:
            raise InvalidTimezoneError(
                "INVALID_IANA_TIMEZONE",
                f"Timezone {iana_timezone!r} is not a recognized IANA identifier.",
            )
        try:
            return ZoneInfo(iana_timezone)
        except ZoneInfoNotFoundError as exc:
            raise InvalidTimezoneError(
                "INVALID_IANA_TIMEZONE",
                f"Timezone {iana_timezone!r} could not be loaded.",
            ) from exc


DEFAULT_TZ_PROVIDER = ZoneInfoTzProvider()


def _offset_seconds(dt: datetime) -> int:
    off = dt.utcoffset()
    if off is None:
        raise InvalidTimezoneError("MISSING_UTC_OFFSET", "Timezone produced None UTC offset.")
    return int(off.total_seconds())


def format_utc_offset(offset_seconds: int) -> str:
    sign = "+" if offset_seconds >= 0 else "-"
    abs_sec = abs(offset_seconds)
    hours, rem = divmod(abs_sec, 3600)
    minutes = rem // 60
    return f"{sign}{hours:02d}:{minutes:02d}"


def format_utc_iso(dt: datetime) -> str:
    if dt.tzinfo is None or dt.utcoffset() != timedelta(0):
        raise TimeDomainError("NON_UTC_DATETIME", "Expected UTC-aware datetime.")
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class LocalTimeCandidate:
    utc_instant: datetime
    offset_seconds: int
    fold: Literal[0, 1]
    local_date: date
    local_time: time

    @property
    def offset_label(self) -> str:
        return format_utc_offset(self.offset_seconds)


@dataclass(frozen=True)
class LocalTimeProbe:
    local_date: date
    local_time: time
    iana_timezone: str
    tzdb_version: str
    status: LocalTimeStatus
    candidates: tuple[LocalTimeCandidate, ...]
    next_valid_after_gap: LocalTimeCandidate | None = None
    shifted_after_gap: LocalTimeCandidate | None = None
    gap_duration_seconds: int = 0


def probe_local_time(
    local_date: date,
    local_time: time,
    iana_timezone: str,
    *,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> LocalTimeProbe:
    """Classify a local wall time in an IANA zone as UNAMBIGUOUS, AMBIGUOUS, or NONEXISTENT."""
    if local_time.tzinfo is not None:
        raise TimeDomainError("AWARE_LOCAL_TIME", "local_time must be timezone-naive wall time.")
    tz = tz_provider.get_tzinfo(iana_timezone)
    naive = datetime.combine(local_date, local_time)

    dt0 = naive.replace(tzinfo=tz, fold=0)
    utc0 = dt0.astimezone(UTC)
    rt0 = utc0.astimezone(tz)

    dt1 = naive.replace(tzinfo=tz, fold=1)
    utc1 = dt1.astimezone(UTC)
    rt1 = utc1.astimezone(tz)

    rt0_matches = rt0.replace(tzinfo=None) == naive
    rt1_matches = rt1.replace(tzinfo=None) == naive

    if rt0_matches and rt1_matches:
        if utc0 == utc1:
            return LocalTimeProbe(
                local_date=local_date,
                local_time=local_time,
                iana_timezone=iana_timezone,
                tzdb_version=tz_provider.tzdb_version,
                status="UNAMBIGUOUS",
                candidates=(
                    LocalTimeCandidate(
                        utc_instant=utc0,
                        offset_seconds=_offset_seconds(rt0),
                        fold=0,
                        local_date=rt0.date(),
                        local_time=rt0.time(),
                    ),
                ),
            )
        # Fall-back fold: both fold=0 (earlier) and fold=1 (later) map back to exact wall time.
        c0 = LocalTimeCandidate(
            utc_instant=utc0,
            offset_seconds=_offset_seconds(rt0),
            fold=0,
            local_date=rt0.date(),
            local_time=rt0.time(),
        )
        c1 = LocalTimeCandidate(
            utc_instant=utc1,
            offset_seconds=_offset_seconds(rt1),
            fold=1,
            local_date=rt1.date(),
            local_time=rt1.time(),
        )
        ordered = (c0, c1) if c0.utc_instant < c1.utc_instant else (c1, c0)
        return LocalTimeProbe(
            local_date=local_date,
            local_time=local_time,
            iana_timezone=iana_timezone,
            tzdb_version=tz_provider.tzdb_version,
            status="AMBIGUOUS_LOCAL_TIME",
            candidates=ordered,
        )

    # Spring-forward gap: neither fold round-trips back to the requested wall time.
    low_sec = int(min(utc0, utc1).timestamp())
    high_sec = int(max(utc0, utc1).timestamp())
    # Ensure bracket covers transition cleanly even for arbitrary offset jumps.
    while datetime.fromtimestamp(low_sec, tz=UTC).astimezone(tz).replace(tzinfo=None) >= naive:
        low_sec -= 3600
    while datetime.fromtimestamp(high_sec, tz=UTC).astimezone(tz).replace(tzinfo=None) < naive:
        high_sec += 3600

    lo, hi = low_sec, high_sec
    while lo < hi:
        mid = (lo + hi) // 2
        mid_local = datetime.fromtimestamp(mid, tz=UTC).astimezone(tz).replace(tzinfo=None)
        if mid_local >= naive:
            hi = mid
        else:
            lo = mid + 1

    first_valid_utc = datetime.fromtimestamp(lo, tz=UTC)
    first_valid_local = first_valid_utc.astimezone(tz)
    pre_local = datetime.fromtimestamp(lo - 1, tz=UTC).astimezone(tz)
    gap_seconds = _offset_seconds(first_valid_local) - _offset_seconds(pre_local)
    shifted_utc = utc0 if utc0 >= first_valid_utc else first_valid_utc
    shifted_local = shifted_utc.astimezone(tz)

    next_valid = LocalTimeCandidate(
        utc_instant=first_valid_utc,
        offset_seconds=_offset_seconds(first_valid_local),
        fold=0,
        local_date=first_valid_local.date(),
        local_time=first_valid_local.time(),
    )
    shifted = LocalTimeCandidate(
        utc_instant=shifted_utc,
        offset_seconds=_offset_seconds(shifted_local),
        fold=0,
        local_date=shifted_local.date(),
        local_time=shifted_local.time(),
    )
    return LocalTimeProbe(
        local_date=local_date,
        local_time=local_time,
        iana_timezone=iana_timezone,
        tzdb_version=tz_provider.tzdb_version,
        status="NONEXISTENT_LOCAL_TIME",
        candidates=(),
        next_valid_after_gap=next_valid,
        shifted_after_gap=shifted,
        gap_duration_seconds=max(0, gap_seconds),
    )


def resolve_local_time(
    local_date: date,
    local_time: time,
    iana_timezone: str,
    *,
    ambiguous_policy: AmbiguousPolicy = "REJECT",
    nonexistent_policy: NonexistentPolicy = "REJECT",
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> LocalTimeCandidate:
    """Resolve a local wall time under explicit DST policies (default: REJECT, never guess)."""
    probe = probe_local_time(local_date, local_time, iana_timezone, tz_provider=tz_provider)
    if probe.status == "UNAMBIGUOUS":
        return probe.candidates[0]
    if probe.status == "AMBIGUOUS_LOCAL_TIME":
        if ambiguous_policy == "REJECT":
            raise AmbiguousLocalTimeError(probe)
        return probe.candidates[0] if ambiguous_policy == "EARLIER" else probe.candidates[1]
    # NONEXISTENT_LOCAL_TIME
    if nonexistent_policy == "REJECT":
        raise NonexistentLocalTimeError(probe)
    if nonexistent_policy == "NEXT_VALID":
        if probe.next_valid_after_gap is None:
            raise TimeDomainError("MISSING_GAP_CANDIDATE", "Missing next_valid_after_gap.")
        return probe.next_valid_after_gap
    if probe.shifted_after_gap is None:
        raise TimeDomainError("MISSING_GAP_CANDIDATE", "Missing shifted_after_gap.")
    return probe.shifted_after_gap


# ---------------------------------------------------------------------------
# Six Temporal Domain Types (Technical Plan Section 4.3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FixedInstantEvent:
    """FIXED_INSTANT: confirmed instant-anchored event (flight, train, HardBooking transit)."""

    event_id: str
    title: str
    utc_instant: datetime
    iana_timezone: str
    original_local_date: date
    original_local_time: time
    offset_at_confirmation_seconds: int
    tzdb_version: str
    is_hard_booking: bool = True
    time_basis: Literal["FIXED_INSTANT"] = "FIXED_INSTANT"

    @classmethod
    def from_local(
        cls,
        *,
        event_id: str,
        title: str,
        local_date: date,
        local_time: time,
        iana_timezone: str,
        ambiguous_policy: AmbiguousPolicy = "REJECT",
        nonexistent_policy: NonexistentPolicy = "REJECT",
        is_hard_booking: bool = True,
        tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    ) -> FixedInstantEvent:
        resolved = resolve_local_time(
            local_date,
            local_time,
            iana_timezone,
            ambiguous_policy=ambiguous_policy,
            nonexistent_policy=nonexistent_policy,
            tz_provider=tz_provider,
        )
        return cls(
            event_id=event_id,
            title=title,
            utc_instant=resolved.utc_instant,
            iana_timezone=iana_timezone,
            original_local_date=resolved.local_date,
            original_local_time=resolved.local_time,
            offset_at_confirmation_seconds=resolved.offset_seconds,
            tzdb_version=tz_provider.tzdb_version,
            is_hard_booking=is_hard_booking,
        )

    def format_event_local_display(
        self,
        *,
        device_timezone: str = "UTC",
        tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    ) -> str:
        """Always display in the event's local IANA timezone, invariant to device_timezone."""
        # Validate device_timezone so callers cannot pass garbage, while keeping output invariant.
        _ = tz_provider.get_tzinfo(device_timezone)
        tz = tz_provider.get_tzinfo(self.iana_timezone)
        local_dt = self.utc_instant.astimezone(tz)
        return (
            f"{local_dt.strftime('%Y-%m-%d %H:%M')} "
            f"{format_utc_offset(_offset_seconds(local_dt))} ({self.iana_timezone})"
        )


@dataclass(frozen=True)
class FixedLocalEvent:
    """FIXED_LOCAL: wall-clock-anchored activity (dinner, museum, hotel check-in, reminder)."""

    event_id: str
    title: str
    local_date: date
    local_time: time
    iana_timezone: str
    disambiguation: AmbiguousPolicy
    fold: Literal[0, 1]
    offset_at_confirmation_seconds: int
    derived_utc_instant: datetime
    tzdb_version: str
    duration_minutes: int = 60
    is_hard_booking: bool = False
    time_basis: Literal["FIXED_LOCAL"] = "FIXED_LOCAL"

    @classmethod
    def create(
        cls,
        *,
        event_id: str,
        title: str,
        local_date: date,
        local_time: time,
        iana_timezone: str,
        ambiguous_policy: AmbiguousPolicy = "REJECT",
        nonexistent_policy: NonexistentPolicy = "REJECT",
        duration_minutes: int = 60,
        is_hard_booking: bool = False,
        tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    ) -> FixedLocalEvent:
        if duration_minutes <= 0:
            raise TimeDomainError("INVALID_DURATION", "duration_minutes must be positive.")
        resolved = resolve_local_time(
            local_date,
            local_time,
            iana_timezone,
            ambiguous_policy=ambiguous_policy,
            nonexistent_policy=nonexistent_policy,
            tz_provider=tz_provider,
        )
        return cls(
            event_id=event_id,
            title=title,
            local_date=resolved.local_date,
            local_time=resolved.local_time,
            iana_timezone=iana_timezone,
            disambiguation=ambiguous_policy,
            fold=resolved.fold,
            offset_at_confirmation_seconds=resolved.offset_seconds,
            derived_utc_instant=resolved.utc_instant,
            tzdb_version=tz_provider.tzdb_version,
            duration_minutes=duration_minutes,
            is_hard_booking=is_hard_booking,
        )

    @property
    def end_utc_instant(self) -> datetime:
        return self.derived_utc_instant + timedelta(minutes=self.duration_minutes)

    def end_local_display(
        self,
        *,
        tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    ) -> tuple[date, time, int]:
        """Return (end_local_date, end_local_time, calendar_day_delta) supporting midnight spans."""
        tz = tz_provider.get_tzinfo(self.iana_timezone)
        end_local = self.end_utc_instant.astimezone(tz)
        delta_days = (end_local.date() - self.local_date).days
        return end_local.date(), end_local.time(), delta_days

    def format_event_local_display(
        self,
        *,
        device_timezone: str = "UTC",
        tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    ) -> str:
        _ = tz_provider.get_tzinfo(device_timezone)
        return (
            f"{self.local_date.isoformat()} {self.local_time.strftime('%H:%M')} "
            f"{format_utc_offset(self.offset_at_confirmation_seconds)} ({self.iana_timezone})"
        )


@dataclass(frozen=True)
class RelativeDayItem:
    """RELATIVE_DAY: Day 1..N schedule item before real calendar dates; NO UTC instant."""

    item_id: str
    title: str
    day_index: int
    local_time: time | None
    leg_id: str
    iana_timezone: str
    target_basis: TargetTimeBasis = "FIXED_LOCAL"
    duration_minutes: int = 60
    is_hard_booking: bool = False
    time_basis: Literal["RELATIVE_DAY"] = "RELATIVE_DAY"

    def __post_init__(self) -> None:
        if self.day_index < 1:
            raise TimeDomainError("INVALID_DAY_INDEX", "day_index must be >= 1.")
        if self.duration_minutes <= 0:
            raise TimeDomainError("INVALID_DURATION", "duration_minutes must be positive.")
        if self.local_time is not None and self.local_time.tzinfo is not None:
            raise TimeDomainError("AWARE_LOCAL_TIME", "RelativeDayItem.local_time must be naive.")

    @property
    def derived_utc_instant(self) -> None:
        """Relative items NEVER fabricate a UTC timestamp prior to materialization."""
        return None


@dataclass(frozen=True)
class CalendarDateOnly:
    """Pure calendar date (e.g. passport/visa expiry) immune to timezone shifts."""

    label: str
    calendar_date: date
    time_basis: Literal["DATE_ONLY"] = "DATE_ONLY"

    def display_for_device_timezone(self, device_timezone: str) -> str:
        _ = DEFAULT_TZ_PROVIDER.get_tzinfo(device_timezone)
        return self.calendar_date.isoformat()


@dataclass(frozen=True)
class RecurringOccurrence:
    local_date: date
    local_time: time
    utc_instant: datetime
    offset_seconds: int
    dst_status: LocalTimeStatus


@dataclass(frozen=True)
class RecurringLocalRule:
    """Recurring local wall-clock rule expanded cleanly across DST transitions."""

    rule_id: str
    start_date: date
    end_date: date
    local_time: time
    iana_timezone: str
    ambiguous_policy: AmbiguousPolicy = "EARLIER"
    nonexistent_policy: NonexistentPolicy = "NEXT_VALID"
    time_basis: Literal["RECURRING_LOCAL"] = "RECURRING_LOCAL"

    def expand(
        self,
        *,
        tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    ) -> tuple[RecurringOccurrence, ...]:
        if self.end_date < self.start_date:
            raise TimeDomainError("INVALID_DATE_RANGE", "end_date must be >= start_date.")
        occurrences: list[RecurringOccurrence] = []
        current = self.start_date
        while current <= self.end_date:
            probe = probe_local_time(
                current, self.local_time, self.iana_timezone, tz_provider=tz_provider
            )
            resolved = resolve_local_time(
                current,
                self.local_time,
                self.iana_timezone,
                ambiguous_policy=self.ambiguous_policy,
                nonexistent_policy=self.nonexistent_policy,
                tz_provider=tz_provider,
            )
            occurrences.append(
                RecurringOccurrence(
                    local_date=resolved.local_date,
                    local_time=resolved.local_time,
                    utc_instant=resolved.utc_instant,
                    offset_seconds=resolved.offset_seconds,
                    dst_status=probe.status,
                )
            )
            current += timedelta(days=1)
        return tuple(occurrences)


@dataclass(frozen=True)
class SystemAuditInstant:
    """Strict UTC system/audit timestamp."""

    utc_instant: datetime
    time_basis: Literal["UTC_INSTANT"] = "UTC_INSTANT"

    def __post_init__(self) -> None:
        if self.utc_instant.tzinfo is None or self.utc_instant.utcoffset() != timedelta(0):
            raise TimeDomainError("NON_UTC_AUDIT_INSTANT", "SystemAuditInstant requires UTC.")


# ---------------------------------------------------------------------------
# Date-Line Crossing Transit Span, Chronological Sort & Lifecycle Boundaries
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TransitTemporalSpan:
    """Multi-zone / date-line transit validated by UTC instant while showing local day delta."""

    transit_id: str
    departure: FixedInstantEvent
    arrival: FixedInstantEvent

    def __post_init__(self) -> None:
        if self.arrival.utc_instant <= self.departure.utc_instant:
            raise InvalidTemporalSpanError(
                "ARRIVAL_NOT_AFTER_DEPARTURE",
                f"Transit {self.transit_id} arrival UTC must be strictly after departure UTC.",
            )

    @property
    def elapsed_minutes(self) -> int:
        return int((self.arrival.utc_instant - self.departure.utc_instant).total_seconds() // 60)

    @property
    def local_calendar_day_delta(self) -> int:
        """Signed calendar-day difference (arrival local date - departure local date)."""
        return (self.arrival.original_local_date - self.departure.original_local_date).days

    @property
    def day_delta_badge(self) -> str:
        delta = self.local_calendar_day_delta
        if delta < 0:
            return f"({delta} day)" if delta == -1 else f"({delta} days)"
        if delta > 0:
            return f"(+{delta} day)" if delta == 1 else f"(+{delta} days)"
        return ""

    @property
    def timezone_changed(self) -> bool:
        return self.departure.iana_timezone != self.arrival.iana_timezone

    @property
    def timezone_divider_label(self) -> str | None:
        if not self.timezone_changed:
            return None
        return (
            f"Time zone change: {self.departure.iana_timezone} "
            f"({format_utc_offset(self.departure.offset_at_confirmation_seconds)}) -> "
            f"{self.arrival.iana_timezone} "
            f"({format_utc_offset(self.arrival.offset_at_confirmation_seconds)})"
        )


ScheduledTimelineEvent = FixedInstantEvent | FixedLocalEvent


def event_utc_instant(event: ScheduledTimelineEvent) -> datetime:
    if isinstance(event, FixedInstantEvent):
        return event.utc_instant
    return event.derived_utc_instant


def sort_timeline_chronologically(
    events: tuple[ScheduledTimelineEvent, ...],
    *,
    device_timezone: str = "UTC",
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> tuple[ScheduledTimelineEvent, ...]:
    """Chronological timeline ordering by true UTC instant, invariant to device timezone."""
    _ = tz_provider.get_tzinfo(device_timezone)
    return tuple(sorted(events, key=lambda ev: (event_utc_instant(ev), ev.event_id)))


def compute_effective_trip_state(
    *,
    stored_state: Literal["PLANNING", "ACTIVE", "COMPLETED"],
    start_boundary: FixedInstantEvent,
    end_boundary: FixedInstantEvent,
    now_utc: datetime,
    device_timezone: str = "UTC",
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> Literal["PLANNING", "ACTIVE", "COMPLETED"]:
    """AC-ST02: Trip boundary transitions evaluate strictly by boundary UTC instant."""
    _ = tz_provider.get_tzinfo(device_timezone)
    if now_utc.tzinfo is None or now_utc.utcoffset() != timedelta(0):
        raise TimeDomainError("NON_UTC_NOW", "now_utc must be UTC-aware.")
    if stored_state == "COMPLETED" or now_utc >= end_boundary.utc_instant:
        return "COMPLETED"
    if stored_state == "ACTIVE" or now_utc >= start_boundary.utc_instant:
        return "ACTIVE"
    return "PLANNING"


# ---------------------------------------------------------------------------
# Two-Phase Date Materialization (RELATIVE_DAY -> Real Dates)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LocalTimeResolutionChoice:
    ambiguous_policy: AmbiguousPolicy = "REJECT"
    nonexistent_policy: NonexistentPolicy = "REJECT"


@dataclass(frozen=True)
class MaterializationItemPreview:
    item_id: str
    day_index: int
    target_local_date: date
    local_time: time | None
    iana_timezone: str
    target_basis: TargetTimeBasis
    duration_minutes: int
    is_hard_booking: bool
    out_of_range: bool
    dst_status: LocalTimeStatus | None
    resolved_utc_instant: datetime | None
    resolved_offset_seconds: int | None
    requires_resolution: bool
    probe: LocalTimeProbe | None


@dataclass(frozen=True)
class MaterializationPreview:
    trip_start_date: date
    trip_end_date: date
    tzdb_version: str
    rule_set_version: str
    preview_hash: str
    items: tuple[MaterializationItemPreview, ...]
    out_of_range_item_ids: tuple[str, ...]
    unresolved_dst_item_ids: tuple[str, ...]
    hard_booking_conflict_ids: tuple[str, ...]

    @property
    def can_apply_directly(self) -> bool:
        return (
            len(self.out_of_range_item_ids) == 0
            and len(self.unresolved_dst_item_ids) == 0
            and len(self.hard_booking_conflict_ids) == 0
        )


def preview_materialize_trip_dates(
    *,
    trip_start_date: date,
    total_days: int,
    relative_items: tuple[RelativeDayItem, ...],
    existing_hard_bookings: tuple[ScheduledTimelineEvent, ...] = (),
    resolutions: dict[str, LocalTimeResolutionChoice] | None = None,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    rule_set_version: str = TIME_RULE_SET_VERSION,
) -> MaterializationPreview:
    """Non-mutating preview converting RELATIVE_DAY items onto real calendar dates."""
    if total_days < 1:
        raise TimeDomainError("INVALID_TOTAL_DAYS", "total_days must be >= 1.")
    if len({item.item_id for item in relative_items}) != len(relative_items):
        raise TimeDomainError("DUPLICATE_RELATIVE_ITEM_ID", "Duplicate item_id in relative_items.")
    res_map = resolutions or {}
    trip_end_date = trip_start_date + timedelta(days=total_days - 1)

    item_previews: list[MaterializationItemPreview] = []
    out_of_range_ids: list[str] = []
    unresolved_ids: list[str] = []
    hashed_items: list[dict[str, object]] = []

    for item in relative_items:
        target_date = trip_start_date + timedelta(days=item.day_index - 1)
        is_out_of_range = item.day_index > total_days
        if is_out_of_range:
            out_of_range_ids.append(item.item_id)
        choice = res_map.get(item.item_id, LocalTimeResolutionChoice())

        if item.local_time is None:
            # Date-only relative item without clock time needs no DST probe.
            _ = tz_provider.get_tzinfo(item.iana_timezone)
            preview_item = MaterializationItemPreview(
                item_id=item.item_id,
                day_index=item.day_index,
                target_local_date=target_date,
                local_time=None,
                iana_timezone=item.iana_timezone,
                target_basis=item.target_basis,
                duration_minutes=item.duration_minutes,
                is_hard_booking=item.is_hard_booking,
                out_of_range=is_out_of_range,
                dst_status=None,
                resolved_utc_instant=None,
                resolved_offset_seconds=None,
                requires_resolution=False,
                probe=None,
            )
        else:
            probe = probe_local_time(
                target_date,
                item.local_time,
                item.iana_timezone,
                tz_provider=tz_provider,
            )
            if probe.status == "UNAMBIGUOUS":
                cand = probe.candidates[0]
                preview_item = MaterializationItemPreview(
                    item_id=item.item_id,
                    day_index=item.day_index,
                    target_local_date=cand.local_date,
                    local_time=cand.local_time,
                    iana_timezone=item.iana_timezone,
                    target_basis=item.target_basis,
                    duration_minutes=item.duration_minutes,
                    is_hard_booking=item.is_hard_booking,
                    out_of_range=is_out_of_range,
                    dst_status="UNAMBIGUOUS",
                    resolved_utc_instant=cand.utc_instant,
                    resolved_offset_seconds=cand.offset_seconds,
                    requires_resolution=False,
                    probe=probe,
                )
            elif probe.status == "AMBIGUOUS_LOCAL_TIME" and choice.ambiguous_policy != "REJECT":
                cand = resolve_local_time(
                    target_date,
                    item.local_time,
                    item.iana_timezone,
                    ambiguous_policy=choice.ambiguous_policy,
                    tz_provider=tz_provider,
                )
                preview_item = MaterializationItemPreview(
                    item_id=item.item_id,
                    day_index=item.day_index,
                    target_local_date=cand.local_date,
                    local_time=cand.local_time,
                    iana_timezone=item.iana_timezone,
                    target_basis=item.target_basis,
                    duration_minutes=item.duration_minutes,
                    is_hard_booking=item.is_hard_booking,
                    out_of_range=is_out_of_range,
                    dst_status="AMBIGUOUS_LOCAL_TIME",
                    resolved_utc_instant=cand.utc_instant,
                    resolved_offset_seconds=cand.offset_seconds,
                    requires_resolution=False,
                    probe=probe,
                )
            elif probe.status == "NONEXISTENT_LOCAL_TIME" and choice.nonexistent_policy != "REJECT":
                cand = resolve_local_time(
                    target_date,
                    item.local_time,
                    item.iana_timezone,
                    nonexistent_policy=choice.nonexistent_policy,
                    tz_provider=tz_provider,
                )
                preview_item = MaterializationItemPreview(
                    item_id=item.item_id,
                    day_index=item.day_index,
                    target_local_date=cand.local_date,
                    local_time=cand.local_time,
                    iana_timezone=item.iana_timezone,
                    target_basis=item.target_basis,
                    duration_minutes=item.duration_minutes,
                    is_hard_booking=item.is_hard_booking,
                    out_of_range=is_out_of_range,
                    dst_status="NONEXISTENT_LOCAL_TIME",
                    resolved_utc_instant=cand.utc_instant,
                    resolved_offset_seconds=cand.offset_seconds,
                    requires_resolution=False,
                    probe=probe,
                )
            else:
                unresolved_ids.append(item.item_id)
                preview_item = MaterializationItemPreview(
                    item_id=item.item_id,
                    day_index=item.day_index,
                    target_local_date=target_date,
                    local_time=item.local_time,
                    iana_timezone=item.iana_timezone,
                    target_basis=item.target_basis,
                    duration_minutes=item.duration_minutes,
                    is_hard_booking=item.is_hard_booking,
                    out_of_range=is_out_of_range,
                    dst_status=probe.status,
                    resolved_utc_instant=None,
                    resolved_offset_seconds=None,
                    requires_resolution=True,
                    probe=probe,
                )

        item_previews.append(preview_item)
        hashed_items.append(
            {
                "item_id": item.item_id,
                "title": item.title,
                "day_index": item.day_index,
                "leg_id": item.leg_id,
                "iana_timezone": item.iana_timezone,
                "local_time": item.local_time.isoformat() if item.local_time else None,
                "target_basis": item.target_basis,
                "duration_minutes": item.duration_minutes,
                "is_hard_booking": item.is_hard_booking,
                "ambiguous_policy": choice.ambiguous_policy,
                "nonexistent_policy": choice.nonexistent_policy,
                "out_of_range": is_out_of_range,
                "target_local_date": preview_item.target_local_date.isoformat(),
                "dst_status": preview_item.dst_status,
                "requires_resolution": preview_item.requires_resolution,
                "resolved_utc": format_utc_iso(preview_item.resolved_utc_instant)
                if preview_item.resolved_utc_instant
                else None,
                "resolved_offset_seconds": preview_item.resolved_offset_seconds,
            }
        )

    hb_conflicts: list[str] = []
    hb_bound: list[dict[str, object]] = []
    for hb in existing_hard_bookings:
        ev_date = hb.original_local_date if isinstance(hb, FixedInstantEvent) else hb.local_date
        hb_bound.append(
            {
                "event_id": hb.event_id,
                "is_hard_booking": hb.is_hard_booking,
                "date": ev_date.isoformat(),
            }
        )
        if not hb.is_hard_booking:
            continue
        if not (trip_start_date <= ev_date <= trip_end_date):
            hb_conflicts.append(hb.event_id)

    hash_payload = {
        "trip_start_date": trip_start_date.isoformat(),
        "total_days": total_days,
        "tzdb_version": tz_provider.tzdb_version,
        "rule_set_version": rule_set_version,
        "items": hashed_items,
        "out_of_range_item_ids": sorted(out_of_range_ids),
        "existing_hard_bookings": sorted(hb_bound, key=lambda r: str(r["event_id"])),
        "hard_booking_conflict_ids": sorted(hb_conflicts),
    }
    return MaterializationPreview(
        trip_start_date=trip_start_date,
        trip_end_date=trip_end_date,
        tzdb_version=tz_provider.tzdb_version,
        rule_set_version=rule_set_version,
        preview_hash=compute_jcs_sha256(hash_payload),
        items=tuple(item_previews),
        out_of_range_item_ids=tuple(sorted(out_of_range_ids)),
        unresolved_dst_item_ids=tuple(sorted(unresolved_ids)),
        hard_booking_conflict_ids=tuple(sorted(hb_conflicts)),
    )


def apply_materialize_trip_dates(
    *,
    trip_start_date: date,
    total_days: int,
    relative_items: tuple[RelativeDayItem, ...],
    preview: MaterializationPreview,
    existing_hard_bookings: tuple[ScheduledTimelineEvent, ...] = (),
    resolutions: dict[str, LocalTimeResolutionChoice] | None = None,
    confirm_hard_booking_needs_review: bool = False,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    rule_set_version: str = TIME_RULE_SET_VERSION,
) -> tuple[ScheduledTimelineEvent | CalendarDateOnly, ...]:
    """Atomic Phase-2 materialization; records tzdb_version and never guesses DST edge cases."""
    fresh = preview_materialize_trip_dates(
        trip_start_date=trip_start_date,
        total_days=total_days,
        relative_items=relative_items,
        existing_hard_bookings=existing_hard_bookings,
        resolutions=resolutions,
        tz_provider=tz_provider,
        rule_set_version=rule_set_version,
    )
    if fresh.preview_hash != preview.preview_hash:
        raise MaterializationBlockedError(
            "MATERIALIZATION_REPREVIEW_REQUIRED",
            "Materialization inputs or tzdb version changed since preview.",
        )
    if fresh.out_of_range_item_ids:
        raise MaterializationBlockedError(
            "RELATIVE_DAY_OUT_OF_TRIP_RANGE",
            f"Relative items exceed total_days={total_days}: "
            f"{', '.join(fresh.out_of_range_item_ids)}",
        )
    if fresh.unresolved_dst_item_ids:
        raise MaterializationBlockedError(
            "UNRESOLVED_DST_TIME",
            f"DST resolution required for items: {', '.join(fresh.unresolved_dst_item_ids)}",
        )
    if fresh.hard_booking_conflict_ids and not confirm_hard_booking_needs_review:
        raise MaterializationBlockedError(
            "HARD_BOOKING_OUTSIDE_MATERIALIZED_DATES",
            "Materialized trip range leaves HardBookings outside trip dates; confirm Needs Review.",
        )

    res_map = resolutions or {}
    materialized: list[ScheduledTimelineEvent | CalendarDateOnly] = []
    for item in relative_items:
        target_date = trip_start_date + timedelta(days=item.day_index - 1)
        if item.local_time is None:
            materialized.append(CalendarDateOnly(label=item.title, calendar_date=target_date))
            continue
        choice = res_map.get(item.item_id, LocalTimeResolutionChoice())
        if item.target_basis == "FIXED_INSTANT":
            materialized.append(
                FixedInstantEvent.from_local(
                    event_id=item.item_id,
                    title=item.title,
                    local_date=target_date,
                    local_time=item.local_time,
                    iana_timezone=item.iana_timezone,
                    ambiguous_policy=choice.ambiguous_policy,
                    nonexistent_policy=choice.nonexistent_policy,
                    is_hard_booking=item.is_hard_booking,
                    tz_provider=tz_provider,
                )
            )
        else:
            materialized.append(
                FixedLocalEvent.create(
                    event_id=item.item_id,
                    title=item.title,
                    local_date=target_date,
                    local_time=item.local_time,
                    iana_timezone=item.iana_timezone,
                    ambiguous_policy=choice.ambiguous_policy,
                    nonexistent_policy=choice.nonexistent_policy,
                    duration_minutes=item.duration_minutes,
                    is_hard_booking=item.is_hard_booking,
                    tz_provider=tz_provider,
                )
            )
    return tuple(materialized)


# ---------------------------------------------------------------------------
# tzdb_version Upgrade Audit (Non-Destructive Reminder Re-evaluation)
# ---------------------------------------------------------------------------

TzdbAuditKind = Literal[
    "FIXED_LOCAL_UTC_SHIFT",
    "FIXED_LOCAL_BECAME_AMBIGUOUS",
    "FIXED_LOCAL_BECAME_NONEXISTENT",
    "FIXED_INSTANT_LOCAL_DISPLAY_SHIFT",
]


@dataclass(frozen=True)
class TzdbAuditFinding:
    event_id: str
    kind: TzdbAuditKind
    old_tzdb_version: str
    new_tzdb_version: str
    old_utc_instant: datetime
    new_utc_instant: datetime | None
    old_offset_seconds: int
    new_offset_seconds: int | None
    reminder_reschedule_required: bool
    user_review_required: bool


def audit_tzdb_upgrade(
    events: tuple[ScheduledTimelineEvent, ...],
    *,
    new_tz_provider: TzProvider,
) -> tuple[TzdbAuditFinding, ...]:
    """Audit stored events against a newer tzdb_version WITHOUT mutating source records."""
    findings: list[TzdbAuditFinding] = []
    for ev in events:
        if isinstance(ev, FixedLocalEvent):
            probe = probe_local_time(
                ev.local_date,
                ev.local_time,
                ev.iana_timezone,
                tz_provider=new_tz_provider,
            )
            if probe.status == "UNAMBIGUOUS":
                cand = probe.candidates[0]
                if cand.utc_instant != ev.derived_utc_instant:
                    findings.append(
                        TzdbAuditFinding(
                            event_id=ev.event_id,
                            kind="FIXED_LOCAL_UTC_SHIFT",
                            old_tzdb_version=ev.tzdb_version,
                            new_tzdb_version=new_tz_provider.tzdb_version,
                            old_utc_instant=ev.derived_utc_instant,
                            new_utc_instant=cand.utc_instant,
                            old_offset_seconds=ev.offset_at_confirmation_seconds,
                            new_offset_seconds=cand.offset_seconds,
                            reminder_reschedule_required=True,
                            user_review_required=False,
                        )
                    )
            elif probe.status == "AMBIGUOUS_LOCAL_TIME":
                # Skip finding if the user already disambiguated this exact fold/offset/UTC.
                already_matched = any(
                    cand.utc_instant == ev.derived_utc_instant
                    and cand.offset_seconds == ev.offset_at_confirmation_seconds
                    and cand.fold == ev.fold
                    for cand in probe.candidates
                )
                if not already_matched:
                    findings.append(
                        TzdbAuditFinding(
                            event_id=ev.event_id,
                            kind="FIXED_LOCAL_BECAME_AMBIGUOUS",
                            old_tzdb_version=ev.tzdb_version,
                            new_tzdb_version=new_tz_provider.tzdb_version,
                            old_utc_instant=ev.derived_utc_instant,
                            new_utc_instant=None,
                            old_offset_seconds=ev.offset_at_confirmation_seconds,
                            new_offset_seconds=None,
                            reminder_reschedule_required=True,
                            user_review_required=True,
                        )
                    )
            else:
                findings.append(
                    TzdbAuditFinding(
                        event_id=ev.event_id,
                        kind="FIXED_LOCAL_BECAME_NONEXISTENT",
                        old_tzdb_version=ev.tzdb_version,
                        new_tzdb_version=new_tz_provider.tzdb_version,
                        old_utc_instant=ev.derived_utc_instant,
                        new_utc_instant=None,
                        old_offset_seconds=ev.offset_at_confirmation_seconds,
                        new_offset_seconds=None,
                        reminder_reschedule_required=True,
                        user_review_required=True,
                    )
                )
        else:
            # FIXED_INSTANT keeps its exact UTC instant; check whether local wall display shifted.
            new_tz = new_tz_provider.get_tzinfo(ev.iana_timezone)
            new_local = ev.utc_instant.astimezone(new_tz)
            new_off = _offset_seconds(new_local)
            if (
                new_local.date() != ev.original_local_date
                or new_local.time() != ev.original_local_time
                or new_off != ev.offset_at_confirmation_seconds
            ):
                findings.append(
                    TzdbAuditFinding(
                        event_id=ev.event_id,
                        kind="FIXED_INSTANT_LOCAL_DISPLAY_SHIFT",
                        old_tzdb_version=ev.tzdb_version,
                        new_tzdb_version=new_tz_provider.tzdb_version,
                        old_utc_instant=ev.utc_instant,
                        new_utc_instant=ev.utc_instant,
                        old_offset_seconds=ev.offset_at_confirmation_seconds,
                        new_offset_seconds=new_off,
                        reminder_reschedule_required=False,
                        user_review_required=True,
                    )
                )
    return tuple(findings)
