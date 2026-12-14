"""Reproducible test-only fixture helper for R1.1-B7-B physical Android verification.

Strictly lives under `backend/scripts/` (outside `backend/src/` and excluded from production
Docker builds) and fails closed unless targeting isolated local PostgreSQL `travel_partner_test`
at Alembic revision `20261209_0007` plus loopback API/Auth URLs.

Subcommands:
  - `seed`: bootstrap disposable synthetic account via local GoTrue stub, replace any prior
    `[B7-FIX-*]` fixture trips cleanly via supported `trip.delete`, construct all 5 B7-B
    fixtures (preferring supported sync commands; narrowly patching `trip_plans.bookings_json`
    and `trip_plans.schedule_items_json` via `tp_migrator` only where R1.1 has no creation
    command, then materializing through supported `plan.dates.materialize` so canonical
    `sync_changes` and `/api/v1/sync/snapshot?protocol_version=2` carry every seeded record),
    and verify authenticated sync/snapshot visibility + RFC 8785 JCS checksum.
  - `inspect`: display current `[B7-FIX-*]` fixture IDs, revisions, bookings, schedule items,
    Needs Review entries, materialized events, and verified v2 snapshot status (zero secrets).
  - `compete`: authenticate as a separate host device (`host-second-device`) and commit
    competing structural edits on `[B7-FIX-CAT4A]` and `[B7-FIX-CAT4B]` so both Category 4
    `409 REPREVIEW_REQUIRED` paths are genuinely exercised.
  - `cleanup`: soft-delete strictly `[B7-FIX-*]` fixture trips owned by the fixture account
    via supported `trip.delete` (optionally `--hard-delete` strictly those fixture trip rows
    via `tp_migrator`, never truncating tables or touching unrelated trips/accounts).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse
from uuid import UUID, uuid4

import httpx
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from travel_partner.core.auth import (
    derive_external_identity_hash,
    derive_external_session_hash,
)
from travel_partner.modules.sync.domain.entities import compute_snapshot_checksum_v2
from travel_partner.platform.database import create_async_db_engine
from travel_partner.platform.schema_manifest import load_schema_manifest

LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
ALLOWED_DB_DRIVERS: frozenset[str] = frozenset({"postgresql+psycopg", "postgresql"})
EXPECTED_DB_NAME = "travel_partner_test"
EXPECTED_ALEMBIC_REVISION: str = load_schema_manifest().minimum_revision
FIXTURE_TITLE_PREFIX = "[B7-FIX-"

DEFAULT_API_URL = "http://127.0.0.1:8000"
DEFAULT_AUTH_URL = "http://127.0.0.1:8001"
DEFAULT_MIGRATOR_DB_URL = (
    "postgresql+psycopg://tp_migrator:tp_migrator_local_dev@127.0.0.1:5432/travel_partner_test"
)
DEFAULT_EMAIL = "b7-alpha@example.com"
# Synthetic local-only GoTrue stub credential (never used for cloud/staging/prod).
DEFAULT_SYNTHETIC_PASS = "B7-Synthetic-Pass-2026!"  # noqa: S105
DEFAULT_PUBLISHABLE_KEY = "local-dev-publishable-key"

SEEDER_DEVICE_ID = "host-b7-fixture-seeder"
SEEDER_DEVICE_LABEL = "Host B7 Fixture Seeder"
COMPETE_DEVICE_ID = "host-second-device"
COMPETE_DEVICE_LABEL = "Host B7 Competing Device"

FIXTURE_TITLES: dict[str, str] = {
    "cat3_refinalize": "[B7-FIX-CAT3-REFIN] Tokyo -> Osaka HardBooking Plan",
    "cat3_structural": "[B7-FIX-CAT3-STRUCT] Tokyo -> Kyoto -> Osaka HardItem Plan",
    "cat4_structural": "[B7-FIX-CAT4A] Structural Conflict Trip",
    "cat4_materialization": "[B7-FIX-CAT4B] DST Materialization Conflict Trip",
    "dst_reference": "[B7-FIX-DST-REF] Materialized DST Reference Trip",
}

# Query parameters that could redirect SQLAlchemy/libpq away from the validated host/database.
FORBIDDEN_TARGET_QUERY_PARAMS: frozenset[str] = frozenset(
    {
        "conninfo",
        "database",
        "dbname",
        "dsn",
        "host",
        "hostaddr",
        "options",
        "passfile",
        "pgservice",
        "port",
        "service",
        "servicefile",
        "target_session_attrs",
    }
)
# Ambient libpq environment variables that can silently override URL targets.
FORBIDDEN_PG_ENV_OVERRIDES: tuple[str, ...] = (
    "PGDATABASE",
    "PGHOST",
    "PGHOSTADDR",
    "PGOPTIONS",
    "PGPASSFILE",
    "PGPORT",
    "PGSERVICE",
    "PGSERVICEFILE",
)

# Child tables linked to public.trips by trip_id in strict FK-safe deletion order.
_TRIP_SCOPED_CHILD_TABLES: tuple[str, ...] = (
    "budget_booking_commitments",
    "checklist_items",
    "trip_lodgings",
    "schedule_items",
    "bookings",
    "trip_wishlist_items",
    "budget_estimate_items",
    "forecast_revision_snapshots",
    "trip_budget_states",
    "needs_review_entries",
    "day_trip_destinations",
    "trip_boundary_transits",
    "inter_leg_transits",
    "trip_legs",
    "trip_plans",
    "route_cost_lines",
    "candidate_day_trips",
    "candidate_transits",
    "candidate_main_stops",
    "candidate_routes",
    "fx_rate_snapshots",
)


@dataclass(frozen=True, slots=True)
class FixtureConfig:
    """Validated loopback-only configuration for fixture operations."""

    api_url: str
    auth_url: str
    migrator_db_url: str
    email: str
    password: str
    publishable_key: str = DEFAULT_PUBLISHABLE_KEY
    manifest_path: Path | None = None


@dataclass(frozen=True, slots=True)
class AuthSession:
    """Authenticated disposable test account session (access_token never serialized)."""

    account_id: str
    auth_subject: str
    session_id: str
    email: str
    access_token: str


def assert_no_unsafe_pg_env_overrides(env: Mapping[str, str] | None = None) -> None:
    """Refuse ambient libpq override variables that can bypass URL host/database validation."""
    source = os.environ if env is None else env
    for key in FORBIDDEN_PG_ENV_OVERRIDES:
        if source.get(key, "").strip():
            raise ValueError(
                f"Refusing to run b7_fixtures.py while libpq override variable {key!r} is set."
            )


def validate_loopback_http_url(raw_url: str, *, label: str) -> str:
    """Enforce strictly loopback HTTP(S) URLs with no embedded credentials."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValueError(f"Refusing empty {label} URL.")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"Invalid {label} URL {raw_url!r}; expected loopback http(s):// URL.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"Refusing {label} URL containing embedded credentials.")
    normalized_host = parsed.hostname.strip().strip("[]").lower()
    if normalized_host not in LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing non-loopback {label} host {parsed.hostname!r}; "
            "b7_fixtures.py targets loopback hosts only."
        )
    return cleaned.rstrip("/")


def validate_migrator_database_url(
    raw_url: str,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Fail closed for non-test, remote, development, production, or redirected DB URLs."""
    assert_no_unsafe_pg_env_overrides(env)
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValueError("Refusing empty migrator database URL.")

    try:
        parsed = make_url(cleaned)
    except Exception:
        raise ValueError("Refusing invalid PostgreSQL database URL.") from None

    if parsed.drivername not in ALLOWED_DB_DRIVERS:
        raise ValueError(
            f"Refusing unsupported database driver {parsed.drivername!r}; "
            "expected postgresql or postgresql+psycopg."
        )

    for raw_key in parsed.query:
        if raw_key.lower() in FORBIDDEN_TARGET_QUERY_PARAMS:
            raise ValueError(
                f"Refusing database URL with target-redirect query parameter {raw_key!r}."
            )

    host = (parsed.host or "").strip().strip("[]").lower()
    if not host or "," in host or host not in LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing non-loopback or multi-host database target {parsed.host!r}; "
            "b7_fixtures.py strictly requires a loopback host."
        )

    if parsed.database != EXPECTED_DB_NAME:
        raise ValueError(
            f"Refusing database {parsed.database!r}; b7_fixtures.py strictly targets "
            f"isolated {EXPECTED_DB_NAME!r} only (never development or production databases)."
        )

    dialect = parsed.get_dialect()()
    _, connect_kwargs = dialect.create_connect_args(parsed)
    for key in connect_kwargs:
        key_lower = str(key).lower()
        if key_lower in FORBIDDEN_TARGET_QUERY_PARAMS and key_lower not in {
            "dbname",
            "host",
            "port",
        }:
            raise ValueError(
                f"Refusing database URL with effective target override argument {key!r}."
            )

    effective_host = str(connect_kwargs.get("host", "")).strip().strip("[]").lower()
    effective_db = connect_kwargs.get("dbname")
    if effective_host not in LOOPBACK_HOSTS:
        raise ValueError(f"Refusing effective non-loopback database host {effective_host!r}.")
    if effective_db != EXPECTED_DB_NAME:
        raise ValueError(
            f"Refusing effective database {effective_db!r}; expected {EXPECTED_DB_NAME!r}."
        )
    return cleaned


async def verify_live_database_target(engine: AsyncEngine) -> dict[str, str]:
    """Confirm the live PostgreSQL connection is `travel_partner_test` at manifest revision."""
    async with engine.connect() as conn:
        ident = (await conn.execute(text("SELECT current_database(), current_user"))).one()
        current_db = str(ident[0])
        current_user = str(ident[1])
        if current_db != EXPECTED_DB_NAME:
            raise RuntimeError(
                f"Live database target mismatch: connected to {current_db!r}, "
                f"expected isolated {EXPECTED_DB_NAME!r}."
            )
        versions = [
            str(row[0])
            for row in (
                await conn.execute(text("SELECT version_num FROM public.alembic_version"))
            ).all()
        ]
        if versions != [EXPECTED_ALEMBIC_REVISION]:
            raise RuntimeError(
                f"Live Alembic schema revision mismatch on {current_db!r}: found {versions!r}, "
                f"expected [{EXPECTED_ALEMBIC_REVISION!r}]."
            )
        return {
            "database": current_db,
            "user": current_user,
            "alembic_version": versions[0],
        }


def _decode_jwt_payload_unverified(token: str) -> dict[str, Any]:
    """Decode compact JWS payload claims locally for read-only DB-binding verification."""
    parts = token.split(".")
    if len(parts) != 3:
        raise RuntimeError("Auth stub probe access_token is not a valid 3-segment JWT.")
    padded = parts[1] + ("=" * ((4 - (len(parts[1]) % 4)) % 4))
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        claims = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"Failed to decode probe JWT payload: {exc}") from None
    if not isinstance(claims, dict):
        raise RuntimeError("Decoded probe JWT payload is not a JSON object.")
    return claims


async def verify_api_bound_to_verified_database(
    *,
    engine: AsyncEngine,
    api_client: httpx.AsyncClient,
    auth_client: httpx.AsyncClient,
    publishable_key: str,
) -> dict[str, Any]:
    """Prove `api_client` is backed by the exact verified `travel_partner_test` DB before mutations.

    Issues strictly read-only API requests (`GET /health/ready` and `GET /api/v1/account`) against
    a short-lived ephemeral account/session probe inserted into the already-verified
    `travel_partner_test` database and always deleted in `finally`. If `api_client` points to any
    other database (such as development `travel_partner`) or another auth issuer, this fails closed
    before `POST /api/v1/account/bootstrap` or any mutating API call is ever sent.
    """
    ready_resp = await api_client.get("/health/ready")
    if ready_resp.status_code != 200:
        raise RuntimeError(
            f"API readiness check failed ({ready_resp.status_code}) before DB-binding probe: "
            f"{_extract_problem_detail(ready_resp)}"
        )

    probe_hex = uuid4().hex[:12]
    probe_email = f"b7-db-bind-{probe_hex}@example.com"
    signup_resp = await auth_client.post(
        "/auth/v1/signup",
        json={"email": probe_email, "password": DEFAULT_SYNTHETIC_PASS},
        headers={"apikey": publishable_key, "Content-Type": "application/json"},
    )
    if signup_resp.status_code != 200:
        raise RuntimeError(
            f"Auth stub probe signup failed ({signup_resp.status_code}): "
            f"{_extract_problem_detail(signup_resp)}"
        )
    probe_token = str(signup_resp.json().get("access_token") or "")
    if not probe_token:
        raise RuntimeError("Auth stub probe signup did not return an access_token.")

    claims = _decode_jwt_payload_unverified(probe_token)
    issuer = str(claims.get("iss") or "").strip()
    subject = str(claims.get("sub") or "").strip()
    session_claim = str(claims.get("session_id") or claims.get("sid") or "").strip()
    if not issuer or not subject or not session_claim:
        raise RuntimeError("Probe JWT is missing required iss, sub, or session_id claim.")

    ext_identity_hash = derive_external_identity_hash(issuer, subject)
    ext_session_hash = derive_external_session_hash(issuer, session_claim)
    probe_account_id = uuid4()
    probe_session_id = uuid4()
    probe_nonce = f"B7-DB-BIND-{uuid4().hex[:16]}"
    now = datetime.now(UTC)

    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO public.accounts ("
                "id, issuer, external_subject, external_identity_hash, display_name, "
                "preferred_locale, preferred_currency, home_timezone, status, "
                "session_epoch, version, created_at, updated_at"
                ") VALUES ("
                ":id, :issuer, :sub, :ext_id_hash, :display_name, "
                "'en', 'USD', 'UTC', 'ACTIVE', 1, 1, :now, :now"
                ")"
            ),
            {
                "id": probe_account_id,
                "issuer": issuer,
                "sub": subject,
                "ext_id_hash": ext_identity_hash,
                "display_name": probe_nonce,
                "now": now,
            },
        )
        await conn.execute(
            text(
                "INSERT INTO public.account_sessions ("
                "id, account_id, external_session_id_hash, device_id, device_label, "
                "status, last_seen_at, created_at, updated_at"
                ") VALUES ("
                ":sid, :aid, :ext_sid_hash, :device_id, 'B7 DB Binding Probe', "
                "'ACTIVE', :now, :now, :now"
                ")"
            ),
            {
                "sid": probe_session_id,
                "aid": probe_account_id,
                "ext_sid_hash": ext_session_hash,
                "device_id": f"b7-db-bind-{probe_hex}",
                "now": now,
            },
        )

    try:
        acct_resp = await api_client.get(
            "/api/v1/account",
            headers={"Authorization": f"Bearer {probe_token}"},
        )
        if acct_resp.status_code != 200:
            raise RuntimeError(
                "API-to-database binding verification failed: read-only GET /api/v1/account "
                f"returned {acct_resp.status_code} ({_extract_problem_detail(acct_resp)}). "
                "Refusing to run because the target API is not demonstrably connected to the "
                f"verified {EXPECTED_DB_NAME!r} database (or uses a different auth issuer)."
            )
        try:
            body = acct_resp.json()
        except ValueError:
            raise RuntimeError(
                "API-to-database binding verification failed: GET /api/v1/account returned "
                "non-JSON content."
            ) from None
        if (
            not isinstance(body, dict)
            or body.get("account_id") != str(probe_account_id)
            or body.get("current_session_id") != str(probe_session_id)
            or body.get("display_name") != probe_nonce
        ):
            raise RuntimeError(
                "API-to-database binding verification failed: GET /api/v1/account did not match "
                f"the ephemeral probe inserted into verified {EXPECTED_DB_NAME!r}."
            )
        return {
            "verified": True,
            "method": "read_only_ephemeral_account_probe",
            "database": EXPECTED_DB_NAME,
        }
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM public.account_sessions WHERE id = :sid AND account_id = :aid"),
                {"sid": probe_session_id, "aid": probe_account_id},
            )
            await conn.execute(
                text("DELETE FROM public.accounts WHERE id = :aid"),
                {"aid": probe_account_id},
            )


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _extract_problem_detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:300]
    if isinstance(body, dict):
        code = body.get("code") or body.get("error_code") or ""
        detail = body.get("detail") or body.get("msg") or ""
        return f"{code}: {detail}".strip(": ")
    return str(body)[:300]


async def authenticate_and_bootstrap(
    *,
    auth_client: httpx.AsyncClient,
    api_client: httpx.AsyncClient,
    email: str,
    password: str,
    publishable_key: str,
    device_id: str,
    device_label: str,
    display_name: str = "B7 Alpha Tester",
) -> AuthSession:
    """Sign in or register the disposable synthetic account and bootstrap its API session."""
    auth_headers = {"apikey": publishable_key, "Content-Type": "application/json"}
    creds = {"email": email, "password": password}

    token_resp = await auth_client.post(
        "/auth/v1/token?grant_type=password",
        json=creds,
        headers=auth_headers,
    )
    if token_resp.status_code in {400, 401}:
        signup_resp = await auth_client.post(
            "/auth/v1/signup",
            json=creds,
            headers=auth_headers,
        )
        if signup_resp.status_code != 200:
            raise RuntimeError(
                f"Auth stub signup failed ({signup_resp.status_code}): "
                f"{_extract_problem_detail(signup_resp)}"
            )
        auth_data = signup_resp.json()
    elif token_resp.status_code == 200:
        auth_data = token_resp.json()
    else:
        raise RuntimeError(
            f"Auth stub password sign-in failed ({token_resp.status_code}): "
            f"{_extract_problem_detail(token_resp)}"
        )

    access_token = str(auth_data.get("access_token") or "")
    if not access_token:
        raise RuntimeError("Auth stub response did not include an access_token.")

    boot_resp = await api_client.post(
        "/api/v1/account/bootstrap",
        json={
            "display_name": display_name,
            "preferred_currency": "JPY",
            "home_timezone": "Asia/Tokyo",
            "device_id": device_id,
            "device_label": device_label,
        },
        headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
    )
    if boot_resp.status_code not in {200, 201}:
        raise RuntimeError(
            f"Account bootstrap failed ({boot_resp.status_code}): "
            f"{_extract_problem_detail(boot_resp)}"
        )
    boot = boot_resp.json()
    return AuthSession(
        account_id=str(boot["account_id"]),
        auth_subject=str(auth_data.get("user", {}).get("id", "")),
        session_id=str(boot["current_session_id"]),
        email=email,
        access_token=access_token,
    )


async def _post_sync_command(
    api_client: httpx.AsyncClient,
    *,
    token: str,
    device_id: str,
    command_type: str,
    entity_id: str,
    payload: dict[str, Any],
    base_version: int | None = None,
    expected_statuses: tuple[int, ...] = (200, 201),
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "operation_id": f"b7fix-{uuid4()}",
        "device_id": device_id,
        "sync_protocol_version": 2,
        "command_type": command_type,
        "entity_id": entity_id,
        "client_created_at": _now_iso(),
        "payload": payload,
    }
    if base_version is not None:
        body["base_version"] = base_version
    resp = await api_client.post(
        "/api/v1/sync/commands",
        json=body,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    if resp.status_code not in expected_statuses:
        raise RuntimeError(
            f"Sync command {command_type} on {entity_id} failed ({resp.status_code}): "
            f"{_extract_problem_detail(resp)}"
        )
    data = resp.json()
    if not isinstance(data, dict):
        raise RuntimeError(f"Unexpected non-object response from {command_type}.")
    return data


async def _list_all_active_trips(
    api_client: httpx.AsyncClient,
    *,
    token: str,
) -> list[dict[str, Any]]:
    trips: list[dict[str, Any]] = []
    cursor: str | None = None
    headers = {"Authorization": f"Bearer {token}"}
    while True:
        params: dict[str, Any] = {"limit": 100}
        if cursor is not None:
            params["cursor"] = cursor
        resp = await api_client.get("/api/v1/trips", params=params, headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(
                f"GET /api/v1/trips failed ({resp.status_code}): {_extract_problem_detail(resp)}"
            )
        page = resp.json()
        trips.extend(page.get("items", []))
        if not page.get("has_more"):
            break
        cursor = page.get("next_cursor")
        if not cursor:
            break
    return trips


async def _soft_delete_fixture_trips(
    api_client: httpx.AsyncClient,
    *,
    session: AuthSession,
    device_id: str,
) -> list[str]:
    active_trips = await _list_all_active_trips(api_client, token=session.access_token)
    fixture_trips = [
        t for t in active_trips if str(t.get("title", "")).startswith(FIXTURE_TITLE_PREFIX)
    ]
    deleted_ids: list[str] = []
    for trip in fixture_trips:
        tid = str(trip["id"])
        version = int(trip["version"])
        await _post_sync_command(
            api_client,
            token=session.access_token,
            device_id=device_id,
            command_type="trip.delete",
            entity_id=tid,
            base_version=version,
            payload={},
            expected_statuses=(200,),
        )
        deleted_ids.append(tid)
    return deleted_ids


async def _hard_delete_fixture_rows_strictly(
    engine: AsyncEngine,
    *,
    account_id: str,
) -> list[str]:
    """Delete strictly `[B7-FIX-*]` rows for the disposable account (never truncating tables)."""
    async with engine.begin() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, scope_id FROM public.trips "
                    "WHERE owner_account_id = :account_id "
                    "  AND title LIKE :title_prefix"
                ),
                {
                    "account_id": UUID(account_id),
                    "title_prefix": f"{FIXTURE_TITLE_PREFIX}%",
                },
            )
        ).all()
        if not rows:
            return []

        trip_ids = [row[0] for row in rows]
        scope_ids = [str(row[1]) for row in rows]

        for table_name in _TRIP_SCOPED_CHILD_TABLES:
            exists = await conn.scalar(text(f"SELECT to_regclass('public.{table_name}')"))
            if exists is not None:
                await conn.execute(
                    text(
                        f"DELETE FROM public.{table_name} "  # noqa: S608
                        "WHERE trip_id = ANY(:trip_ids)"
                    ),
                    {"trip_ids": trip_ids},
                )
        await conn.execute(
            text("DELETE FROM public.sync_changes WHERE scope_id = ANY(:scope_ids)"),
            {"scope_ids": scope_ids},
        )
        await conn.execute(
            text("DELETE FROM public.entitlement_events WHERE scope_id = ANY(:scope_ids)"),
            {"scope_ids": scope_ids},
        )
        await conn.execute(
            text("DELETE FROM public.trip_memberships WHERE trip_id = ANY(:trip_ids)"),
            {"trip_ids": trip_ids},
        )
        await conn.execute(
            text("DELETE FROM public.trips WHERE id = ANY(:trip_ids)"),
            {"trip_ids": trip_ids},
        )
        return [str(tid) for tid in trip_ids]


async def _patch_plan_hard_bookings_and_items(
    engine: AsyncEngine,
    *,
    plan_id: str,
    account_id: str,
    bookings: list[dict[str, Any]],
    schedule_items: list[dict[str, Any]],
) -> None:
    """Narrowly seed normalized bookings/schedule_items and derived JSON projections.

    Caller MUST follow with a supported `plan.dates.materialize` command so the production
    service validates every seeded record and writes canonical `sync_changes` + snapshot DTOs.
    """
    from travel_partner.modules.itinerary.domain.records import (
        deterministic_booking_uuid,
        deterministic_schedule_item_uuid,
    )

    plan_uuid = UUID(plan_id)
    acct_uuid = UUID(account_id)
    async with engine.begin() as conn:
        meta = (
            await conn.execute(
                text(
                    "UPDATE public.trip_plans "
                    "SET bookings_json = CAST(:bookings AS jsonb), "
                    "    schedule_items_json = CAST(:schedule_items AS jsonb) "
                    "WHERE id = :plan_id "
                    "  AND owner_account_id = :account_id "
                    "RETURNING trip_id, scope_id"
                ),
                {
                    "bookings": json.dumps(bookings),
                    "schedule_items": json.dumps(schedule_items),
                    "plan_id": plan_uuid,
                    "account_id": acct_uuid,
                },
            )
        ).all()
        if len(meta) != 1:
            raise RuntimeError(
                f"Expected to patch exactly 1 trip_plans row for plan_id={plan_id}, "
                f"updated {len(meta)}."
            )
        trip_uuid, scope_id = meta[0]
        has_bookings_tbl = await conn.scalar(text("SELECT to_regclass('public.bookings')"))
        if has_bookings_tbl is not None:
            await conn.execute(
                text("DELETE FROM public.schedule_items WHERE plan_id = :pid"),
                {"pid": plan_uuid},
            )
            await conn.execute(
                text("DELETE FROM public.bookings WHERE plan_id = :pid"),
                {"pid": plan_uuid},
            )
            bk_uuid_by_key: dict[str, UUID] = {}
            for bk in bookings:
                bk_key = str(bk["booking_id"])
                bk_uuid = deterministic_booking_uuid(plan_uuid, bk_key)
                bk_uuid_by_key[bk_key] = bk_uuid
                await conn.execute(
                    text(
                        "INSERT INTO public.bookings "
                        "(id, trip_id, plan_id, scope_id, owner_account_id, booking_key, title, "
                        "is_hard_booking, target_kind, target_id, status, time_basis, version, "
                        "created_at, updated_at) "
                        "VALUES (:id, :tid, :pid, :sid, :aid, :bkey, :title, :hard, :tkind, "
                        ":tid_ref, :status, 'RELATIVE_DAY', 1, NOW(), NOW())"
                    ),
                    {
                        "id": bk_uuid,
                        "tid": trip_uuid,
                        "pid": plan_uuid,
                        "sid": scope_id,
                        "aid": acct_uuid,
                        "bkey": bk_key,
                        "title": str(bk["title"]),
                        "hard": bool(bk.get("is_hard_booking", True)),
                        "tkind": str(bk["target_kind"]),
                        "tid_ref": str(bk["target_id"]),
                        "status": str(bk.get("status", "ACTIVE")),
                    },
                )
            for it in schedule_items:
                it_key = str(it["item_id"])
                it_uuid = deterministic_schedule_item_uuid(plan_uuid, it_key)
                sm = int(it["start_minute"])
                em = int(it["end_minute"])
                dur = max(1, em - sm)
                ref_bk_key = it.get("booking_id")
                ref_bk_uuid = bk_uuid_by_key.get(str(ref_bk_key)) if ref_bk_key else None
                await conn.execute(
                    text(
                        "INSERT INTO public.schedule_items "
                        "(id, trip_id, plan_id, scope_id, owner_account_id, item_key, title, "
                        "kind, fixity, execution_status, plan_status, leg_key, day_trip_key, "
                        "day_index, time_basis, start_minute, end_minute, duration_minutes, "
                        "booking_id, participants_json, version, created_at, updated_at) "
                        "VALUES (:id, :tid, :pid, :sid, :aid, :ikey, :title, 'SINGLE_PLACE', "
                        ":fixity, 'PLANNED', :pstatus, :lkey, :dtkey, :day_idx, 'RELATIVE_DAY', "
                        ":sm, :em, :dur, :bk_id, CAST(:parts AS jsonb), 1, NOW(), NOW())"
                    ),
                    {
                        "id": it_uuid,
                        "tid": trip_uuid,
                        "pid": plan_uuid,
                        "sid": scope_id,
                        "aid": acct_uuid,
                        "ikey": it_key,
                        "title": str(it["title"]),
                        "fixity": str(it.get("fixity", "FLEXIBLE")),
                        "pstatus": str(it.get("status", "SCHEDULED")),
                        "lkey": it.get("leg_id"),
                        "dtkey": it.get("day_trip_id"),
                        "day_idx": it.get("day_index"),
                        "sm": sm,
                        "em": em,
                        "dur": dur,
                        "bk_id": ref_bk_uuid,
                        "parts": json.dumps(it.get("participants", [])),
                    },
                )


async def _materialize_plan(
    api_client: httpx.AsyncClient,
    *,
    token: str,
    device_id: str,
    trip_id: str,
    plan_id: str,
    base_plan_revision: int,
    trip_start_date: str,
    resolutions: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    preview_body: dict[str, Any] = {"trip_start_date": trip_start_date}
    if resolutions:
        preview_body["resolutions"] = resolutions
    prev_resp = await api_client.post(
        f"/api/v1/trips/{trip_id}/dates/materialize/preview",
        json=preview_body,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    if prev_resp.status_code != 200:
        raise RuntimeError(
            f"Materialization preview failed ({prev_resp.status_code}): "
            f"{_extract_problem_detail(prev_resp)}"
        )
    preview = prev_resp.json()
    if not preview.get("can_apply_directly"):
        raise RuntimeError(
            f"Materialization preview on {trip_id} cannot apply directly: "
            f"unresolved_dst={preview.get('unresolved_dst_item_ids')}, "
            f"out_of_range={preview.get('out_of_range_item_ids')}, "
            f"hb_conflicts={preview.get('hard_booking_conflict_ids')}"
        )

    apply_payload: dict[str, Any] = {
        "trip_start_date": trip_start_date,
        "rule_set_version": preview["rule_set_version"],
        "preview_input_hash": preview["preview_input_hash"],
        "preview_token": preview["preview_token"],
    }
    if resolutions:
        apply_payload["resolutions"] = resolutions
    return await _post_sync_command(
        api_client,
        token=token,
        device_id=device_id,
        command_type="plan.dates.materialize",
        entity_id=plan_id,
        base_version=base_plan_revision,
        payload=apply_payload,
        expected_statuses=(200,),
    )


async def _seed_tokyo_osaka_hardbooking_fixture(
    *,
    api_client: httpx.AsyncClient,
    engine: AsyncEngine,
    session: AuthSession,
    title: str,
    booking_id: str,
    booking_title: str,
    osaka_item_id: str,
    osaka_item_title: str,
    tokyo_item_id: str,
    tokyo_item_title: str,
    include_kyoto_replacement_route: bool,
) -> dict[str, Any]:
    trip_id = str(uuid4())
    route_osaka_id = str(uuid4())
    route_kyoto_id = str(uuid4()) if include_kyoto_replacement_route else None
    plan_id = str(uuid4())
    budget_id = str(uuid4())

    await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="trip.create",
        entity_id=trip_id,
        payload={
            "title": title,
            "destination_summary": "Tokyo -> Osaka",
            "base_currency": "JPY",
            "expected_travelers": 2,
        },
        expected_statuses=(201,),
    )

    shinkansen_option = {
        "option_id": "opt-shinkansen",
        "mode": "TRAIN",
        "label": "Nozomi Shinkansen",
        "estimated_minor": "14720",
        "pricing_basis": "PER_PERSON",
        "door_to_door_buffer_minutes": 30,
        "segments": [
            {
                "segment_id": "seg-tyo-osa-1",
                "origin_code": "TYO",
                "destination_code": "OSA",
                "mode": "TRAIN",
                "duration_minutes": 150,
                "waypoints": [],
            }
        ],
    }

    await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="route.create",
        entity_id=route_osaka_id,
        payload={
            "trip_id": trip_id,
            "title": "Tokyo -> Osaka (Finalized)",
            "is_anchor": True,
            "total_days": 6,
            "expected_travelers": 2,
            "start_boundary": {
                "location_code": "SGN",
                "country_code": "VN",
                "timezone": "Asia/Ho_Chi_Minh",
            },
            "end_boundary": {
                "location_code": "SGN",
                "country_code": "VN",
                "timezone": "Asia/Ho_Chi_Minh",
            },
            "main_stops": [
                {
                    "stop_key": "s-tyo",
                    "city_code": "TYO",
                    "country_code": "JP",
                    "timezone": "Asia/Tokyo",
                    "nights": 3,
                    "estimated_minor": "45000",
                },
                {
                    "stop_key": "s-osa",
                    "city_code": "OSA",
                    "country_code": "JP",
                    "timezone": "Asia/Tokyo",
                    "nights": 2,
                    "estimated_minor": "30000",
                },
            ],
            "transits": [
                {
                    "transit_key": "tr-tyo-osa",
                    "from_stop_key": "s-tyo",
                    "to_stop_key": "s-osa",
                    "status": "SPECIFIED",
                    "options": [shinkansen_option],
                    "selected_option_id": "opt-shinkansen",
                    "estimated_minor": "29440",
                    "estimated_duration_minutes": 150,
                }
            ],
            "day_budget_contexts": [
                [1, "s-tyo"],
                [2, "s-tyo"],
                [3, "s-tyo"],
                [4, "s-osa"],
                [5, "s-osa"],
                [6, "s-osa"],
            ],
        },
        expected_statuses=(201,),
    )

    if route_kyoto_id is not None:
        await _post_sync_command(
            api_client,
            token=session.access_token,
            device_id=SEEDER_DEVICE_ID,
            command_type="route.create",
            entity_id=route_kyoto_id,
            payload={
                "trip_id": trip_id,
                "title": "Tokyo -> Kyoto Replacement",
                "is_anchor": False,
                "total_days": 6,
                "expected_travelers": 2,
                "start_boundary": {
                    "location_code": "SGN",
                    "country_code": "VN",
                    "timezone": "Asia/Ho_Chi_Minh",
                },
                "end_boundary": {
                    "location_code": "SGN",
                    "country_code": "VN",
                    "timezone": "Asia/Ho_Chi_Minh",
                },
                "main_stops": [
                    {
                        "stop_key": "s-tyo",
                        "city_code": "TYO",
                        "country_code": "JP",
                        "timezone": "Asia/Tokyo",
                        "nights": 3,
                        "estimated_minor": "45000",
                    },
                    {
                        "stop_key": "s-kyo",
                        "city_code": "KYO",
                        "country_code": "JP",
                        "timezone": "Asia/Tokyo",
                        "nights": 2,
                        "estimated_minor": "32000",
                    },
                ],
                "transits": [
                    {
                        "transit_key": "tr-tyo-kyo",
                        "from_stop_key": "s-tyo",
                        "to_stop_key": "s-kyo",
                        "status": "SPECIFIED",
                        "estimated_minor": "27940",
                        "estimated_duration_minutes": 135,
                    }
                ],
                "day_budget_contexts": [
                    [1, "s-tyo"],
                    [2, "s-tyo"],
                    [3, "s-tyo"],
                    [4, "s-kyo"],
                    [5, "s-kyo"],
                    [6, "s-kyo"],
                ],
            },
            expected_statuses=(201,),
        )

    fin_ack = await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="trip.finalize_route",
        entity_id=trip_id,
        base_version=1,
        payload={
            "candidate_route_id": route_osaka_id,
            "plan_id": plan_id,
            "budget_id": budget_id,
            "expected_versions": {"candidate_route_version": 1},
        },
        expected_statuses=(200,),
    )
    plan_snap = next(
        e["snapshot"]
        for e in fin_ack.get("affected_entities", [])
        if e.get("entity_type") == "trip_plan"
    )
    transit_key = str(plan_snap["inter_leg_transits"][0]["transit_key"])

    await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="plan.transit.select_option",
        entity_id=plan_id,
        base_version=1,
        payload={
            "transit_key": transit_key,
            "options": [shinkansen_option],
            "selected_option_id": "opt-shinkansen",
            "departure_day": 4,
            "departure_minute_of_day": 540,
        },
        expected_statuses=(200,),
    )

    bookings_payload = [
        {
            "booking_id": booking_id,
            "title": booking_title,
            "is_hard_booking": True,
            "target_kind": "LEG",
            "target_id": "leg-s-osa",
            "scheduled_day": 4,
            "status": "ACTIVE",
        }
    ]
    schedule_items_payload = [
        {
            "item_id": osaka_item_id,
            "leg_id": "leg-s-osa",
            "day_trip_id": None,
            "title": osaka_item_title,
            "day_index": 4,
            "start_minute": 1140,
            "end_minute": 1260,
            "fixity": "HARD_BOOKING",
            "booking_id": None,
            "place_id": None,
            "participants": ["owner"],
            "status": "SCHEDULED",
        },
        {
            "item_id": tokyo_item_id,
            "leg_id": "leg-s-tyo",
            "day_trip_id": None,
            "title": tokyo_item_title,
            "day_index": 1,
            "start_minute": 600,
            "end_minute": 660,
            "fixity": "HARD_BOOKING",
            "booking_id": None,
            "place_id": None,
            "participants": ["owner"],
            "status": "SCHEDULED",
        },
    ]
    await _patch_plan_hard_bookings_and_items(
        engine,
        plan_id=plan_id,
        account_id=session.account_id,
        bookings=bookings_payload,
        schedule_items=schedule_items_payload,
    )

    mat_ack = await _materialize_plan(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        trip_id=trip_id,
        plan_id=plan_id,
        base_plan_revision=2,
        trip_start_date="2026-10-10",
    )
    mat_plan = next(
        e["snapshot"]
        for e in mat_ack.get("affected_entities", [])
        if e.get("entity_type") == "trip_plan"
    )
    return {
        "title": title,
        "trip_id": trip_id,
        "plan_id": plan_id,
        "budget_id": budget_id,
        "finalized_route_id": route_osaka_id,
        "replacement_route_id": route_kyoto_id,
        "plan_revision": int(mat_plan["plan_revision"]),
        "leg_keys": [leg["leg_key"] for leg in mat_plan["legs"]],
        "transit_key": transit_key,
        "hard_booking_ids": [bk["booking_id"] for bk in mat_plan["bookings"]],
        "standalone_hard_item_id": osaka_item_id,
        "preserved_fixed_instant_item_id": tokyo_item_id,
        "materialized_event_ids": [ev["item_id"] for ev in mat_plan["materialized_events"]],
    }


async def _seed_tokyo_kyoto_osaka_structural_fixture(
    *,
    api_client: httpx.AsyncClient,
    engine: AsyncEngine,
    session: AuthSession,
) -> dict[str, Any]:
    """Seed 3-leg Tokyo -> Kyoto -> Osaka plan for shifted-leg standalone HardBooking testing.

    Moving `leg-s-osa` earlier (`[leg-s-tyo, leg-s-osa, leg-s-kyo]`) shifts `leg-s-osa` from
    Day 5-7 to Day 3-5, displacing Day 6 `bk-struct-osaka-hotel` and standalone
    `hb-struct-osaka-dinner` into `needs_review_entries` while leaving `leg-s-tyo` (Day 1-3)
    and `hb-struct-tyo-flight` (`2026-10-10T01:00:00Z`) completely unaffected.
    """
    title = FIXTURE_TITLES["cat3_structural"]
    trip_id = str(uuid4())
    route_id = str(uuid4())
    plan_id = str(uuid4())
    budget_id = str(uuid4())

    await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="trip.create",
        entity_id=trip_id,
        payload={
            "title": title,
            "destination_summary": "Tokyo -> Kyoto -> Osaka",
            "base_currency": "JPY",
            "expected_travelers": 2,
        },
        expected_statuses=(201,),
    )

    shinkansen_tyo_kyo = {
        "option_id": "opt-shinkansen-tyo-kyo",
        "mode": "TRAIN",
        "label": "Nozomi Tokyo -> Kyoto",
        "estimated_minor": "13970",
        "pricing_basis": "PER_PERSON",
        "door_to_door_buffer_minutes": 25,
        "segments": [
            {
                "segment_id": "seg-tyo-kyo-1",
                "origin_code": "TYO",
                "destination_code": "KYO",
                "mode": "TRAIN",
                "duration_minutes": 135,
                "waypoints": [],
            }
        ],
    }
    rapid_kyo_osa = {
        "option_id": "opt-rapid-kyo-osa",
        "mode": "TRAIN",
        "label": "JR Special Rapid Kyoto -> Osaka",
        "estimated_minor": "580",
        "pricing_basis": "PER_PERSON",
        "door_to_door_buffer_minutes": 15,
        "segments": [
            {
                "segment_id": "seg-kyo-osa-1",
                "origin_code": "KYO",
                "destination_code": "OSA",
                "mode": "TRAIN",
                "duration_minutes": 30,
                "waypoints": [],
            }
        ],
    }

    await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="route.create",
        entity_id=route_id,
        payload={
            "trip_id": trip_id,
            "title": "Tokyo -> Kyoto -> Osaka (Finalized)",
            "is_anchor": True,
            "total_days": 7,
            "expected_travelers": 2,
            "start_boundary": {
                "location_code": "SGN",
                "country_code": "VN",
                "timezone": "Asia/Ho_Chi_Minh",
            },
            "end_boundary": {
                "location_code": "SGN",
                "country_code": "VN",
                "timezone": "Asia/Ho_Chi_Minh",
            },
            "main_stops": [
                {
                    "stop_key": "s-tyo",
                    "city_code": "TYO",
                    "country_code": "JP",
                    "timezone": "Asia/Tokyo",
                    "nights": 2,
                    "estimated_minor": "32000",
                },
                {
                    "stop_key": "s-kyo",
                    "city_code": "KYO",
                    "country_code": "JP",
                    "timezone": "Asia/Tokyo",
                    "nights": 2,
                    "estimated_minor": "30000",
                },
                {
                    "stop_key": "s-osa",
                    "city_code": "OSA",
                    "country_code": "JP",
                    "timezone": "Asia/Tokyo",
                    "nights": 2,
                    "estimated_minor": "28000",
                },
            ],
            "transits": [
                {
                    "transit_key": "tr-tyo-kyo",
                    "from_stop_key": "s-tyo",
                    "to_stop_key": "s-kyo",
                    "status": "SPECIFIED",
                    "options": [shinkansen_tyo_kyo],
                    "selected_option_id": "opt-shinkansen-tyo-kyo",
                    "estimated_minor": "27940",
                    "estimated_duration_minutes": 135,
                },
                {
                    "transit_key": "tr-kyo-osa",
                    "from_stop_key": "s-kyo",
                    "to_stop_key": "s-osa",
                    "status": "SPECIFIED",
                    "options": [rapid_kyo_osa],
                    "selected_option_id": "opt-rapid-kyo-osa",
                    "estimated_minor": "1160",
                    "estimated_duration_minutes": 30,
                },
            ],
            "day_budget_contexts": [
                [1, "s-tyo"],
                [2, "s-tyo"],
                [3, "s-kyo"],
                [4, "s-kyo"],
                [5, "s-osa"],
                [6, "s-osa"],
                [7, "s-osa"],
            ],
        },
        expected_statuses=(201,),
    )

    fin_ack = await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="trip.finalize_route",
        entity_id=trip_id,
        base_version=1,
        payload={
            "candidate_route_id": route_id,
            "plan_id": plan_id,
            "budget_id": budget_id,
            "expected_versions": {"candidate_route_version": 1},
        },
        expected_statuses=(200,),
    )
    plan_snap = next(
        e["snapshot"]
        for e in fin_ack.get("affected_entities", [])
        if e.get("entity_type") == "trip_plan"
    )
    transit_keys = [str(tr["transit_key"]) for tr in plan_snap["inter_leg_transits"]]

    await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="plan.transit.select_option",
        entity_id=plan_id,
        base_version=1,
        payload={
            "transit_key": transit_keys[0],
            "options": [shinkansen_tyo_kyo],
            "selected_option_id": "opt-shinkansen-tyo-kyo",
            "departure_day": 3,
            "departure_minute_of_day": 540,
        },
        expected_statuses=(200,),
    )
    await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="plan.transit.select_option",
        entity_id=plan_id,
        base_version=2,
        payload={
            "transit_key": transit_keys[1],
            "options": [rapid_kyo_osa],
            "selected_option_id": "opt-rapid-kyo-osa",
            "departure_day": 5,
            "departure_minute_of_day": 600,
        },
        expected_statuses=(200,),
    )

    bookings_payload = [
        {
            "booking_id": "bk-struct-osaka-hotel",
            "title": "Osaka Station Hotel (HardBooking)",
            "is_hard_booking": True,
            "target_kind": "LEG",
            "target_id": "leg-s-osa",
            "scheduled_day": 6,
            "status": "ACTIVE",
        }
    ]
    schedule_items_payload = [
        {
            "item_id": "hb-struct-osaka-dinner",
            "leg_id": "leg-s-osa",
            "day_trip_id": None,
            "title": "Dotonbori Tasting Dinner (Standalone Fixed)",
            "day_index": 6,
            "start_minute": 1140,
            "end_minute": 1260,
            "fixity": "HARD_BOOKING",
            "booking_id": None,
            "place_id": None,
            "participants": ["owner"],
            "status": "SCHEDULED",
        },
        {
            "item_id": "hb-struct-tyo-flight",
            "leg_id": "leg-s-tyo",
            "day_trip_id": None,
            "title": "Narita Arrival Transfer (Fixed Instant)",
            "day_index": 1,
            "start_minute": 600,
            "end_minute": 660,
            "fixity": "HARD_BOOKING",
            "booking_id": None,
            "place_id": None,
            "participants": ["owner"],
            "status": "SCHEDULED",
        },
    ]
    await _patch_plan_hard_bookings_and_items(
        engine,
        plan_id=plan_id,
        account_id=session.account_id,
        bookings=bookings_payload,
        schedule_items=schedule_items_payload,
    )

    mat_ack = await _materialize_plan(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        trip_id=trip_id,
        plan_id=plan_id,
        base_plan_revision=3,
        trip_start_date="2026-10-10",
    )
    mat_plan = next(
        e["snapshot"]
        for e in mat_ack.get("affected_entities", [])
        if e.get("entity_type") == "trip_plan"
    )
    return {
        "title": title,
        "trip_id": trip_id,
        "plan_id": plan_id,
        "budget_id": budget_id,
        "finalized_route_id": route_id,
        "plan_revision": int(mat_plan["plan_revision"]),
        "leg_keys": [leg["leg_key"] for leg in mat_plan["legs"]],
        "transit_keys": transit_keys,
        "hard_booking_ids": [bk["booking_id"] for bk in mat_plan["bookings"]],
        "standalone_hard_item_id": "hb-struct-osaka-dinner",
        "preserved_fixed_instant_item_id": "hb-struct-tyo-flight",
        "materialized_event_ids": [ev["item_id"] for ev in mat_plan["materialized_events"]],
    }


async def _seed_cat4_structural_conflict_fixture(
    *,
    api_client: httpx.AsyncClient,
    session: AuthSession,
) -> dict[str, Any]:
    trip_id = str(uuid4())
    route_id = str(uuid4())
    plan_id = str(uuid4())
    budget_id = str(uuid4())
    title = FIXTURE_TITLES["cat4_structural"]

    await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="trip.create",
        entity_id=trip_id,
        payload={
            "title": title,
            "destination_summary": "Hanoi -> Da Nang",
            "base_currency": "VND",
            "expected_travelers": 2,
        },
        expected_statuses=(201,),
    )
    await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="route.create",
        entity_id=route_id,
        payload={
            "trip_id": trip_id,
            "title": "Hanoi -> Da Nang Baseline",
            "is_anchor": True,
            "total_days": 5,
            "expected_travelers": 2,
            "start_boundary": {
                "location_code": "HAN",
                "country_code": "VN",
                "timezone": "Asia/Ho_Chi_Minh",
            },
            "end_boundary": {
                "location_code": "HAN",
                "country_code": "VN",
                "timezone": "Asia/Ho_Chi_Minh",
            },
            "main_stops": [
                {
                    "stop_key": "s-han",
                    "city_code": "HAN",
                    "country_code": "VN",
                    "timezone": "Asia/Ho_Chi_Minh",
                    "nights": 2,
                    "estimated_minor": "2400000",
                },
                {
                    "stop_key": "s-dad",
                    "city_code": "DAD",
                    "country_code": "VN",
                    "timezone": "Asia/Ho_Chi_Minh",
                    "nights": 2,
                    "estimated_minor": "2200000",
                },
            ],
            "transits": [
                {
                    "transit_key": "tr-han-dad",
                    "from_stop_key": "s-han",
                    "to_stop_key": "s-dad",
                    "status": "SPECIFIED",
                    "estimated_minor": "1800000",
                    "estimated_duration_minutes": 85,
                }
            ],
            "day_budget_contexts": [
                [1, "s-han"],
                [2, "s-han"],
                [3, "s-dad"],
                [4, "s-dad"],
                [5, "s-dad"],
            ],
        },
        expected_statuses=(201,),
    )
    fin_ack = await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="trip.finalize_route",
        entity_id=trip_id,
        base_version=1,
        payload={
            "candidate_route_id": route_id,
            "plan_id": plan_id,
            "budget_id": budget_id,
            "expected_versions": {"candidate_route_version": 1},
        },
        expected_statuses=(200,),
    )
    plan_snap = next(
        e["snapshot"]
        for e in fin_ack.get("affected_entities", [])
        if e.get("entity_type") == "trip_plan"
    )
    return {
        "title": title,
        "trip_id": trip_id,
        "plan_id": plan_id,
        "budget_id": budget_id,
        "route_id": route_id,
        "plan_revision": int(plan_snap["plan_revision"]),
        "leg_keys": [leg["leg_key"] for leg in plan_snap["legs"]],
    }


async def _seed_us_dst_trip(
    *,
    api_client: httpx.AsyncClient,
    session: AuthSession,
    title: str,
    day_trip_key: str,
    day_trip_city: str,
    day_trip_return_minute: int,
    materialize_start_date: str | None = None,
    materialize_resolutions: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    trip_id = str(uuid4())
    route_id = str(uuid4())
    plan_id = str(uuid4())
    budget_id = str(uuid4())

    await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="trip.create",
        entity_id=trip_id,
        payload={
            "title": title,
            "destination_summary": "New York -> Boston (America/New_York DST)",
            "base_currency": "USD",
            "expected_travelers": 2,
        },
        expected_statuses=(201,),
    )

    acela_option = {
        "option_id": "opt-acela",
        "mode": "TRAIN",
        "label": "Acela Express",
        "estimated_minor": "15000",
        "pricing_basis": "PER_PERSON",
        "door_to_door_buffer_minutes": 25,
        "segments": [
            {
                "segment_id": "seg-nyc-bos-1",
                "origin_code": "NYC",
                "destination_code": "BOS",
                "mode": "TRAIN",
                "duration_minutes": 210,
                "waypoints": [],
            }
        ],
    }
    await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="route.create",
        entity_id=route_id,
        payload={
            "trip_id": trip_id,
            "title": "NYC -> Boston DST Route",
            "is_anchor": True,
            "total_days": 5,
            "expected_travelers": 2,
            "start_boundary": {
                "location_code": "SFO",
                "country_code": "US",
                "timezone": "America/Los_Angeles",
            },
            "end_boundary": {
                "location_code": "SFO",
                "country_code": "US",
                "timezone": "America/Los_Angeles",
            },
            "main_stops": [
                {
                    "stop_key": "s-nyc",
                    "city_code": "NYC",
                    "country_code": "US",
                    "timezone": "America/New_York",
                    "nights": 2,
                    "estimated_minor": "40000",
                },
                {
                    "stop_key": "s-bos",
                    "city_code": "BOS",
                    "country_code": "US",
                    "timezone": "America/New_York",
                    "nights": 2,
                    "estimated_minor": "30000",
                },
            ],
            "transits": [
                {
                    "transit_key": "tr-nyc-bos",
                    "from_stop_key": "s-nyc",
                    "to_stop_key": "s-bos",
                    "status": "SPECIFIED",
                    "options": [acela_option],
                    "selected_option_id": "opt-acela",
                    "estimated_minor": "30000",
                    "estimated_duration_minutes": 210,
                }
            ],
            "day_budget_contexts": [
                [1, "s-nyc"],
                [2, "s-nyc"],
                [3, "s-bos"],
                [4, "s-bos"],
                [5, "s-bos"],
            ],
        },
        expected_statuses=(201,),
    )

    fin_ack = await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="trip.finalize_route",
        entity_id=trip_id,
        base_version=1,
        payload={
            "candidate_route_id": route_id,
            "plan_id": plan_id,
            "budget_id": budget_id,
            "expected_versions": {"candidate_route_version": 1},
        },
        expected_statuses=(200,),
    )
    plan_snap = next(
        e["snapshot"]
        for e in fin_ack.get("affected_entities", [])
        if e.get("entity_type") == "trip_plan"
    )
    transit_key = str(plan_snap["inter_leg_transits"][0]["transit_key"])

    await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="plan.transit.select_option",
        entity_id=plan_id,
        base_version=1,
        payload={
            "transit_key": transit_key,
            "options": [acela_option],
            "selected_option_id": "opt-acela",
            "departure_day": 1,
            "departure_minute_of_day": 90,
        },
        expected_statuses=(200,),
    )

    add_dt_cmd: dict[str, Any] = {
        "type": "AddDayTrip",
        "day_trip": {
            "day_trip_key": day_trip_key,
            "base_leg_key": "leg-s-nyc",
            "city_code": day_trip_city,
            "country_code": "US",
            "scheduled_day": 1,
            "return_minute_of_day": day_trip_return_minute,
            "place_ids": [],
            "estimated_minor": "4500",
            "notes": "DST boundary probe day-trip",
        },
    }
    prev_resp = await api_client.post(
        f"/api/v1/trips/{trip_id}/structure/preview",
        json={"command": add_dt_cmd},
        headers={
            "Authorization": f"Bearer {session.access_token}",
            "Content-Type": "application/json",
        },
    )
    if prev_resp.status_code != 200:
        raise RuntimeError(
            f"AddDayTrip preview failed ({prev_resp.status_code}): "
            f"{_extract_problem_detail(prev_resp)}"
        )
    struct_prev = prev_resp.json()
    apply_ack = await _post_sync_command(
        api_client,
        token=session.access_token,
        device_id=SEEDER_DEVICE_ID,
        command_type="plan.structure.apply",
        entity_id=plan_id,
        base_version=2,
        payload={
            "command": add_dt_cmd,
            "rule_set_version": struct_prev["rule_set_version"],
            "preview_input_hash": struct_prev["preview_input_hash"],
            "preview_token": struct_prev["preview_token"],
        },
        expected_statuses=(200,),
    )
    latest_plan = next(
        e["snapshot"]
        for e in apply_ack.get("affected_entities", [])
        if e.get("entity_type") == "trip_plan"
    )

    if materialize_start_date is not None:
        mat_ack = await _materialize_plan(
            api_client,
            token=session.access_token,
            device_id=SEEDER_DEVICE_ID,
            trip_id=trip_id,
            plan_id=plan_id,
            base_plan_revision=int(latest_plan["plan_revision"]),
            trip_start_date=materialize_start_date,
            resolutions=materialize_resolutions,
        )
        latest_plan = next(
            e["snapshot"]
            for e in mat_ack.get("affected_entities", [])
            if e.get("entity_type") == "trip_plan"
        )

    return {
        "title": title,
        "trip_id": trip_id,
        "plan_id": plan_id,
        "budget_id": budget_id,
        "route_id": route_id,
        "plan_revision": int(latest_plan["plan_revision"]),
        "leg_keys": [leg["leg_key"] for leg in latest_plan["legs"]],
        "transit_key": transit_key,
        "day_trip_key": day_trip_key,
        "materialized_event_ids": [ev["item_id"] for ev in latest_plan["materialized_events"]],
    }


async def verify_sync_and_snapshot_visibility(
    *,
    api_client: httpx.AsyncClient,
    token: str,
    expected_trip_ids: set[str],
    expected_plan_checks: Mapping[str, dict[str, set[str]]],
) -> dict[str, Any]:
    """Verify seeded fixtures appear in authenticated v2 sync changes and JCS-verified snapshot."""
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Paginate GET /api/v1/sync/changes?protocol_version=2 from v2:0:0.
    cursor = "v2:0:0"
    control_cursor = "0:0"
    all_changes: list[dict[str, Any]] = []
    while True:
        resp = await api_client.get(
            "/api/v1/sync/changes",
            params={
                "protocol_version": 2,
                "cursor": cursor,
                "control_cursor": control_cursor,
                "limit": 200,
            },
            headers=headers,
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"GET /api/v1/sync/changes failed ({resp.status_code}): "
                f"{_extract_problem_detail(resp)}"
            )
        page = resp.json()
        all_changes.extend(page.get("changes", []))
        cursor = str(page["next_cursor"])
        control_cursor = str(page["next_control_cursor"])
        if not page.get("has_more"):
            break

    latest_plan_change_by_id: dict[str, dict[str, Any]] = {}
    seen_trip_change_ids: set[str] = set()
    for ch in all_changes:
        if ch.get("entity_type") == "trip" and ch.get("change_type") == "UPSERT":
            seen_trip_change_ids.add(str(ch["entity_id"]))
        elif ch.get("entity_type") == "trip_plan" and ch.get("change_type") == "UPSERT":
            latest_plan_change_by_id[str(ch["entity_id"])] = dict(ch.get("payload") or {})

    missing_change_trips = expected_trip_ids - seen_trip_change_ids
    if missing_change_trips:
        raise RuntimeError(
            "Seeded fixture trips missing from /api/v1/sync/changes: "
            f"{sorted(missing_change_trips)}"
        )

    # 2. Fetch GET /api/v1/sync/snapshot?protocol_version=2 and verify JCS SHA-256 checksum.
    snap_resp = await api_client.get(
        "/api/v1/sync/snapshot",
        params={"protocol_version": 2},
        headers=headers,
    )
    if snap_resp.status_code != 200:
        raise RuntimeError(
            f"GET /api/v1/sync/snapshot failed ({snap_resp.status_code}): "
            f"{_extract_problem_detail(snap_resp)}"
        )
    snap = snap_resp.json()
    recomputed_checksum = compute_snapshot_checksum_v2(
        snapshot_cursor=str(snap["snapshot_cursor"]),
        authorized_scopes=list(snap.get("authorized_scopes", [])),
        items=list(snap.get("items", [])),
        tombstones=list(snap.get("tombstones", [])),
        candidate_routes=list(snap.get("candidate_routes", [])),
        candidate_route_tombstones=list(snap.get("candidate_route_tombstones", [])),
        trip_plans=list(snap.get("trip_plans", [])),
        trip_budgets=list(snap.get("trip_budgets", [])),
        places=list(snap.get("places", [])),
        wishlist_items=list(snap.get("wishlist_items", [])),
        wishlist_item_tombstones=list(snap.get("wishlist_item_tombstones", [])),
    )
    if recomputed_checksum != snap.get("checksum_sha256"):
        raise RuntimeError(
            f"v2 snapshot JCS checksum mismatch: server={snap.get('checksum_sha256')!r}, "
            f"recomputed={recomputed_checksum!r}."
        )

    snap_trip_ids = {str(t["id"]) for t in snap.get("items", [])}
    missing_snap_trips = expected_trip_ids - snap_trip_ids
    if missing_snap_trips:
        raise RuntimeError(
            f"Seeded fixture trips missing from /api/v1/sync/snapshot: {sorted(missing_snap_trips)}"
        )

    snap_plans_by_id = {str(p["id"]): p for p in snap.get("trip_plans", [])}
    for plan_id, checks in expected_plan_checks.items():
        if plan_id not in latest_plan_change_by_id:
            raise RuntimeError(f"Seeded trip_plan {plan_id} missing from /api/v1/sync/changes.")
        if plan_id not in snap_plans_by_id:
            raise RuntimeError(f"Seeded trip_plan {plan_id} missing from /api/v1/sync/snapshot.")

        for source_label, plan_dto in (
            ("sync_changes", latest_plan_change_by_id[plan_id]),
            ("sync_snapshot", snap_plans_by_id[plan_id]),
        ):
            bk_ids = {str(b["booking_id"]) for b in plan_dto.get("bookings", [])}
            item_ids = {str(i["item_id"]) for i in plan_dto.get("schedule_items", [])}
            mat_ids = {str(m["item_id"]) for m in plan_dto.get("materialized_events", [])}
            if not checks["bookings"].issubset(bk_ids):
                raise RuntimeError(
                    f"Plan {plan_id} missing expected bookings in {source_label}: "
                    f"expected={sorted(checks['bookings'])}, found={sorted(bk_ids)}"
                )
            if not checks["schedule_items"].issubset(item_ids):
                raise RuntimeError(
                    f"Plan {plan_id} missing expected schedule_items in {source_label}: "
                    f"expected={sorted(checks['schedule_items'])}, found={sorted(item_ids)}"
                )
            if not checks["materialized_events"].issubset(mat_ids):
                raise RuntimeError(
                    f"Plan {plan_id} missing expected materialized_events in {source_label}: "
                    f"expected={sorted(checks['materialized_events'])}, found={sorted(mat_ids)}"
                )

    return {
        "sync_changes_total": len(all_changes),
        "sync_changes_next_cursor": cursor,
        "snapshot_cursor": str(snap["snapshot_cursor"]),
        "snapshot_checksum_sha256": recomputed_checksum,
        "snapshot_checksum_verified": True,
        "snapshot_active_trip_count": len(snap.get("items", [])),
        "snapshot_plan_count": len(snap.get("trip_plans", [])),
    }


def _build_http_clients(
    config: FixtureConfig,
    *,
    api_transport: httpx.AsyncBaseTransport | None = None,
    auth_transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[httpx.AsyncClient, httpx.AsyncClient]:
    api_client = httpx.AsyncClient(
        base_url=config.api_url,
        transport=api_transport,
        timeout=httpx.Timeout(30.0),
    )
    auth_client = httpx.AsyncClient(
        base_url=config.auth_url,
        transport=auth_transport,
        timeout=httpx.Timeout(30.0),
    )
    return api_client, auth_client


def build_validated_config(
    *,
    api_url: str = DEFAULT_API_URL,
    auth_url: str = DEFAULT_AUTH_URL,
    migrator_db_url: str = DEFAULT_MIGRATOR_DB_URL,
    email: str = DEFAULT_EMAIL,
    password: str = DEFAULT_SYNTHETIC_PASS,
    publishable_key: str = DEFAULT_PUBLISHABLE_KEY,
    manifest_path: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> FixtureConfig:
    """Validate every URL and DB target before returning a FixtureConfig."""
    return FixtureConfig(
        api_url=validate_loopback_http_url(api_url, label="API"),
        auth_url=validate_loopback_http_url(auth_url, label="Auth Stub"),
        migrator_db_url=validate_migrator_database_url(migrator_db_url, env=env),
        email=email.strip().lower(),
        password=password,
        publishable_key=publishable_key.strip(),
        manifest_path=manifest_path,
    )


async def seed_fixtures(
    config: FixtureConfig,
    *,
    api_transport: httpx.AsyncBaseTransport | None = None,
    auth_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Deterministically seed all 5 R1.1-B7-B fixtures and verify sync/snapshot visibility."""
    engine = create_async_db_engine(
        config.migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=5.0,
    )
    api_client, auth_client = _build_http_clients(
        config, api_transport=api_transport, auth_transport=auth_transport
    )
    try:
        db_info = await verify_live_database_target(engine)
        api_db_binding = await verify_api_bound_to_verified_database(
            engine=engine,
            api_client=api_client,
            auth_client=auth_client,
            publishable_key=config.publishable_key,
        )
        session = await authenticate_and_bootstrap(
            auth_client=auth_client,
            api_client=api_client,
            email=config.email,
            password=config.password,
            publishable_key=config.publishable_key,
            device_id=SEEDER_DEVICE_ID,
            device_label=SEEDER_DEVICE_LABEL,
        )

        # Replace prior active [B7-FIX-*] trips via supported trip.delete; unrelated trips stay.
        replaced_trip_ids = await _soft_delete_fixture_trips(
            api_client, session=session, device_id=SEEDER_DEVICE_ID
        )

        cat3_refin = await _seed_tokyo_osaka_hardbooking_fixture(
            api_client=api_client,
            engine=engine,
            session=session,
            title=FIXTURE_TITLES["cat3_refinalize"],
            booking_id="bk-osaka-hotel",
            booking_title="Osaka Namba Hotel (HardBooking)",
            osaka_item_id="hb-item-osaka-kaiseki",
            osaka_item_title="Osaka Kaiseki Reservation (Standalone Fixed)",
            tokyo_item_id="hb-item-tyo-arrival",
            tokyo_item_title="Haneda Arrival Flight (Fixed Instant)",
            include_kyoto_replacement_route=True,
        )

        cat3_struct = await _seed_tokyo_kyoto_osaka_structural_fixture(
            api_client=api_client,
            engine=engine,
            session=session,
        )

        cat4_struct = await _seed_cat4_structural_conflict_fixture(
            api_client=api_client,
            session=session,
        )

        cat4_mat = await _seed_us_dst_trip(
            api_client=api_client,
            session=session,
            title=FIXTURE_TITLES["cat4_materialization"],
            day_trip_key="dt-brooklyn",
            day_trip_city="BKN",
            day_trip_return_minute=150,
            materialize_start_date=None,
        )

        dst_ref = await _seed_us_dst_trip(
            api_client=api_client,
            session=session,
            title=FIXTURE_TITLES["dst_reference"],
            day_trip_key="dt-hoboken",
            day_trip_city="HBK",
            day_trip_return_minute=90,
            materialize_start_date="2026-11-01",
            materialize_resolutions={
                "transit:ilt-tr-nyc-bos": {
                    "ambiguous_policy": "LATER",
                    "nonexistent_policy": "REJECT",
                },
                "day_trip:dt-hoboken": {
                    "ambiguous_policy": "EARLIER",
                    "nonexistent_policy": "REJECT",
                },
            },
        )

        fixtures = {
            "cat3_refinalize": cat3_refin,
            "cat3_structural": cat3_struct,
            "cat4_structural": cat4_struct,
            "cat4_materialization": cat4_mat,
            "dst_reference": dst_ref,
        }
        expected_trip_ids = {str(item["trip_id"]) for item in fixtures.values()}
        expected_plan_checks: dict[str, dict[str, set[str]]] = {
            str(cat3_refin["plan_id"]): {
                "bookings": {"bk-osaka-hotel"},
                "schedule_items": {"hb-item-osaka-kaiseki", "hb-item-tyo-arrival"},
                "materialized_events": {
                    "hb-item-osaka-kaiseki",
                    "hb-item-tyo-arrival",
                    f"transit:{cat3_refin['transit_key']}",
                },
            },
            str(cat3_struct["plan_id"]): {
                "bookings": {"bk-struct-osaka-hotel"},
                "schedule_items": {"hb-struct-osaka-dinner", "hb-struct-tyo-flight"},
                "materialized_events": {
                    "hb-struct-osaka-dinner",
                    "hb-struct-tyo-flight",
                    *(f"transit:{tk}" for tk in cat3_struct["transit_keys"]),
                },
            },
            str(cat4_struct["plan_id"]): {
                "bookings": set(),
                "schedule_items": set(),
                "materialized_events": set(),
            },
            str(cat4_mat["plan_id"]): {
                "bookings": set(),
                "schedule_items": set(),
                "materialized_events": set(),
            },
            str(dst_ref["plan_id"]): {
                "bookings": set(),
                "schedule_items": set(),
                "materialized_events": {
                    f"transit:{dst_ref['transit_key']}",
                    "day_trip:dt-hoboken",
                },
            },
        }
        sync_verification = await verify_sync_and_snapshot_visibility(
            api_client=api_client,
            token=session.access_token,
            expected_trip_ids=expected_trip_ids,
            expected_plan_checks=expected_plan_checks,
        )

        summary: dict[str, Any] = {
            "action": "seed",
            "executed_at_utc": _now_iso(),
            "database": db_info,
            "api_db_binding": api_db_binding,
            "account": {
                "account_id": session.account_id,
                "email": session.email,
                "seeder_session_id": session.session_id,
            },
            "replaced_previous_fixture_trip_ids": replaced_trip_ids,
            "fixtures": fixtures,
            "sync_verification": sync_verification,
        }
        if config.manifest_path is not None:
            config.manifest_path.parent.mkdir(parents=True, exist_ok=True)
            config.manifest_path.write_text(
                json.dumps(summary, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
        return summary
    finally:
        await api_client.aclose()
        await auth_client.aclose()
        await engine.dispose()


async def inspect_fixtures(
    config: FixtureConfig,
    *,
    api_transport: httpx.AsyncBaseTransport | None = None,
    auth_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Inspect active `[B7-FIX-*]` fixtures via authenticated API and verified v2 snapshot."""
    engine = create_async_db_engine(
        config.migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=5.0,
    )
    api_client, auth_client = _build_http_clients(
        config, api_transport=api_transport, auth_transport=auth_transport
    )
    try:
        db_info = await verify_live_database_target(engine)
        api_db_binding = await verify_api_bound_to_verified_database(
            engine=engine,
            api_client=api_client,
            auth_client=auth_client,
            publishable_key=config.publishable_key,
        )
        session = await authenticate_and_bootstrap(
            auth_client=auth_client,
            api_client=api_client,
            email=config.email,
            password=config.password,
            publishable_key=config.publishable_key,
            device_id=SEEDER_DEVICE_ID,
            device_label=SEEDER_DEVICE_LABEL,
        )
        headers = {"Authorization": f"Bearer {session.access_token}"}
        active_trips = await _list_all_active_trips(api_client, token=session.access_token)
        fixture_trips = [
            t for t in active_trips if str(t.get("title", "")).startswith(FIXTURE_TITLE_PREFIX)
        ]

        snap_resp = await api_client.get(
            "/api/v1/sync/snapshot",
            params={"protocol_version": 2},
            headers=headers,
        )
        if snap_resp.status_code != 200:
            raise RuntimeError(
                f"GET /api/v1/sync/snapshot failed ({snap_resp.status_code}): "
                f"{_extract_problem_detail(snap_resp)}"
            )
        snap = snap_resp.json()
        recomputed = compute_snapshot_checksum_v2(
            snapshot_cursor=str(snap["snapshot_cursor"]),
            authorized_scopes=list(snap.get("authorized_scopes", [])),
            items=list(snap.get("items", [])),
            tombstones=list(snap.get("tombstones", [])),
            candidate_routes=list(snap.get("candidate_routes", [])),
            candidate_route_tombstones=list(snap.get("candidate_route_tombstones", [])),
            trip_plans=list(snap.get("trip_plans", [])),
            trip_budgets=list(snap.get("trip_budgets", [])),
            places=list(snap.get("places", [])),
            wishlist_items=list(snap.get("wishlist_items", [])),
            wishlist_item_tombstones=list(snap.get("wishlist_item_tombstones", [])),
        )
        snap_plans_by_trip = {str(p["trip_id"]): p for p in snap.get("trip_plans", [])}
        snap_routes_by_trip: dict[str, list[dict[str, Any]]] = {}
        for rt in snap.get("candidate_routes", []):
            snap_routes_by_trip.setdefault(str(rt["trip_id"]), []).append(rt)

        inspected: list[dict[str, Any]] = []
        for trip in sorted(fixture_trips, key=lambda t: str(t.get("title", ""))):
            tid = str(trip["id"])
            plan = snap_plans_by_trip.get(tid)
            inspected.append(
                {
                    "trip_id": tid,
                    "title": str(trip["title"]),
                    "status": str(trip["status"]),
                    "version": int(trip["version"]),
                    "base_currency": str(trip["base_currency"]),
                    "candidate_routes": [
                        {
                            "route_id": str(r["id"]),
                            "title": str(r["title"]),
                            "version": int(r["version"]),
                            "is_anchor": bool(r.get("is_anchor", False)),
                        }
                        for r in snap_routes_by_trip.get(tid, [])
                    ],
                    "plan": (
                        {
                            "plan_id": str(plan["id"]),
                            "plan_revision": int(plan["plan_revision"]),
                            "legs": [
                                {
                                    "leg_key": str(lg["leg_key"]),
                                    "city_code": str(lg["city_code"]),
                                    "start_day": int(lg["start_day"]),
                                    "end_day": int(lg["end_day"]),
                                }
                                for lg in plan.get("legs", [])
                            ],
                            "day_trips": [
                                {
                                    "day_trip_key": str(dt["day_trip_key"]),
                                    "city_code": str(dt["city_code"]),
                                    "scheduled_day": dt.get("scheduled_day"),
                                    "return_minute_of_day": dt.get("return_minute_of_day"),
                                }
                                for dt in plan.get("day_trips", [])
                            ],
                            "bookings": [
                                {
                                    "booking_id": str(b["booking_id"]),
                                    "target_id": str(b["target_id"]),
                                    "status": str(b["status"]),
                                }
                                for b in plan.get("bookings", [])
                            ],
                            "schedule_items": [
                                {
                                    "item_id": str(it["item_id"]),
                                    "leg_id": it.get("leg_id"),
                                    "fixity": str(it["fixity"]),
                                    "status": str(it["status"]),
                                    "booking_id": it.get("booking_id"),
                                }
                                for it in plan.get("schedule_items", [])
                            ],
                            "needs_review": [
                                {
                                    "entry_key": str(nr["entry_key"]),
                                    "source_kind": str(nr["source_kind"]),
                                    "source_id": str(nr["source_id"]),
                                    "resolution_status": str(nr["resolution_status"]),
                                }
                                for nr in plan.get("needs_review", [])
                            ],
                            "materialized_events": [
                                {
                                    "item_id": str(ev["item_id"]),
                                    "time_basis": str(ev["time_basis"]),
                                    "local_date": str(ev["local_date"]),
                                    "local_time": ev.get("local_time"),
                                    "utc_instant": ev.get("utc_instant"),
                                    "fold": ev.get("fold"),
                                    "disambiguation": ev.get("disambiguation"),
                                    "nonexistent_policy": ev.get("nonexistent_policy"),
                                }
                                for ev in plan.get("materialized_events", [])
                            ],
                        }
                        if plan is not None
                        else None
                    ),
                }
            )

        return {
            "action": "inspect",
            "executed_at_utc": _now_iso(),
            "database": db_info,
            "api_db_binding": api_db_binding,
            "account": {
                "account_id": session.account_id,
                "email": session.email,
            },
            "fixture_count": len(inspected),
            "non_fixture_active_trip_count": len(active_trips) - len(fixture_trips),
            "snapshot_cursor": str(snap["snapshot_cursor"]),
            "snapshot_checksum_verified": recomputed == snap.get("checksum_sha256"),
            "fixtures": inspected,
        }
    finally:
        await api_client.aclose()
        await auth_client.aclose()
        await engine.dispose()


async def commit_competing_edits(
    config: FixtureConfig,
    *,
    target: Literal["both", "cat4a", "cat4b"] = "both",
    api_transport: httpx.AsyncBaseTransport | None = None,
    auth_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Commit competing structural edits from `host-second-device` on Category 4 fixture trips."""
    engine = create_async_db_engine(
        config.migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=5.0,
    )
    api_client, auth_client = _build_http_clients(
        config, api_transport=api_transport, auth_transport=auth_transport
    )
    try:
        db_info = await verify_live_database_target(engine)
        api_db_binding = await verify_api_bound_to_verified_database(
            engine=engine,
            api_client=api_client,
            auth_client=auth_client,
            publishable_key=config.publishable_key,
        )
        session = await authenticate_and_bootstrap(
            auth_client=auth_client,
            api_client=api_client,
            email=config.email,
            password=config.password,
            publishable_key=config.publishable_key,
            device_id=COMPETE_DEVICE_ID,
            device_label=COMPETE_DEVICE_LABEL,
        )
        headers = {
            "Authorization": f"Bearer {session.access_token}",
            "Content-Type": "application/json",
        }
        active_trips = await _list_all_active_trips(api_client, token=session.access_token)
        by_title = {str(t["title"]): t for t in active_trips}

        targets_to_run: list[tuple[str, str, str, str, str, int, int]] = []
        if target in {"both", "cat4a"}:
            targets_to_run.append(
                (
                    "cat4_structural",
                    FIXTURE_TITLES["cat4_structural"],
                    "leg-s-dad",
                    "HUE",
                    "VN",
                    4,
                    1080,
                )
            )
        if target in {"both", "cat4b"}:
            targets_to_run.append(
                (
                    "cat4_materialization",
                    FIXTURE_TITLES["cat4_materialization"],
                    "leg-s-bos",
                    "CAM",
                    "US",
                    4,
                    1020,
                )
            )

        updates: dict[str, Any] = {}
        for key, title, base_leg_key, city_code, country_code, sched_day, ret_min in targets_to_run:
            trip = by_title.get(title)
            if trip is None:
                raise RuntimeError(
                    f"Fixture trip {title!r} not found; run `b7_fixtures.py seed` first."
                )
            tid = str(trip["id"])
            plan_resp = await api_client.get(f"/api/v1/trips/{tid}/plan", headers=headers)
            if plan_resp.status_code != 200:
                raise RuntimeError(
                    f"GET /api/v1/trips/{tid}/plan failed ({plan_resp.status_code}): "
                    f"{_extract_problem_detail(plan_resp)}"
                )
            plan = plan_resp.json()
            plan_id = str(plan["id"])
            before_rev = int(plan["plan_revision"])
            existing_dt_keys = {str(d["day_trip_key"]) for d in plan.get("day_trips", [])}
            seq = 1
            while f"dt-host-{city_code.lower()}-{seq}" in existing_dt_keys:
                seq += 1
            dt_key = f"dt-host-{city_code.lower()}-{seq}"

            cmd: dict[str, Any] = {
                "type": "AddDayTrip",
                "day_trip": {
                    "day_trip_key": dt_key,
                    "base_leg_key": base_leg_key,
                    "city_code": city_code,
                    "country_code": country_code,
                    "scheduled_day": sched_day,
                    "return_minute_of_day": ret_min,
                    "place_ids": [],
                    "estimated_minor": None,
                    "notes": "Host competing edit for Category 4 409 REPREVIEW_REQUIRED",
                },
            }
            prev_resp = await api_client.post(
                f"/api/v1/trips/{tid}/structure/preview",
                json={"command": cmd},
                headers=headers,
            )
            if prev_resp.status_code != 200:
                raise RuntimeError(
                    f"Competing preview failed on {tid} ({prev_resp.status_code}): "
                    f"{_extract_problem_detail(prev_resp)}"
                )
            prev = prev_resp.json()
            apply_ack = await _post_sync_command(
                api_client,
                token=session.access_token,
                device_id=COMPETE_DEVICE_ID,
                command_type="plan.structure.apply",
                entity_id=plan_id,
                base_version=before_rev,
                payload={
                    "command": cmd,
                    "rule_set_version": prev["rule_set_version"],
                    "preview_input_hash": prev["preview_input_hash"],
                    "preview_token": prev["preview_token"],
                },
                expected_statuses=(200,),
            )
            after_rev = int(apply_ack["version"])
            updates[key] = {
                "title": title,
                "trip_id": tid,
                "plan_id": plan_id,
                "added_day_trip_key": dt_key,
                "plan_revision_before": before_rev,
                "plan_revision_after": after_rev,
            }

        return {
            "action": "compete",
            "executed_at_utc": _now_iso(),
            "database": db_info,
            "api_db_binding": api_db_binding,
            "device_id": COMPETE_DEVICE_ID,
            "updates": updates,
        }
    finally:
        await api_client.aclose()
        await auth_client.aclose()
        await engine.dispose()


async def cleanup_fixtures(
    config: FixtureConfig,
    *,
    hard_delete: bool = False,
    api_transport: httpx.AsyncBaseTransport | None = None,
    auth_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Remove strictly `[B7-FIX-*]` fixture trips owned by the fixture account."""
    engine = create_async_db_engine(
        config.migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=5.0,
    )
    api_client, auth_client = _build_http_clients(
        config, api_transport=api_transport, auth_transport=auth_transport
    )
    try:
        db_info = await verify_live_database_target(engine)
        api_db_binding = await verify_api_bound_to_verified_database(
            engine=engine,
            api_client=api_client,
            auth_client=auth_client,
            publishable_key=config.publishable_key,
        )
        session = await authenticate_and_bootstrap(
            auth_client=auth_client,
            api_client=api_client,
            email=config.email,
            password=config.password,
            publishable_key=config.publishable_key,
            device_id=SEEDER_DEVICE_ID,
            device_label=SEEDER_DEVICE_LABEL,
        )
        soft_deleted_ids = await _soft_delete_fixture_trips(
            api_client, session=session, device_id=SEEDER_DEVICE_ID
        )
        hard_deleted_ids: list[str] = []
        if hard_delete:
            hard_deleted_ids = await _hard_delete_fixture_rows_strictly(
                engine, account_id=session.account_id
            )

        manifest_removed = False
        if config.manifest_path is not None and config.manifest_path.is_file():
            config.manifest_path.unlink()
            manifest_removed = True

        return {
            "action": "cleanup",
            "executed_at_utc": _now_iso(),
            "database": db_info,
            "api_db_binding": api_db_binding,
            "account_id": session.account_id,
            "soft_deleted_fixture_trip_ids": soft_deleted_ids,
            "hard_deleted_fixture_trip_ids": hard_deleted_ids,
            "manifest_removed": manifest_removed,
        }
    finally:
        await api_client.aclose()
        await auth_client.aclose()
        await engine.dispose()


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Reproducible test-only fixture helper for R1.1-B7-B physical Android verification "
            "(strictly targets isolated local travel_partner_test at schema 20261209_0007)."
        )
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--api-url", default=DEFAULT_API_URL, help="Loopback FastAPI base URL.")
    common.add_argument(
        "--auth-url", default=DEFAULT_AUTH_URL, help="Loopback dev GoTrue stub URL."
    )
    common.add_argument(
        "--migrator-db-url",
        default=os.environ.get("TP_DB_MIGRATOR_URL", DEFAULT_MIGRATOR_DB_URL),
        help="Loopback tp_migrator URL targeting isolated travel_partner_test only.",
    )
    common.add_argument("--email", default=DEFAULT_EMAIL, help="Synthetic disposable email.")
    common.add_argument(
        "--password",
        default=os.environ.get("TP_B7_FIXTURE_PASSWORD", DEFAULT_SYNTHETIC_PASS),
        help="Synthetic disposable password for local GoTrue stub.",
    )
    common.add_argument(
        "--publishable-key",
        default=DEFAULT_PUBLISHABLE_KEY,
        help="Local GoTrue stub publishable apikey header value.",
    )
    common.add_argument(
        "--manifest",
        default=None,
        help="Optional path to write/remove sanitized fixture ID manifest JSON (e.g. .local/...).",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("seed", parents=[common], help="Seed all 5 B7-B fixtures cleanly.")
    subparsers.add_parser("inspect", parents=[common], help="Inspect active B7-B fixtures.")

    compete_parser = subparsers.add_parser(
        "compete",
        parents=[common],
        help="Commit competing host-second-device edits on Category 4 conflict trips.",
    )
    compete_parser.add_argument(
        "--target",
        choices=("both", "cat4a", "cat4b"),
        default="both",
        help="Which Category 4 trip(s) receive a competing structural edit.",
    )

    cleanup_parser = subparsers.add_parser(
        "cleanup",
        parents=[common],
        help="Soft-delete strictly [B7-FIX-*] fixture trips (preserving unrelated records).",
    )
    cleanup_parser.add_argument(
        "--hard-delete",
        action="store_true",
        help="Also delete strictly [B7-FIX-*] rows for this account from travel_partner_test.",
    )
    return parser


def _run_async(coro: Any) -> Any:
    if sys.platform == "win32":
        return asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(coro)


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    config = build_validated_config(
        api_url=args.api_url,
        auth_url=args.auth_url,
        migrator_db_url=args.migrator_db_url,
        email=args.email,
        password=args.password,
        publishable_key=args.publishable_key,
        manifest_path=Path(args.manifest) if args.manifest else None,
    )
    if args.command == "seed":
        result = _run_async(seed_fixtures(config))
    elif args.command == "inspect":
        result = _run_async(inspect_fixtures(config))
    elif args.command == "compete":
        result = _run_async(commit_competing_edits(config, target=args.target))
    elif args.command == "cleanup":
        result = _run_async(cleanup_fixtures(config, hard_delete=bool(args.hard_delete)))
    else:
        raise ValueError(f"Unsupported command: {args.command!r}")

    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
