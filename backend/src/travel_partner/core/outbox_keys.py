"""Pure generation-aware outbox deduplication key & future-milestone helpers (ADR-007)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID


def _require_non_empty(value: str, *, field_name: str, max_length: int) -> str:
    if not value or value != value.strip() or len(value) > max_length:
        raise ValueError(f"{field_name} must be a non-empty canonical string (<= {max_length}).")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"{field_name} must not contain control characters.")
    return value


def _require_key_segment(value: str, *, field_name: str, max_length: int = 64) -> str:
    cleaned = _require_non_empty(value, field_name=field_name, max_length=max_length)
    if ":" in cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError(f"{field_name} must not contain ':' or whitespace.")
    return cleaned


def _require_positive_generation(value: int, *, field_name: str = "schedule_generation") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} must be a positive integer.")
    return value


def format_utc_iso_canonical(value: datetime) -> str:
    """Format a timezone-aware datetime canonically in UTC ISO-8601."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Datetime values must be timezone-aware.")
    utc_dt = value.astimezone(UTC)
    if utc_dt.microsecond == 0:
        return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def build_lifecycle_dedup_key(
    *,
    trip_id: UUID | str,
    target_status: str,
    boundary_utc: datetime,
    schedule_generation: int,
) -> str:
    """Build generation-aware dedup key for trip lifecycle auto-transition intents (ADR-007)."""
    clean_trip = _require_key_segment(str(trip_id), field_name="trip_id", max_length=64)
    if target_status not in {"ACTIVE", "COMPLETED"}:
        raise ValueError("target_status must be 'ACTIVE' or 'COMPLETED'.")
    gen = _require_positive_generation(schedule_generation)
    key = (
        f"trip.lifecycle:{clean_trip}:{target_status}:"
        f"{format_utc_iso_canonical(boundary_utc)}:gen{gen}"
    )
    return _require_non_empty(key, field_name="dedup_key", max_length=255)


def build_notification_dedup_key(
    *,
    channel: str,
    recipient_account_id: UUID | str,
    source_entity_type: str,
    source_entity_id: UUID | str,
    milestone_kind: str,
    occurrence_utc: datetime,
    schedule_generation: int,
) -> str:
    """Build generation-aware dedup key for notification/reminder intents (ADR-007 §3.5)."""
    clean_channel = _require_key_segment(channel, field_name="channel", max_length=32)
    clean_recipient = _require_key_segment(
        str(recipient_account_id), field_name="recipient_account_id", max_length=64
    )
    clean_entity_type = _require_key_segment(
        source_entity_type, field_name="source_entity_type", max_length=32
    )
    clean_entity_id = _require_key_segment(
        str(source_entity_id), field_name="source_entity_id", max_length=64
    )
    clean_milestone = _require_key_segment(
        milestone_kind, field_name="milestone_kind", max_length=48
    )
    gen = _require_positive_generation(schedule_generation)
    key = (
        f"notify:{clean_channel}:{clean_recipient}:{clean_entity_type}:"
        f"{clean_entity_id}:{clean_milestone}:"
        f"{format_utc_iso_canonical(occurrence_utc)}:gen{gen}"
    )
    return _require_non_empty(key, field_name="dedup_key", max_length=255)


def is_future_milestone(occurrence_utc: datetime, *, now: datetime) -> bool:
    """Return True strictly when occurrence_utc > now (prevents back-firing past milestones)."""
    if occurrence_utc.tzinfo is None or occurrence_utc.utcoffset() is None:
        raise ValueError("occurrence_utc must be timezone-aware.")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware.")
    return occurrence_utc.astimezone(UTC) > now.astimezone(UTC)


def schedule_generation_matches(
    *,
    authoritative_generation: int,
    job_generation: int,
) -> bool:
    """Verify whether a job's schedule_generation still matches the authoritative DB generation."""
    auth = _require_positive_generation(
        authoritative_generation, field_name="authoritative_generation"
    )
    job = _require_positive_generation(job_generation, field_name="job_generation")
    return auth == job
