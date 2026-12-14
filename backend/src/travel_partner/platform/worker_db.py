from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

WORKER_DB_FUNCTIONS: tuple[str, ...] = (
    "worker_discover_due_trip_transitions(timestamptz, integer)",
    "worker_apply_trip_lifecycle_transition(uuid, integer, text, text, timestamptz, text)",
    "worker_compact_sync_changes(timestamptz)",
    "worker_list_plans_for_tzdb_audit(text, integer)",
    "worker_purge_expired_operational_records(timestamptz, integer, integer)",
)
_FORBIDDEN_WORKER_ROLES: frozenset[str] = frozenset({"tp_app", "tp_migrator", "postgres"})

_ROLE_IDENTITY_SQL = text(
    "SELECT current_user::text, session_user::text, "
    "       r.rolsuper, r.rolbypassrls, r.rolcreaterole, r.rolcreatedb "
    "FROM pg_catalog.pg_roles r "
    "WHERE r.rolname = current_user"
)


async def validate_worker_database_role(
    engine: AsyncEngine,
    *,
    expected_role: str = "tp_worker",
) -> str:
    """Verify the connected PostgreSQL worker role is dedicated and least-privilege.

    Fails closed if the connection runs as tp_app, tp_migrator, postgres, any role other than
    `expected_role`, or any role possessing SUPERUSER, BYPASSRLS, CREATEROLE, or CREATEDB.
    """
    if not expected_role or expected_role in _FORBIDDEN_WORKER_ROLES:
        raise RuntimeError(
            "Worker expected database role must be a dedicated non-app, non-migrator role."
        )

    async with engine.connect() as conn:
        row = (await conn.execute(_ROLE_IDENTITY_SQL)).one_or_none()
    if row is None:
        raise RuntimeError("Unable to verify connected PostgreSQL worker role identity.")

    current_role, session_role, is_super, is_bypassrls, is_createrole, is_createdb = cast(
        tuple[str, str, bool, bool, bool, bool],
        tuple(row),
    )
    if (
        current_role != session_role
        or current_role != expected_role
        or current_role in _FORBIDDEN_WORKER_ROLES
    ):
        raise RuntimeError(
            f"Worker connected as unauthorized PostgreSQL role {current_role!r}; "
            f"expected dedicated role {expected_role!r}."
        )
    if is_super or is_bypassrls or is_createrole or is_createdb:
        raise RuntimeError(
            f"Worker PostgreSQL role {current_role!r} violates least-privilege attributes "
            "(NOSUPERUSER, NOBYPASSRLS, NOCREATEROLE, NOCREATEDB required)."
        )
    return current_role


@dataclass(frozen=True, slots=True)
class DueTripTransitionItem:
    """Non-PII lifecycle discovery item returned by worker_discover_due_trip_transitions."""

    trip_id: UUID
    owner_account_id: UUID
    scope_id: str
    status: str
    start_at_utc: datetime | None
    end_at_utc: datetime | None
    version: int


@dataclass(frozen=True, slots=True)
class DueTripTransitionDiscovery:
    """Bounded work items paired with exact full-set overdue count and oldest-due lag."""

    items: tuple[DueTripTransitionItem, ...]
    total_overdue_count: int
    oldest_due_lag_seconds: float


@dataclass(frozen=True, slots=True)
class TripLifecycleTransitionResult:
    """Result of atomic worker_apply_trip_lifecycle_transition execution."""

    applied: bool
    previous_status: str | None
    new_status: str | None
    new_version: int | None
    change_seq: int | None
    next_end_at_utc: datetime | None = None


@dataclass(frozen=True, slots=True)
class SyncCompactionResult:
    """Result of xid8-safe sync_changes compaction."""

    compacted_rows: int
    new_min_xid: str
    new_min_seq: int


@dataclass(frozen=True, slots=True)
class TzdbAuditPlanCandidate:
    """Read-only non-PII plan projection returned by worker_list_plans_for_tzdb_audit."""

    plan_id: UUID
    trip_id: UUID
    scope_id: str
    plan_revision: int
    materialized_events_json: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class OperationalPurgeResult:
    """Bounded operational retention purge counts."""

    purged_idempotency: int
    purged_outbox: int
    purged_jobs: int


async def discover_due_trip_transitions(
    session: AsyncSession,
    *,
    now: datetime,
    limit: int = 200,
) -> DueTripTransitionDiscovery:
    """Invoke worker_discover_due_trip_transitions inside an active system-context transaction."""
    if limit < 0 or limit > 500:
        raise ValueError("limit must be between 0 and 500.")
    rows = (
        await session.execute(
            text("SELECT * FROM public.worker_discover_due_trip_transitions(:now, :lim)"),
            {"now": now, "lim": limit},
        )
    ).all()
    if not rows:
        return DueTripTransitionDiscovery(
            items=(),
            total_overdue_count=0,
            oldest_due_lag_seconds=0.0,
        )

    first = cast(tuple[Any, ...], rows[0])
    total_overdue = int(first[7])
    oldest_lag = max(0.0, float(first[8]))
    items: list[DueTripTransitionItem] = []
    for raw in rows:
        trip_id, owner_id, scope_id, status, start_at, end_at, version = raw[:7]
        if trip_id is None:
            continue
        items.append(
            DueTripTransitionItem(
                trip_id=trip_id,
                owner_account_id=owner_id,
                scope_id=str(scope_id),
                status=str(status),
                start_at_utc=start_at,
                end_at_utc=end_at,
                version=int(version),
            )
        )
    return DueTripTransitionDiscovery(
        items=tuple(items),
        total_overdue_count=total_overdue,
        oldest_due_lag_seconds=oldest_lag,
    )


async def apply_trip_lifecycle_transition(
    session: AsyncSession,
    *,
    trip_id: UUID,
    expected_version: int,
    new_status: Literal["ACTIVE", "COMPLETED"],
    origin_operation_id: str,
    now: datetime,
    actor_id: str,
) -> TripLifecycleTransitionResult:
    """Invoke worker_apply_trip_lifecycle_transition inside a system-context transaction."""
    if expected_version < 1:
        raise ValueError("expected_version must be >= 1.")
    if new_status not in ("ACTIVE", "COMPLETED"):
        raise ValueError("new_status must be 'ACTIVE' or 'COMPLETED'.")
    if not origin_operation_id or not origin_operation_id.startswith("sys:"):
        raise ValueError("origin_operation_id must be a non-empty 'sys:' identifier.")
    if not actor_id or not actor_id.startswith("sys:"):
        raise ValueError("actor_id must be a non-empty 'sys:' identifier.")

    row = cast(
        tuple[Any, ...],
        (
            await session.execute(
                text(
                    "SELECT * FROM public.worker_apply_trip_lifecycle_transition("
                    "  :trip_id, :expected_version, :new_status, :origin_op_id, :now, :actor_id"
                    ")"
                ),
                {
                    "trip_id": trip_id,
                    "expected_version": expected_version,
                    "new_status": new_status,
                    "origin_op_id": origin_operation_id,
                    "now": now,
                    "actor_id": actor_id,
                },
            )
        ).one(),
    )
    return TripLifecycleTransitionResult(
        applied=bool(row[0]),
        previous_status=str(row[1]) if row[1] is not None else None,
        new_status=str(row[2]) if row[2] is not None else None,
        new_version=int(row[3]) if row[3] is not None else None,
        change_seq=int(row[4]) if row[4] is not None else None,
        next_end_at_utc=row[5] if len(row) > 5 and isinstance(row[5], datetime) else None,
    )


async def compact_sync_changes(
    session: AsyncSession,
    *,
    retention_cutoff: datetime,
) -> SyncCompactionResult:
    """Invoke worker_compact_sync_changes inside an active system-context transaction."""
    row = cast(
        tuple[Any, ...],
        (
            await session.execute(
                text("SELECT * FROM public.worker_compact_sync_changes(:cutoff)"),
                {"cutoff": retention_cutoff},
            )
        ).one(),
    )
    return SyncCompactionResult(
        compacted_rows=int(row[0]),
        new_min_xid=str(row[1]),
        new_min_seq=int(row[2]),
    )


async def list_plans_for_tzdb_audit(
    session: AsyncSession,
    *,
    current_tzdb_version: str,
    limit: int = 200,
) -> tuple[TzdbAuditPlanCandidate, ...]:
    """Invoke worker_list_plans_for_tzdb_audit inside an active system-context transaction."""
    clean_version = current_tzdb_version.strip()
    if not clean_version or len(clean_version) > 64:
        raise ValueError("current_tzdb_version must be a non-empty string (<= 64 chars).")
    if limit < 1 or limit > 200:
        raise ValueError("limit must be between 1 and 200.")

    rows = (
        await session.execute(
            text("SELECT * FROM public.worker_list_plans_for_tzdb_audit(:tzver, :lim)"),
            {"tzver": clean_version, "lim": limit},
        )
    ).all()
    results: list[TzdbAuditPlanCandidate] = []
    for raw in rows:
        plan_id, trip_id, scope_id, plan_revision, raw_events = cast(tuple[Any, ...], raw)
        events = (
            tuple(dict(item) for item in raw_events if isinstance(item, dict))
            if isinstance(raw_events, list)
            else ()
        )
        results.append(
            TzdbAuditPlanCandidate(
                plan_id=plan_id,
                trip_id=trip_id,
                scope_id=str(scope_id),
                plan_revision=int(plan_revision),
                materialized_events_json=events,
            )
        )
    return tuple(results)


async def purge_expired_operational_records(
    session: AsyncSession,
    *,
    now: datetime,
    queue_retention_days: int = 30,
    batch_limit: int = 500,
) -> OperationalPurgeResult:
    """Invoke worker_purge_expired_operational_records inside a system-context transaction."""
    if queue_retention_days < 1 or queue_retention_days > 3650:
        raise ValueError("queue_retention_days must be between 1 and 3650.")
    if batch_limit < 1 or batch_limit > 1000:
        raise ValueError("batch_limit must be between 1 and 1000.")

    row = cast(
        tuple[Any, ...],
        (
            await session.execute(
                text(
                    "SELECT * FROM public.worker_purge_expired_operational_records("
                    "  :now, :retention_days, :batch_limit"
                    ")"
                ),
                {
                    "now": now,
                    "retention_days": queue_retention_days,
                    "batch_limit": batch_limit,
                },
            )
        ).one(),
    )
    return OperationalPurgeResult(
        purged_idempotency=int(row[0]),
        purged_outbox=int(row[1]),
        purged_jobs=int(row[2]),
    )
