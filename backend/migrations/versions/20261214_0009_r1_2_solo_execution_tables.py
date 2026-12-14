"""Add normalized R1.2-B2 execution tables, composite FKs, RLS, and deterministic backfill.

Revision ID: 20261214_0009
Revises: 20261209_0008
Create Date: 2026-12-14 10:45:00+07:00
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

from travel_partner.modules.itinerary.domain.records import (
    deterministic_booking_uuid,
    deterministic_schedule_item_uuid,
)

revision: str = "20261214_0009"
down_revision: str | Sequence[str] | None = "20261209_0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW_TRIP_SCOPED_TABLES: tuple[str, ...] = (
    "bookings",
    "schedule_items",
    "trip_lodgings",
    "checklist_items",
    "budget_booking_commitments",
)

_ALLOWED_TARGET_KINDS = frozenset({"LEG", "TRANSIT", "BOUNDARY_TRANSIT", "DAY_TRIP"})
_ALLOWED_LEGACY_BOOKING_STATUSES = frozenset({"ACTIVE", "NEEDS_REVIEW"})
_ALLOWED_FIXITIES = frozenset({"FLEXIBLE", "PINNED", "HARD_BOOKING"})
_ALLOWED_PLAN_STATUSES = frozenset({"SCHEDULED", "UNSCHEDULED", "NEEDS_REVIEW"})
_ALLOWED_AMBIGUOUS = frozenset({"REJECT", "EARLIER", "LATER"})
_ALLOWED_NONEXISTENT = frozenset({"REJECT", "NEXT_VALID", "SHIFT_FORWARD"})


def _rls_predicate(table_name: str) -> str:
    return (
        "owner_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid "  # noqa: S608
        "AND EXISTS ("
        "SELECT 1 FROM public.trip_memberships tm "
        f"WHERE tm.scope_id = {table_name}.scope_id "
        f"AND tm.trip_id = {table_name}.trip_id "
        "AND tm.account_id = NULLIF(current_setting('app.account_id', true), '')::uuid "
        "AND tm.status = 'ACTIVE'"
        ")"
    )


def _require_non_blank_str(raw: Any, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise RuntimeError(f"Migration 0009 backfill failed: invalid {label}: {raw!r}")
    return raw


def _require_strict_int(raw: Any, label: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise RuntimeError(f"Migration 0009 backfill failed: {label} must be int, got {raw!r}")
    return raw


def _parse_iso_date(raw: Any) -> date | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        return None


def _parse_iso_time(raw: Any) -> time | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if len(text) == 5:
        text = f"{text}:00"
    try:
        return time.fromisoformat(text)
    except ValueError:
        return None


def _parse_utc_datetime(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt


def _extract_materialized_temporal(
    mat_event: dict[str, Any] | None,
    *,
    default_duration_minutes: int | None,
) -> dict[str, Any]:
    """Derive normalized temporal columns from an optional TIME-01 materialized event."""
    if not isinstance(mat_event, dict):
        return {
            "time_basis": "RELATIVE_DAY",
            "start_utc": None,
            "end_utc": None,
            "local_date": None,
            "local_time": None,
            "iana_timezone": None,
            "offset_seconds": None,
            "fold": None,
            "ambiguous_policy": None,
            "nonexistent_policy": None,
            "tzdb_version": None,
            "duration_minutes": default_duration_minutes,
        }

    raw_basis = str(mat_event.get("time_basis", ""))
    if raw_basis not in ("FIXED_INSTANT", "FIXED_LOCAL"):
        return {
            "time_basis": "RELATIVE_DAY",
            "start_utc": None,
            "end_utc": None,
            "local_date": None,
            "local_time": _parse_iso_time(mat_event.get("local_time")),
            "iana_timezone": (
                str(mat_event["iana_timezone"]).strip()
                if isinstance(mat_event.get("iana_timezone"), str)
                and str(mat_event["iana_timezone"]).strip()
                else None
            ),
            "offset_seconds": None,
            "fold": None,
            "ambiguous_policy": None,
            "nonexistent_policy": None,
            "tzdb_version": None,
            "duration_minutes": default_duration_minutes,
        }

    start_utc = _parse_utc_datetime(mat_event.get("utc_instant"))
    dur_raw = mat_event.get("duration_minutes")
    duration_minutes = default_duration_minutes
    if isinstance(dur_raw, int) and not isinstance(dur_raw, bool) and 1 <= dur_raw <= 20160:
        duration_minutes = dur_raw
    end_utc = (
        start_utc + timedelta(minutes=duration_minutes)
        if start_utc is not None and duration_minutes is not None
        else start_utc
    )
    local_date = _parse_iso_date(mat_event.get("local_date"))
    local_time = _parse_iso_time(mat_event.get("local_time"))
    tz_raw = mat_event.get("iana_timezone")
    iana_timezone = tz_raw.strip() if isinstance(tz_raw, str) and tz_raw.strip() else None
    off_raw = mat_event.get("offset_at_confirmation_seconds")
    offset_seconds = off_raw if isinstance(off_raw, int) and not isinstance(off_raw, bool) else None
    fold_raw = mat_event.get("fold")
    fold = fold_raw if fold_raw in (0, 1) and not isinstance(fold_raw, bool) else None
    dis_raw = mat_event.get("disambiguation")
    ambiguous_policy = (
        dis_raw if isinstance(dis_raw, str) and dis_raw in _ALLOWED_AMBIGUOUS else None
    )
    nonex_raw = mat_event.get("nonexistent_policy")
    nonexistent_policy = (
        nonex_raw if isinstance(nonex_raw, str) and nonex_raw in _ALLOWED_NONEXISTENT else None
    )
    tzdb_raw = mat_event.get("tzdb_version")
    tzdb_version = tzdb_raw.strip() if isinstance(tzdb_raw, str) and tzdb_raw.strip() else None
    return {
        "time_basis": raw_basis,
        "start_utc": start_utc,
        "end_utc": end_utc,
        "local_date": local_date,
        "local_time": local_time,
        "iana_timezone": iana_timezone,
        "offset_seconds": offset_seconds,
        "fold": fold,
        "ambiguous_policy": ambiguous_policy,
        "nonexistent_policy": nonexistent_policy,
        "tzdb_version": tzdb_version,
        "duration_minutes": duration_minutes,
    }


def _backfill_normalized_execution_rows(conn: sa.Connection) -> None:
    """Deterministically backfill legacy JSON bookings/items and assert strict parity."""
    plans = (
        conn.execute(
            sa.text(
                "SELECT id, trip_id, scope_id, owner_account_id, "
                "       bookings_json, schedule_items_json, materialized_events_json, "
                "       created_at, updated_at "
                "FROM public.trip_plans "
                "ORDER BY id ASC"
            )
        )
        .mappings()
        .all()
    )

    owned_places_rows = conn.execute(
        sa.text("SELECT id, owner_account_id FROM public.places")
    ).all()
    owned_places: set[tuple[UUID, UUID]] = {
        (
            row[0] if isinstance(row[0], UUID) else UUID(str(row[0])),
            row[1] if isinstance(row[1], UUID) else UUID(str(row[1])),
        )
        for row in owned_places_rows
    }

    for plan in plans:
        plan_id = plan["id"] if isinstance(plan["id"], UUID) else UUID(str(plan["id"]))
        trip_id = (
            plan["trip_id"] if isinstance(plan["trip_id"], UUID) else UUID(str(plan["trip_id"]))
        )
        scope_id = str(plan["scope_id"])
        owner_id = (
            plan["owner_account_id"]
            if isinstance(plan["owner_account_id"], UUID)
            else UUID(str(plan["owner_account_id"]))
        )
        raw_bookings = plan["bookings_json"]
        raw_items = plan["schedule_items_json"]
        raw_mat_events = plan["materialized_events_json"]
        created_at = plan["created_at"]
        updated_at = plan["updated_at"]

        if not isinstance(raw_bookings, list):
            raise RuntimeError(
                f"Migration 0009 backfill failed: plan {plan_id} bookings_json is not a list."
            )
        if not isinstance(raw_items, list):
            raise RuntimeError(
                f"Migration 0009 backfill failed: plan {plan_id} schedule_items_json is not a list."
            )
        mat_by_key: dict[str, dict[str, Any]] = {}
        if isinstance(raw_mat_events, list):
            for ev in raw_mat_events:
                if isinstance(ev, dict) and isinstance(ev.get("item_id"), str):
                    mat_by_key[ev["item_id"]] = ev

        expected_bookings_projection: list[dict[str, Any]] = []
        booking_uuid_by_key: dict[str, UUID] = {}

        for idx, raw_bk in enumerate(raw_bookings):
            if not isinstance(raw_bk, dict):
                raise RuntimeError(
                    f"Migration 0009 backfill failed: plan {plan_id} booking[{idx}] "
                    "is not an object."
                )
            booking_key = _require_non_blank_str(
                raw_bk.get("booking_id"), f"plan {plan_id} booking[{idx}].booking_id"
            )
            if booking_key in booking_uuid_by_key:
                raise RuntimeError(
                    f"Migration 0009 backfill failed: duplicate booking_id {booking_key!r} "
                    f"in plan {plan_id}."
                )
            title = _require_non_blank_str(
                raw_bk.get("title"), f"plan {plan_id} booking[{idx}].title"
            )
            is_hard = raw_bk.get("is_hard_booking")
            if not isinstance(is_hard, bool):
                raise RuntimeError(
                    f"Migration 0009 backfill failed: plan {plan_id} booking {booking_key!r} "
                    f"is_hard_booking must be bool."
                )
            target_kind = _require_non_blank_str(
                raw_bk.get("target_kind"), f"plan {plan_id} booking {booking_key!r}.target_kind"
            )
            if target_kind not in _ALLOWED_TARGET_KINDS:
                raise RuntimeError(
                    f"Migration 0009 backfill failed: plan {plan_id} booking {booking_key!r} "
                    f"has invalid target_kind {target_kind!r}."
                )
            target_id = _require_non_blank_str(
                raw_bk.get("target_id"), f"plan {plan_id} booking {booking_key!r}.target_id"
            )
            raw_day = raw_bk.get("scheduled_day")
            scheduled_day: int | None = None
            if raw_day is not None:
                scheduled_day = _require_strict_int(
                    raw_day, f"plan {plan_id} booking {booking_key!r}.scheduled_day"
                )
                if not (1 <= scheduled_day <= 90):
                    raise RuntimeError(
                        f"Migration 0009 backfill failed: plan {plan_id} booking {booking_key!r} "
                        f"scheduled_day={scheduled_day} out of range 1..90."
                    )
            raw_status = raw_bk.get("status", "ACTIVE")
            if (
                not isinstance(raw_status, str)
                or raw_status not in _ALLOWED_LEGACY_BOOKING_STATUSES
            ):
                raise RuntimeError(
                    f"Migration 0009 backfill failed: plan {plan_id} booking {booking_key!r} "
                    f"has invalid legacy status {raw_status!r}."
                )

            booking_uuid = deterministic_booking_uuid(plan_id, booking_key)
            booking_uuid_by_key[booking_key] = booking_uuid
            temporal = _extract_materialized_temporal(
                mat_by_key.get(booking_key),
                default_duration_minutes=None,
            )

            conn.execute(
                sa.text(
                    "INSERT INTO public.bookings ("
                    "  id, plan_id, trip_id, scope_id, owner_account_id, booking_key, "
                    "  sort_order, title, is_hard_booking, target_kind, target_id, "
                    "  scheduled_day, status, time_basis, start_utc, end_utc, "
                    "  local_date, local_time, iana_timezone, offset_seconds, fold, "
                    "  ambiguous_policy, nonexistent_policy, tzdb_version, "
                    "  duration_minutes, check_in_buffer_minutes, provider_name, "
                    "  confirmation_ref_redacted, confirmation_ref_encrypted_or_redacted, "
                    "  source_amount_minor, source_currency, converted_trip_minor, "
                    "  trip_currency, fx_snapshot_id, linked_estimate_key, "
                    "  free_cancellation_deadline_utc, place_id, notes, version, "
                    "  deleted_at, created_at, updated_at"
                    ") VALUES ("
                    "  :id, :plan_id, :trip_id, :scope_id, :owner_account_id, "
                    "  :booking_key, :sort_order, :title, :is_hard_booking, :target_kind, "
                    "  :target_id, :scheduled_day, :status, :time_basis, :start_utc, "
                    "  :end_utc, :local_date, :local_time, :iana_timezone, "
                    "  :offset_seconds, :fold, :ambiguous_policy, :nonexistent_policy, "
                    "  :tzdb_version, :duration_minutes, 0, '', NULL, NULL, "
                    "  NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '', 1, NULL, "
                    "  :created_at, :updated_at"
                    ")"
                ),
                {
                    "id": booking_uuid,
                    "plan_id": plan_id,
                    "trip_id": trip_id,
                    "scope_id": scope_id,
                    "owner_account_id": owner_id,
                    "booking_key": booking_key,
                    "sort_order": idx,
                    "title": title,
                    "is_hard_booking": is_hard,
                    "target_kind": target_kind,
                    "target_id": target_id,
                    "scheduled_day": scheduled_day,
                    "status": raw_status,
                    "time_basis": temporal["time_basis"],
                    "start_utc": temporal["start_utc"],
                    "end_utc": temporal["end_utc"],
                    "local_date": temporal["local_date"],
                    "local_time": temporal["local_time"],
                    "iana_timezone": temporal["iana_timezone"],
                    "offset_seconds": temporal["offset_seconds"],
                    "fold": temporal["fold"],
                    "ambiguous_policy": temporal["ambiguous_policy"],
                    "nonexistent_policy": temporal["nonexistent_policy"],
                    "tzdb_version": temporal["tzdb_version"],
                    "duration_minutes": temporal["duration_minutes"],
                    "created_at": created_at,
                    "updated_at": updated_at,
                },
            )
            expected_bookings_projection.append(
                {
                    "booking_id": booking_key,
                    "title": title,
                    "is_hard_booking": is_hard,
                    "target_kind": target_kind,
                    "target_id": target_id,
                    "scheduled_day": scheduled_day,
                    "status": raw_status,
                }
            )

        expected_items_projection: list[dict[str, Any]] = []
        seen_item_keys: set[str] = set()

        for idx, raw_it in enumerate(raw_items):
            if not isinstance(raw_it, dict):
                raise RuntimeError(
                    f"Migration 0009 backfill failed: plan {plan_id} schedule_item[{idx}] "
                    "is not an object."
                )
            item_key = _require_non_blank_str(
                raw_it.get("item_id"), f"plan {plan_id} schedule_item[{idx}].item_id"
            )
            if item_key in seen_item_keys:
                raise RuntimeError(
                    f"Migration 0009 backfill failed: duplicate item_id {item_key!r} "
                    f"in plan {plan_id}."
                )
            seen_item_keys.add(item_key)

            title = _require_non_blank_str(
                raw_it.get("title"), f"plan {plan_id} schedule_item {item_key!r}.title"
            )
            leg_id_raw = raw_it.get("leg_id")
            leg_key: str | None = None
            if leg_id_raw is not None:
                leg_key = _require_non_blank_str(
                    leg_id_raw, f"plan {plan_id} schedule_item {item_key!r}.leg_id"
                )
            dt_id_raw = raw_it.get("day_trip_id")
            day_trip_key: str | None = None
            if dt_id_raw is not None:
                day_trip_key = _require_non_blank_str(
                    dt_id_raw, f"plan {plan_id} schedule_item {item_key!r}.day_trip_id"
                )
            raw_day_idx = raw_it.get("day_index")
            day_index: int | None = None
            if raw_day_idx is not None:
                day_index = _require_strict_int(
                    raw_day_idx, f"plan {plan_id} schedule_item {item_key!r}.day_index"
                )
                if not (1 <= day_index <= 90):
                    raise RuntimeError(
                        f"Migration 0009 backfill failed: plan {plan_id} schedule_item "
                        f"{item_key!r} day_index={day_index} out of range 1..90."
                    )
            start_minute = _require_strict_int(
                raw_it.get("start_minute"),
                f"plan {plan_id} schedule_item {item_key!r}.start_minute",
            )
            end_minute = _require_strict_int(
                raw_it.get("end_minute"),
                f"plan {plan_id} schedule_item {item_key!r}.end_minute",
            )
            if not (0 <= start_minute <= 1439) or not (start_minute <= end_minute <= 2880):
                raise RuntimeError(
                    f"Migration 0009 backfill failed: plan {plan_id} schedule_item {item_key!r} "
                    f"has invalid minute range {start_minute}..{end_minute}."
                )
            fixity = raw_it.get("fixity", "FLEXIBLE")
            if not isinstance(fixity, str) or fixity not in _ALLOWED_FIXITIES:
                raise RuntimeError(
                    f"Migration 0009 backfill failed: plan {plan_id} schedule_item {item_key!r} "
                    f"has invalid fixity {fixity!r}."
                )
            plan_status = raw_it.get("status", "SCHEDULED")
            if not isinstance(plan_status, str) or plan_status not in _ALLOWED_PLAN_STATUSES:
                raise RuntimeError(
                    f"Migration 0009 backfill failed: plan {plan_id} schedule_item {item_key!r} "
                    f"has invalid status {plan_status!r}."
                )

            raw_booking_ref = raw_it.get("booking_id")
            linked_booking_uuid: UUID | None = None
            linked_booking_key: str | None = None
            if raw_booking_ref is not None:
                linked_booking_key = _require_non_blank_str(
                    raw_booking_ref, f"plan {plan_id} schedule_item {item_key!r}.booking_id"
                )
                linked_booking_uuid = booking_uuid_by_key.get(linked_booking_key)
                if linked_booking_uuid is None:
                    raise RuntimeError(
                        f"Migration 0009 backfill failed: plan {plan_id} schedule_item "
                        f"{item_key!r} references missing booking_id {linked_booking_key!r}."
                    )

            raw_place_ref = raw_it.get("place_id")
            place_uuid: UUID | None = None
            legacy_place_key: str | None = None
            if raw_place_ref is not None:
                place_str = _require_non_blank_str(
                    raw_place_ref, f"plan {plan_id} schedule_item {item_key!r}.place_id"
                )
                try:
                    candidate_place_uuid = UUID(place_str)
                except ValueError:
                    candidate_place_uuid = None
                if (
                    candidate_place_uuid is not None
                    and (candidate_place_uuid, owner_id) in owned_places
                ):
                    place_uuid = candidate_place_uuid
                else:
                    legacy_place_key = place_str

            raw_participants = raw_it.get("participants", ["owner"])
            if not isinstance(raw_participants, list) or not all(
                isinstance(p, str) and p.strip() for p in raw_participants
            ):
                raise RuntimeError(
                    f"Migration 0009 backfill failed: plan {plan_id} schedule_item {item_key!r} "
                    "has invalid participants."
                )
            participants = [str(p) for p in raw_participants]

            derived_duration = max(1, end_minute - start_minute)
            temporal = _extract_materialized_temporal(
                mat_by_key.get(item_key),
                default_duration_minutes=derived_duration,
            )
            local_time_val = temporal["local_time"]
            if local_time_val is None:
                local_time_val = time(start_minute // 60, start_minute % 60, 0)

            item_uuid = deterministic_schedule_item_uuid(plan_id, item_key)
            conn.execute(
                sa.text(
                    "INSERT INTO public.schedule_items ("
                    "  id, plan_id, trip_id, scope_id, owner_account_id, item_key, "
                    "  sort_order, leg_key, day_trip_key, title, kind, fixity, "
                    "  plan_status, execution_status, day_index, start_minute, end_minute, "
                    "  time_basis, start_utc, end_utc, local_date, local_time, "
                    "  iana_timezone, offset_seconds, fold, ambiguous_policy, "
                    "  nonexistent_policy, tzdb_version, duration_minutes, booking_id, "
                    "  place_id, legacy_place_key, child_place_ids_json, "
                    "  participants_json, meals_included_json, is_meal, is_must_go, "
                    "  indoor_suitable, dismissed_warnings_json, segment_transport_json, "
                    "  notes, version, deleted_at, created_at, updated_at"
                    ") VALUES ("
                    "  :id, :plan_id, :trip_id, :scope_id, :owner_account_id, :item_key, "
                    "  :sort_order, :leg_key, :day_trip_key, :title, 'SINGLE_PLACE', "
                    "  :fixity, :plan_status, 'PLANNED', :day_index, :start_minute, "
                    "  :end_minute, :time_basis, :start_utc, :end_utc, :local_date, "
                    "  :local_time, :iana_timezone, :offset_seconds, :fold, "
                    "  :ambiguous_policy, :nonexistent_policy, :tzdb_version, "
                    "  :duration_minutes, :booking_id, :place_id, :legacy_place_key, "
                    "  '[]'::jsonb, CAST(:participants_json AS jsonb), '[]'::jsonb, "
                    "  false, false, NULL, '[]'::jsonb, NULL, '', 1, NULL, "
                    "  :created_at, :updated_at"
                    ")"
                ),
                {
                    "id": item_uuid,
                    "plan_id": plan_id,
                    "trip_id": trip_id,
                    "scope_id": scope_id,
                    "owner_account_id": owner_id,
                    "item_key": item_key,
                    "sort_order": idx,
                    "leg_key": leg_key,
                    "day_trip_key": day_trip_key,
                    "title": title,
                    "fixity": fixity,
                    "plan_status": plan_status,
                    "day_index": day_index,
                    "start_minute": start_minute,
                    "end_minute": end_minute,
                    "time_basis": temporal["time_basis"],
                    "start_utc": temporal["start_utc"],
                    "end_utc": temporal["end_utc"],
                    "local_date": temporal["local_date"],
                    "local_time": local_time_val,
                    "iana_timezone": temporal["iana_timezone"],
                    "offset_seconds": temporal["offset_seconds"],
                    "fold": temporal["fold"],
                    "ambiguous_policy": temporal["ambiguous_policy"],
                    "nonexistent_policy": temporal["nonexistent_policy"],
                    "tzdb_version": temporal["tzdb_version"],
                    "duration_minutes": temporal["duration_minutes"] or derived_duration,
                    "booking_id": linked_booking_uuid,
                    "place_id": place_uuid,
                    "legacy_place_key": legacy_place_key,
                    "participants_json": json.dumps(participants),
                    "created_at": created_at,
                    "updated_at": updated_at,
                },
            )
            expected_items_projection.append(
                {
                    "item_id": item_key,
                    "leg_id": leg_key,
                    "day_trip_id": day_trip_key,
                    "title": title,
                    "day_index": day_index,
                    "start_minute": start_minute,
                    "end_minute": end_minute,
                    "fixity": fixity,
                    "booking_id": linked_booking_key,
                    "place_id": str(place_uuid) if place_uuid is not None else legacy_place_key,
                    "participants": participants,
                    "status": plan_status,
                }
            )

        # Mandatory post-backfill row-count and canonical projection parity assertion.
        actual_bookings = _project_plan_bookings_json(conn, plan_id)
        actual_items = _project_plan_schedule_items_json(conn, plan_id)
        if len(actual_bookings) != len(expected_bookings_projection) or (
            actual_bookings != expected_bookings_projection
        ):
            raise RuntimeError(
                f"Migration 0009 backfill parity mismatch for bookings on plan {plan_id}."
            )
        if len(actual_items) != len(expected_items_projection) or (
            actual_items != expected_items_projection
        ):
            raise RuntimeError(
                f"Migration 0009 backfill parity mismatch for schedule_items on plan {plan_id}."
            )


def _project_plan_bookings_json(conn: sa.Connection, plan_id: UUID) -> list[dict[str, Any]]:
    rows = (
        conn.execute(
            sa.text(
                "SELECT booking_key, title, is_hard_booking, target_kind, target_id, "
                "       scheduled_day, status "
                "FROM public.bookings "
                "WHERE plan_id = :plan_id "
                "  AND deleted_at IS NULL "
                "  AND status IN ('ACTIVE', 'NEEDS_REVIEW') "
                "ORDER BY sort_order ASC, booking_key ASC"
            ),
            {"plan_id": plan_id},
        )
        .mappings()
        .all()
    )
    return [
        {
            "booking_id": str(r["booking_key"]),
            "title": str(r["title"]),
            "is_hard_booking": bool(r["is_hard_booking"]),
            "target_kind": str(r["target_kind"]),
            "target_id": str(r["target_id"]),
            "scheduled_day": int(r["scheduled_day"]) if r["scheduled_day"] is not None else None,
            "status": str(r["status"]),
        }
        for r in rows
    ]


def _project_plan_schedule_items_json(conn: sa.Connection, plan_id: UUID) -> list[dict[str, Any]]:
    rows = (
        conn.execute(
            sa.text(
                "SELECT si.item_key, si.leg_key, si.day_trip_key, si.title, si.day_index, "
                "       si.start_minute, si.end_minute, si.fixity, bk.booking_key, "
                "       si.place_id, si.legacy_place_key, si.participants_json, si.plan_status "
                "FROM public.schedule_items si "
                "LEFT JOIN public.bookings bk ON bk.id = si.booking_id "
                "WHERE si.plan_id = :plan_id "
                "  AND si.deleted_at IS NULL "
                "ORDER BY si.sort_order ASC, si.item_key ASC"
            ),
            {"plan_id": plan_id},
        )
        .mappings()
        .all()
    )
    projected: list[dict[str, Any]] = []
    for r in rows:
        place_val: str | None = (
            str(r["place_id"])
            if r["place_id"] is not None
            else (str(r["legacy_place_key"]) if r["legacy_place_key"] is not None else None)
        )
        participants = (
            [str(p) for p in r["participants_json"]]
            if isinstance(r["participants_json"], list)
            else ["owner"]
        )
        projected.append(
            {
                "item_id": str(r["item_key"]),
                "leg_id": str(r["leg_key"]) if r["leg_key"] is not None else None,
                "day_trip_id": str(r["day_trip_key"]) if r["day_trip_key"] is not None else None,
                "title": str(r["title"]),
                "day_index": int(r["day_index"]) if r["day_index"] is not None else None,
                "start_minute": int(r["start_minute"]),
                "end_minute": int(r["end_minute"]),
                "fixity": str(r["fixity"]),
                "booking_id": str(r["booking_key"]) if r["booking_key"] is not None else None,
                "place_id": place_val,
                "participants": participants,
                "status": str(r["plan_status"]),
            }
        )
    return projected


def _reproject_normalized_to_legacy_json(conn: sa.Connection) -> None:
    """Re-project active normalized rows back into trip_plans JSON before downgrade drops."""
    plan_ids = (
        conn.execute(sa.text("SELECT id FROM public.trip_plans ORDER BY id ASC")).scalars().all()
    )
    for raw_pid in plan_ids:
        plan_id = raw_pid if isinstance(raw_pid, UUID) else UUID(str(raw_pid))
        projected_bookings = _project_plan_bookings_json(conn, plan_id)
        projected_items = _project_plan_schedule_items_json(conn, plan_id)
        conn.execute(
            sa.text(
                "UPDATE public.trip_plans "
                "SET bookings_json = CAST(:bookings_json AS jsonb), "
                "    schedule_items_json = CAST(:schedule_items_json AS jsonb) "
                "WHERE id = :plan_id"
            ),
            {
                "plan_id": plan_id,
                "bookings_json": json.dumps(projected_bookings),
                "schedule_items_json": json.dumps(projected_items),
            },
        )


def upgrade() -> None:
    # 1. Parent composite unique constraints enabling database-enforced cross-trip/owner FKs.
    op.create_unique_constraint(
        "uq_trip_plans_id_trip_owner",
        "trip_plans",
        ["id", "trip_id", "scope_id", "owner_account_id"],
    )
    op.create_unique_constraint(
        "uq_trip_budget_states_id_trip_owner",
        "trip_budget_states",
        ["id", "trip_id", "scope_id", "owner_account_id"],
    )
    op.create_unique_constraint(
        "uq_fx_rate_snapshots_id_trip_owner",
        "fx_rate_snapshots",
        ["id", "trip_id", "scope_id", "owner_account_id"],
    )
    op.create_unique_constraint(
        "uq_places_id_owner",
        "places",
        ["id", "owner_account_id"],
    )

    # 2. Additive columns on trip_legs and places.
    op.add_column(
        "trip_legs",
        sa.Column(
            "transport_settings_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.add_column(
        "places",
        sa.Column(
            "requires_advance_booking",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.add_column(
        "places",
        sa.Column("advance_booking_lead_days", sa.SmallInteger(), nullable=True),
    )
    op.add_column(
        "places",
        sa.Column("suggested_duration_minutes", sa.SmallInteger(), nullable=True),
    )
    op.add_column(
        "places",
        sa.Column(
            "peak_hours_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.create_check_constraint(
        op.f("ck_places_advance_booking_lead_days_range"),
        "places",
        "advance_booking_lead_days IS NULL OR advance_booking_lead_days BETWEEN 0 AND 365",
    )
    op.create_check_constraint(
        op.f("ck_places_suggested_duration_range"),
        "places",
        "suggested_duration_minutes IS NULL OR suggested_duration_minutes BETWEEN 5 AND 1440",
    )

    # 3. Authoritative normalized public.bookings.
    op.create_table(
        "bookings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("booking_key", sa.String(length=96), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("is_hard_booking", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("target_kind", sa.String(length=24), nullable=False),
        sa.Column("target_id", sa.String(length=96), nullable=False),
        sa.Column("scheduled_day", sa.SmallInteger(), nullable=True),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'ACTIVE'"), nullable=False
        ),
        sa.Column(
            "time_basis",
            sa.String(length=16),
            server_default=sa.text("'RELATIVE_DAY'"),
            nullable=False,
        ),
        sa.Column("start_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("local_date", sa.Date(), nullable=True),
        sa.Column("local_time", sa.Time(), nullable=True),
        sa.Column("iana_timezone", sa.String(length=64), nullable=True),
        sa.Column("offset_seconds", sa.Integer(), nullable=True),
        sa.Column("fold", sa.SmallInteger(), nullable=True),
        sa.Column("ambiguous_policy", sa.String(length=16), nullable=True),
        sa.Column("nonexistent_policy", sa.String(length=16), nullable=True),
        sa.Column("tzdb_version", sa.String(length=32), nullable=True),
        sa.Column("duration_minutes", sa.Integer(), nullable=True),
        sa.Column(
            "check_in_buffer_minutes",
            sa.SmallInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "provider_name", sa.String(length=160), server_default=sa.text("''"), nullable=False
        ),
        sa.Column("confirmation_ref_redacted", sa.String(length=64), nullable=True),
        sa.Column("confirmation_ref_encrypted_or_redacted", sa.String(length=512), nullable=True),
        sa.Column("source_amount_minor", sa.BigInteger(), nullable=True),
        sa.Column("source_currency", sa.CHAR(length=3), nullable=True),
        sa.Column("converted_trip_minor", sa.BigInteger(), nullable=True),
        sa.Column("trip_currency", sa.CHAR(length=3), nullable=True),
        sa.Column("fx_snapshot_id", sa.Uuid(), nullable=True),
        sa.Column("linked_estimate_key", sa.String(length=64), nullable=True),
        sa.Column("free_cancellation_deadline_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("place_id", sa.Uuid(), nullable=True),
        sa.Column("notes", sa.String(length=2000), server_default=sa.text("''"), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(booking_key) <> ''",
            name=op.f("ck_bookings_booking_key_non_blank"),
        ),
        sa.CheckConstraint("sort_order >= 0", name=op.f("ck_bookings_sort_order_non_negative")),
        sa.CheckConstraint("btrim(title) <> ''", name=op.f("ck_bookings_title_non_blank")),
        sa.CheckConstraint(
            "target_kind IN ('LEG', 'TRANSIT', 'BOUNDARY_TRANSIT', 'DAY_TRIP')",
            name=op.f("ck_bookings_target_kind_valid"),
        ),
        sa.CheckConstraint("btrim(target_id) <> ''", name=op.f("ck_bookings_target_id_non_blank")),
        sa.CheckConstraint(
            "scheduled_day IS NULL OR scheduled_day BETWEEN 1 AND 90",
            name=op.f("ck_bookings_scheduled_day_range"),
        ),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'NEEDS_REVIEW', 'CANCELLED')",
            name=op.f("ck_bookings_status_valid"),
        ),
        sa.CheckConstraint(
            "time_basis IN ('FIXED_INSTANT', 'FIXED_LOCAL', 'RELATIVE_DAY')",
            name=op.f("ck_bookings_time_basis_valid"),
        ),
        sa.CheckConstraint(
            "iana_timezone IS NULL OR btrim(iana_timezone) <> ''",
            name=op.f("ck_bookings_iana_timezone_non_blank"),
        ),
        sa.CheckConstraint("fold IS NULL OR fold IN (0, 1)", name=op.f("ck_bookings_fold_valid")),
        sa.CheckConstraint(
            "ambiguous_policy IS NULL OR ambiguous_policy IN ('REJECT', 'EARLIER', 'LATER')",
            name=op.f("ck_bookings_ambiguous_policy_valid"),
        ),
        sa.CheckConstraint(
            "nonexistent_policy IS NULL OR "
            "nonexistent_policy IN ('REJECT', 'NEXT_VALID', 'SHIFT_FORWARD')",
            name=op.f("ck_bookings_nonexistent_policy_valid"),
        ),
        sa.CheckConstraint(
            "duration_minutes IS NULL OR duration_minutes BETWEEN 1 AND 20160",
            name=op.f("ck_bookings_duration_minutes_range"),
        ),
        sa.CheckConstraint(
            "check_in_buffer_minutes BETWEEN 0 AND 1440",
            name=op.f("ck_bookings_check_in_buffer_range"),
        ),
        sa.CheckConstraint(
            "start_utc IS NULL OR end_utc IS NULL OR end_utc >= start_utc",
            name=op.f("ck_bookings_end_after_start"),
        ),
        sa.CheckConstraint(
            "time_basis <> 'RELATIVE_DAY' OR "
            "(start_utc IS NULL AND end_utc IS NULL AND local_date IS NULL)",
            name=op.f("ck_bookings_relative_day_no_utc"),
        ),
        sa.CheckConstraint(
            "source_amount_minor IS NULL OR source_amount_minor >= 0",
            name=op.f("ck_bookings_source_amount_non_negative"),
        ),
        sa.CheckConstraint(
            "source_currency IS NULL OR source_currency ~ '^[A-Z]{3}$'",
            name=op.f("ck_bookings_source_currency_upper"),
        ),
        sa.CheckConstraint(
            "converted_trip_minor IS NULL OR converted_trip_minor >= 0",
            name=op.f("ck_bookings_converted_amount_non_negative"),
        ),
        sa.CheckConstraint(
            "trip_currency IS NULL OR trip_currency ~ '^[A-Z]{3}$'",
            name=op.f("ck_bookings_trip_currency_upper"),
        ),
        sa.CheckConstraint(
            "(source_amount_minor IS NULL AND source_currency IS NULL "
            "AND converted_trip_minor IS NULL AND trip_currency IS NULL "
            "AND fx_snapshot_id IS NULL) OR "
            "(source_amount_minor IS NOT NULL AND source_currency IS NOT NULL "
            "AND converted_trip_minor IS NOT NULL AND trip_currency IS NOT NULL "
            "AND fx_snapshot_id IS NOT NULL)",
            name=op.f("ck_bookings_money_fields_consistent"),
        ),
        sa.CheckConstraint(
            "linked_estimate_key IS NULL OR btrim(linked_estimate_key) <> ''",
            name=op.f("ck_bookings_linked_estimate_key_non_blank"),
        ),
        sa.CheckConstraint(
            "(confirmation_ref_redacted IS NULL) = "
            "(confirmation_ref_encrypted_or_redacted IS NULL)",
            name=op.f("ck_bookings_confirmation_ref_pair_consistent"),
        ),
        sa.CheckConstraint(
            "confirmation_ref_encrypted_or_redacted IS NULL OR "
            "confirmation_ref_encrypted_or_redacted LIKE 'enc:v1:%' OR "
            "confirmation_ref_encrypted_or_redacted LIKE 'redacted:%'",
            name=op.f("ck_bookings_confirmation_ref_no_raw"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_bookings_version_positive")),
        sa.ForeignKeyConstraint(
            ["plan_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "trip_plans.id",
                "trip_plans.trip_id",
                "trip_plans.scope_id",
                "trip_plans.owner_account_id",
            ],
            name="fk_bookings_plan_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_bookings_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["fx_snapshot_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "fx_rate_snapshots.id",
                "fx_rate_snapshots.trip_id",
                "fx_rate_snapshots.scope_id",
                "fx_rate_snapshots.owner_account_id",
            ],
            name="fk_bookings_fx_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["place_id", "owner_account_id"],
            ["places.id", "places.owner_account_id"],
            name="fk_bookings_place_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bookings")),
        sa.UniqueConstraint(
            "id",
            "plan_id",
            "trip_id",
            "scope_id",
            "owner_account_id",
            name="uq_bookings_id_plan_trip_owner",
        ),
        sa.UniqueConstraint(
            "id",
            "trip_id",
            "scope_id",
            "owner_account_id",
            name="uq_bookings_id_trip_owner",
        ),
    )
    op.create_index(
        "uq_bookings_active_key",
        "bookings",
        ["plan_id", "booking_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_bookings_plan",
        "bookings",
        ["plan_id", "status"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index("ix_bookings_trip", "bookings", ["trip_id"])
    op.create_index("ix_bookings_owner", "bookings", ["owner_account_id"])

    # 4. Authoritative normalized public.schedule_items.
    op.create_table(
        "schedule_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("item_key", sa.String(length=96), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("leg_key", sa.String(length=64), nullable=True),
        sa.Column("day_trip_key", sa.String(length=64), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column(
            "kind",
            sa.String(length=24),
            server_default=sa.text("'SINGLE_PLACE'"),
            nullable=False,
        ),
        sa.Column(
            "fixity",
            sa.String(length=16),
            server_default=sa.text("'FLEXIBLE'"),
            nullable=False,
        ),
        sa.Column(
            "plan_status",
            sa.String(length=16),
            server_default=sa.text("'SCHEDULED'"),
            nullable=False,
        ),
        sa.Column(
            "execution_status",
            sa.String(length=16),
            server_default=sa.text("'PLANNED'"),
            nullable=False,
        ),
        sa.Column("day_index", sa.SmallInteger(), nullable=True),
        sa.Column("start_minute", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("end_minute", sa.SmallInteger(), server_default=sa.text("60"), nullable=False),
        sa.Column(
            "time_basis",
            sa.String(length=16),
            server_default=sa.text("'RELATIVE_DAY'"),
            nullable=False,
        ),
        sa.Column("start_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("end_utc", sa.DateTime(timezone=True), nullable=True),
        sa.Column("local_date", sa.Date(), nullable=True),
        sa.Column("local_time", sa.Time(), nullable=True),
        sa.Column("iana_timezone", sa.String(length=64), nullable=True),
        sa.Column("offset_seconds", sa.Integer(), nullable=True),
        sa.Column("fold", sa.SmallInteger(), nullable=True),
        sa.Column("ambiguous_policy", sa.String(length=16), nullable=True),
        sa.Column("nonexistent_policy", sa.String(length=16), nullable=True),
        sa.Column("tzdb_version", sa.String(length=32), nullable=True),
        sa.Column("duration_minutes", sa.Integer(), server_default=sa.text("60"), nullable=False),
        sa.Column("booking_id", sa.Uuid(), nullable=True),
        sa.Column("place_id", sa.Uuid(), nullable=True),
        sa.Column("legacy_place_key", sa.String(length=128), nullable=True),
        sa.Column(
            "child_place_ids_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "participants_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[\"owner\"]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "meals_included_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("is_meal", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_must_go", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("indoor_suitable", sa.Boolean(), nullable=True),
        sa.Column(
            "dismissed_warnings_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "segment_transport_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("notes", sa.String(length=2000), server_default=sa.text("''"), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(item_key) <> ''",
            name=op.f("ck_schedule_items_item_key_non_blank"),
        ),
        sa.CheckConstraint(
            "sort_order >= 0",
            name=op.f("ck_schedule_items_sort_order_non_negative"),
        ),
        sa.CheckConstraint(
            "leg_key IS NULL OR btrim(leg_key) <> ''",
            name=op.f("ck_schedule_items_leg_key_non_blank"),
        ),
        sa.CheckConstraint(
            "day_trip_key IS NULL OR btrim(day_trip_key) <> ''",
            name=op.f("ck_schedule_items_day_trip_key_non_blank"),
        ),
        sa.CheckConstraint("btrim(title) <> ''", name=op.f("ck_schedule_items_title_non_blank")),
        sa.CheckConstraint(
            "kind IN ('SINGLE_PLACE', 'FREE_REST', 'COMPOSITE_TOUR')",
            name=op.f("ck_schedule_items_kind_valid"),
        ),
        sa.CheckConstraint(
            "fixity IN ('FLEXIBLE', 'PINNED', 'HARD_BOOKING')",
            name=op.f("ck_schedule_items_fixity_valid"),
        ),
        sa.CheckConstraint(
            "plan_status IN ('SCHEDULED', 'UNSCHEDULED', 'NEEDS_REVIEW')",
            name=op.f("ck_schedule_items_plan_status_valid"),
        ),
        sa.CheckConstraint(
            "execution_status IN ('PLANNED', 'DONE', 'SKIPPED')",
            name=op.f("ck_schedule_items_execution_status_valid"),
        ),
        sa.CheckConstraint(
            "day_index IS NULL OR day_index BETWEEN 1 AND 90",
            name=op.f("ck_schedule_items_day_index_range"),
        ),
        sa.CheckConstraint(
            "start_minute BETWEEN 0 AND 1439",
            name=op.f("ck_schedule_items_start_minute_range"),
        ),
        sa.CheckConstraint(
            "end_minute BETWEEN 0 AND 2880",
            name=op.f("ck_schedule_items_end_minute_range"),
        ),
        sa.CheckConstraint(
            "end_minute >= start_minute",
            name=op.f("ck_schedule_items_minute_order"),
        ),
        sa.CheckConstraint(
            "time_basis IN ('FIXED_INSTANT', 'FIXED_LOCAL', 'RELATIVE_DAY')",
            name=op.f("ck_schedule_items_time_basis_valid"),
        ),
        sa.CheckConstraint(
            "iana_timezone IS NULL OR btrim(iana_timezone) <> ''",
            name=op.f("ck_schedule_items_iana_timezone_non_blank"),
        ),
        sa.CheckConstraint(
            "fold IS NULL OR fold IN (0, 1)",
            name=op.f("ck_schedule_items_fold_valid"),
        ),
        sa.CheckConstraint(
            "ambiguous_policy IS NULL OR ambiguous_policy IN ('REJECT', 'EARLIER', 'LATER')",
            name=op.f("ck_schedule_items_ambiguous_policy_valid"),
        ),
        sa.CheckConstraint(
            "nonexistent_policy IS NULL OR "
            "nonexistent_policy IN ('REJECT', 'NEXT_VALID', 'SHIFT_FORWARD')",
            name=op.f("ck_schedule_items_nonexistent_policy_valid"),
        ),
        sa.CheckConstraint(
            "duration_minutes BETWEEN 1 AND 20160",
            name=op.f("ck_schedule_items_duration_minutes_range"),
        ),
        sa.CheckConstraint(
            "start_utc IS NULL OR end_utc IS NULL OR end_utc >= start_utc",
            name=op.f("ck_schedule_items_end_after_start"),
        ),
        sa.CheckConstraint(
            "time_basis <> 'RELATIVE_DAY' OR "
            "(start_utc IS NULL AND end_utc IS NULL AND local_date IS NULL)",
            name=op.f("ck_schedule_items_relative_day_no_utc"),
        ),
        sa.CheckConstraint(
            "legacy_place_key IS NULL OR btrim(legacy_place_key) <> ''",
            name=op.f("ck_schedule_items_legacy_place_key_non_blank"),
        ),
        sa.CheckConstraint(
            "place_id IS NULL OR legacy_place_key IS NULL",
            name=op.f("ck_schedule_items_place_ref_exclusive"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_schedule_items_version_positive")),
        sa.ForeignKeyConstraint(
            ["plan_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "trip_plans.id",
                "trip_plans.trip_id",
                "trip_plans.scope_id",
                "trip_plans.owner_account_id",
            ],
            name="fk_schedule_items_plan_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_schedule_items_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["booking_id", "plan_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "bookings.id",
                "bookings.plan_id",
                "bookings.trip_id",
                "bookings.scope_id",
                "bookings.owner_account_id",
            ],
            name="fk_schedule_items_booking_plan_owner",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["place_id", "owner_account_id"],
            ["places.id", "places.owner_account_id"],
            name="fk_schedule_items_place_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_schedule_items")),
    )
    op.create_index(
        "uq_schedule_items_active_key",
        "schedule_items",
        ["plan_id", "item_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_schedule_items_plan_day",
        "schedule_items",
        ["plan_id", "day_index"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index("ix_schedule_items_trip", "schedule_items", ["trip_id"])
    op.create_index("ix_schedule_items_owner", "schedule_items", ["owner_account_id"])

    # 5. Normalized public.trip_lodgings.
    op.create_table(
        "trip_lodgings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("leg_key", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("address", sa.String(length=400), server_default=sa.text("''"), nullable=False),
        sa.Column("latitude", sa.Double(), nullable=True),
        sa.Column("longitude", sa.Double(), nullable=True),
        sa.Column("check_in_local_date", sa.Date(), nullable=False),
        sa.Column("check_in_local_time", sa.Time(), nullable=True),
        sa.Column("check_out_local_date", sa.Date(), nullable=False),
        sa.Column("check_out_local_time", sa.Time(), nullable=True),
        sa.Column("iana_timezone", sa.String(length=64), nullable=False),
        sa.Column("occupants", sa.SmallInteger(), server_default=sa.text("1"), nullable=False),
        sa.Column("estimated_minor", sa.BigInteger(), nullable=True),
        sa.Column("booking_id", sa.Uuid(), nullable=True),
        sa.Column("notes", sa.String(length=2000), server_default=sa.text("''"), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(leg_key) <> ''",
            name=op.f("ck_trip_lodgings_leg_key_non_blank"),
        ),
        sa.CheckConstraint("btrim(name) <> ''", name=op.f("ck_trip_lodgings_name_non_blank")),
        sa.CheckConstraint(
            "latitude IS NULL OR (latitude >= -90.0 AND latitude <= 90.0)",
            name=op.f("ck_trip_lodgings_latitude_wgs84"),
        ),
        sa.CheckConstraint(
            "longitude IS NULL OR (longitude >= -180.0 AND longitude <= 180.0)",
            name=op.f("ck_trip_lodgings_longitude_wgs84"),
        ),
        sa.CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL)",
            name=op.f("ck_trip_lodgings_lat_lon_pair_consistent"),
        ),
        sa.CheckConstraint(
            "check_out_local_date >= check_in_local_date",
            name=op.f("ck_trip_lodgings_check_out_after_check_in"),
        ),
        sa.CheckConstraint(
            "btrim(iana_timezone) <> ''",
            name=op.f("ck_trip_lodgings_iana_timezone_non_blank"),
        ),
        sa.CheckConstraint(
            "occupants BETWEEN 1 AND 20", name=op.f("ck_trip_lodgings_occupants_range")
        ),
        sa.CheckConstraint(
            "estimated_minor IS NULL OR estimated_minor >= 0",
            name=op.f("ck_trip_lodgings_estimated_non_negative"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_trip_lodgings_version_positive")),
        sa.ForeignKeyConstraint(
            ["plan_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "trip_plans.id",
                "trip_plans.trip_id",
                "trip_plans.scope_id",
                "trip_plans.owner_account_id",
            ],
            name="fk_trip_lodgings_plan_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_trip_lodgings_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["booking_id", "plan_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "bookings.id",
                "bookings.plan_id",
                "bookings.trip_id",
                "bookings.scope_id",
                "bookings.owner_account_id",
            ],
            name="fk_trip_lodgings_booking_plan_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trip_lodgings")),
    )
    op.create_index(
        "ix_trip_lodgings_plan",
        "trip_lodgings",
        ["plan_id", "leg_key"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index("ix_trip_lodgings_trip", "trip_lodgings", ["trip_id"])
    op.create_index("ix_trip_lodgings_owner", "trip_lodgings", ["owner_account_id"])

    # 6. Normalized public.checklist_items (decoupled from TripPlan structural locks).
    op.create_table(
        "checklist_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'NOT_STARTED'"),
            nullable=False,
        ),
        sa.Column(
            "phase",
            sa.String(length=32),
            server_default=sa.text("'PRE_TRIP'"),
            nullable=False,
        ),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("notes", sa.String(length=2000), server_default=sa.text("''"), nullable=False),
        sa.Column("linked_place_id", sa.Uuid(), nullable=True),
        sa.Column("linked_booking_id", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(title) <> ''", name=op.f("ck_checklist_items_title_non_blank")),
        sa.CheckConstraint(
            "status IN ('NOT_STARTED', 'IN_PROGRESS', 'DONE', 'SKIPPED')",
            name=op.f("ck_checklist_items_status_valid"),
        ),
        sa.CheckConstraint(
            "phase IN ('PRE_TRIP', 'PACKING', 'DOCUMENTS', 'BOOKING', 'ON_TRIP', 'OTHER')",
            name=op.f("ck_checklist_items_phase_valid"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_checklist_items_version_positive")),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_checklist_items_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["linked_place_id", "owner_account_id"],
            ["places.id", "places.owner_account_id"],
            name="fk_checklist_items_place_owner",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["linked_booking_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "bookings.id",
                "bookings.trip_id",
                "bookings.scope_id",
                "bookings.owner_account_id",
            ],
            name="fk_checklist_items_booking_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_checklist_items")),
    )
    op.create_index(
        "ix_checklist_items_trip",
        "checklist_items",
        ["trip_id"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index("ix_checklist_items_owner", "checklist_items", ["owner_account_id"])

    # 7. Normalized public.budget_booking_commitments (CurrentForecast replacement, AC-07.7).
    op.create_table(
        "budget_booking_commitments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("budget_state_id", sa.Uuid(), nullable=False),
        sa.Column("booking_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("scope_id", sa.String(length=96), nullable=False),
        sa.Column("owner_account_id", sa.Uuid(), nullable=False),
        sa.Column("booking_key", sa.String(length=96), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'CONFIRMED'"),
            nullable=False,
        ),
        sa.Column("source_amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("source_currency", sa.CHAR(length=3), nullable=False),
        sa.Column("converted_trip_minor", sa.BigInteger(), nullable=False),
        sa.Column("trip_currency", sa.CHAR(length=3), nullable=False),
        sa.Column(
            "currency_registry_version",
            sa.String(length=32),
            server_default=sa.text("'iso4217-subset/v1'"),
            nullable=False,
        ),
        sa.Column("fx_snapshot_id", sa.Uuid(), nullable=False),
        sa.Column("linked_estimate_key", sa.String(length=64), nullable=True),
        sa.Column("leg_key", sa.String(length=64), nullable=True),
        sa.Column("country_code", sa.CHAR(length=2), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(booking_key) <> ''",
            name=op.f("ck_budget_booking_commitments_booking_key_non_blank"),
        ),
        sa.CheckConstraint(
            "status IN ('CONFIRMED', 'CANCELLED')",
            name=op.f("ck_budget_booking_commitments_status_valid"),
        ),
        sa.CheckConstraint(
            "source_amount_minor >= 0",
            name=op.f("ck_budget_booking_commitments_source_amount_non_negative"),
        ),
        sa.CheckConstraint(
            "source_currency ~ '^[A-Z]{3}$'",
            name=op.f("ck_budget_booking_commitments_source_currency_upper"),
        ),
        sa.CheckConstraint(
            "converted_trip_minor >= 0",
            name=op.f("ck_budget_booking_commitments_converted_amount_non_negative"),
        ),
        sa.CheckConstraint(
            "trip_currency ~ '^[A-Z]{3}$'",
            name=op.f("ck_budget_booking_commitments_trip_currency_upper"),
        ),
        sa.CheckConstraint(
            "linked_estimate_key IS NULL OR btrim(linked_estimate_key) <> ''",
            name=op.f("ck_budget_booking_commitments_linked_estimate_key_non_blank"),
        ),
        sa.CheckConstraint(
            "leg_key IS NULL OR btrim(leg_key) <> ''",
            name=op.f("ck_budget_booking_commitments_leg_key_non_blank"),
        ),
        sa.CheckConstraint(
            "country_code IS NULL OR country_code ~ '^[A-Z]{2}$'",
            name=op.f("ck_budget_booking_commitments_country_code_upper"),
        ),
        sa.ForeignKeyConstraint(
            ["budget_state_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "trip_budget_states.id",
                "trip_budget_states.trip_id",
                "trip_budget_states.scope_id",
                "trip_budget_states.owner_account_id",
            ],
            name="fk_budget_booking_commitments_budget_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["booking_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "bookings.id",
                "bookings.trip_id",
                "bookings.scope_id",
                "bookings.owner_account_id",
            ],
            name="fk_budget_booking_commitments_booking_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["fx_snapshot_id", "trip_id", "scope_id", "owner_account_id"],
            [
                "fx_rate_snapshots.id",
                "fx_rate_snapshots.trip_id",
                "fx_rate_snapshots.scope_id",
                "fx_rate_snapshots.owner_account_id",
            ],
            name="fk_budget_booking_commitments_fx_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "scope_id", "owner_account_id"],
            ["trips.id", "trips.scope_id", "trips.owner_account_id"],
            name="fk_budget_booking_commitments_trip_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_budget_booking_commitments")),
    )
    op.create_index(
        "uq_budget_booking_commitments_active_booking",
        "budget_booking_commitments",
        ["budget_state_id", "booking_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_budget_booking_commitments_budget",
        "budget_booking_commitments",
        ["budget_state_id"],
    )
    op.create_index(
        "ix_budget_booking_commitments_trip",
        "budget_booking_commitments",
        ["trip_id"],
    )

    # 8. Expand public.sync_changes entity_type allowlist for Sync v3.
    op.drop_constraint(op.f("ck_sync_changes_entity_type"), "sync_changes", type_="check")
    op.create_check_constraint(
        op.f("ck_sync_changes_entity_type"),
        "sync_changes",
        "entity_type IN ('trip', 'candidate_route', 'trip_plan', "
        "'trip_budget', 'place', 'wishlist_item', "
        "'booking', 'schedule_item', 'trip_lodging', 'checklist_item')",
    )

    # 9. REVOKE PUBLIC, ENABLE RLS, least-privilege tp_app (no DELETE), zero tp_worker grants.
    rls_blocks: list[str] = []
    worker_revokes: list[str] = []
    for tbl in _NEW_TRIP_SCOPED_TABLES:
        op.execute(sa.text(f"REVOKE ALL ON TABLE public.{tbl} FROM PUBLIC;"))
        op.execute(sa.text(f"ALTER TABLE public.{tbl} ENABLE ROW LEVEL SECURITY;"))
        pred = _rls_predicate(tbl)
        rls_blocks.append(
            f"        REVOKE ALL ON TABLE public.{tbl} FROM tp_app;\n"
            f"        GRANT SELECT, INSERT, UPDATE ON TABLE public.{tbl} TO tp_app;\n"
            f"        CREATE POLICY {tbl}_owner_select ON public.{tbl}\n"
            f"            FOR SELECT TO tp_app USING ({pred});\n"
            f"        CREATE POLICY {tbl}_owner_insert ON public.{tbl}\n"
            f"            FOR INSERT TO tp_app WITH CHECK ({pred});\n"
            f"        CREATE POLICY {tbl}_owner_update ON public.{tbl}\n"
            f"            FOR UPDATE TO tp_app USING ({pred}) WITH CHECK ({pred});"
        )
        worker_revokes.append(f"        REVOKE ALL ON TABLE public.{tbl} FROM tp_worker;")

    rls_ddl = (
        "DO $$\n"  # noqa: S608
        "BEGIN\n"
        "    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tp_app') THEN\n"
        + "\n".join(rls_blocks)
        + "\n    END IF;\n"
        "    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tp_worker') THEN\n"
        + "\n".join(worker_revokes)
        + "\n    END IF;\n"
        "END\n"
        "$$;"
    )
    op.execute(sa.text(rls_ddl))

    # 10. Deterministic fail-closed backfill + canonical projection parity check (online mode only).
    if not context.is_offline_mode():
        _backfill_normalized_execution_rows(op.get_bind())


def downgrade() -> None:
    # 1. Re-project current normalized rows back into trip_plans legacy JSON before table drops.
    if not context.is_offline_mode():
        _reproject_normalized_to_legacy_json(op.get_bind())

    # 2. Clean up v3-only sync/idempotency metadata.
    op.execute(
        sa.text(
            "DELETE FROM public.sync_changes "
            "WHERE entity_type IN ('booking', 'schedule_item', 'trip_lodging', 'checklist_item');"
        )
    )
    op.execute(
        sa.text(
            """
            DELETE FROM public.idempotency_records
            WHERE command_type LIKE 'schedule.%'
               OR command_type LIKE 'booking.%'
               OR command_type = 'needs_review.resolve'
               OR command_type LIKE 'lodging.%'
               OR command_type LIKE 'checklist.%';
            """
        )
    )

    # 3. Restore R1.1 sync_changes entity_type allowlist.
    op.drop_constraint(op.f("ck_sync_changes_entity_type"), "sync_changes", type_="check")
    op.create_check_constraint(
        op.f("ck_sync_changes_entity_type"),
        "sync_changes",
        "entity_type IN ('trip', 'candidate_route', 'trip_plan', "
        "'trip_budget', 'place', 'wishlist_item')",
    )

    # 4. Drop RLS policies before dropping tables.
    for tbl in reversed(_NEW_TRIP_SCOPED_TABLES):
        for suffix in ("owner_update", "owner_insert", "owner_select"):
            op.execute(sa.text(f"DROP POLICY IF EXISTS {tbl}_{suffix} ON public.{tbl};"))

    # 5. Drop new tables and indexes in reverse FK dependency order.
    op.drop_index("ix_budget_booking_commitments_trip", table_name="budget_booking_commitments")
    op.drop_index("ix_budget_booking_commitments_budget", table_name="budget_booking_commitments")
    op.drop_index(
        "uq_budget_booking_commitments_active_booking",
        table_name="budget_booking_commitments",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_table("budget_booking_commitments")

    op.drop_index("ix_checklist_items_owner", table_name="checklist_items")
    op.drop_index(
        "ix_checklist_items_trip",
        table_name="checklist_items",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_table("checklist_items")

    op.drop_index("ix_trip_lodgings_owner", table_name="trip_lodgings")
    op.drop_index("ix_trip_lodgings_trip", table_name="trip_lodgings")
    op.drop_index(
        "ix_trip_lodgings_plan",
        table_name="trip_lodgings",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_table("trip_lodgings")

    op.drop_index("ix_schedule_items_owner", table_name="schedule_items")
    op.drop_index("ix_schedule_items_trip", table_name="schedule_items")
    op.drop_index(
        "ix_schedule_items_plan_day",
        table_name="schedule_items",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index(
        "uq_schedule_items_active_key",
        table_name="schedule_items",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_table("schedule_items")

    op.drop_index("ix_bookings_owner", table_name="bookings")
    op.drop_index("ix_bookings_trip", table_name="bookings")
    op.drop_index(
        "ix_bookings_plan",
        table_name="bookings",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_index(
        "uq_bookings_active_key",
        table_name="bookings",
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_table("bookings")

    # 6. Drop additive CHECK constraints and columns on places & trip_legs.
    op.drop_constraint(op.f("ck_places_suggested_duration_range"), "places", type_="check")
    op.drop_constraint(op.f("ck_places_advance_booking_lead_days_range"), "places", type_="check")
    op.drop_column("places", "peak_hours_json")
    op.drop_column("places", "suggested_duration_minutes")
    op.drop_column("places", "advance_booking_lead_days")
    op.drop_column("places", "requires_advance_booking")
    op.drop_column("trip_legs", "transport_settings_json")

    # 7. Drop parent composite unique constraints added for B2 composite FKs.
    op.drop_constraint("uq_places_id_owner", "places", type_="unique")
    op.drop_constraint("uq_fx_rate_snapshots_id_trip_owner", "fx_rate_snapshots", type_="unique")
    op.drop_constraint("uq_trip_budget_states_id_trip_owner", "trip_budget_states", type_="unique")
    op.drop_constraint("uq_trip_plans_id_trip_owner", "trip_plans", type_="unique")
