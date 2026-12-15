from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, ProgrammingError

from tests.integration.test_trips_and_sync_db import (
    _bootstrap_user,
    _MutableClock,
    _run_alembic,
    _running_ec_jwks,
    _sign_es256,
)
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AuthAlgorithm, load_app_settings
from travel_partner.modules.sync.domain.entities import (
    compute_snapshot_checksum,
    compute_snapshot_checksum_v2,
)
from travel_partner.platform.database import create_async_db_engine

pytestmark = pytest.mark.integration

_ALL_15_R1_1_TABLES: tuple[str, ...] = (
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

_APPEND_ONLY_R1_1_TABLES: tuple[str, ...] = (
    "fx_rate_snapshots",
    "forecast_revision_snapshots",
)


async def _cleanup_all_tables(migrator_db_url: str) -> None:
    mig_engine = create_async_db_engine(
        migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    try:
        async with mig_engine.begin() as conn:
            for b3_tbl in ("tzdb_audit_checkpoints", "job_records", "outbox_messages"):
                exists = await conn.scalar(text(f"SELECT to_regclass('public.{b3_tbl}')"))
                if exists is not None:
                    await conn.execute(text(f"DELETE FROM public.{b3_tbl}"))  # noqa: S608
            for b2_tbl in (
                "budget_booking_commitments",
                "checklist_items",
                "trip_lodgings",
                "schedule_items",
                "bookings",
            ):
                exists = await conn.scalar(text(f"SELECT to_regclass('public.{b2_tbl}')"))
                if exists is not None:
                    await conn.execute(text(f"DELETE FROM public.{b2_tbl}"))  # noqa: S608
            for b4_tbl in ("trip_wishlist_items", "places", "map_provider_cache"):
                exists = await conn.scalar(text(f"SELECT to_regclass('public.{b4_tbl}')"))
                if exists is not None:
                    await conn.execute(text(f"DELETE FROM public.{b4_tbl}"))  # noqa: S608
            for tbl in _ALL_15_R1_1_TABLES:
                await conn.execute(text(f"DELETE FROM public.{tbl}"))  # noqa: S608
            await conn.execute(text("DELETE FROM public.sync_changes"))
            await conn.execute(text("DELETE FROM public.entitlement_events"))
            await conn.execute(text("DELETE FROM public.trip_memberships"))
            await conn.execute(text("DELETE FROM public.trips"))
            await conn.execute(text("DELETE FROM public.account_sessions"))
            await conn.execute(text("DELETE FROM public.accounts"))
            await conn.execute(text("DELETE FROM public.audit_events"))
            await conn.execute(text("DELETE FROM public.idempotency_records"))
            await conn.execute(
                text(
                    "UPDATE public.sync_watermarks "
                    "SET min_retained_xid = '0'::xid8, min_retained_seq = 0, updated_at = NOW() "
                    "WHERE id = 1"
                )
            )
    finally:
        await mig_engine.dispose()


async def _post_cmd(
    client: httpx.AsyncClient,
    token: str,
    *,
    op_id: str,
    command_type: str,
    entity_id: UUID,
    now: datetime,
    payload: dict[str, Any],
    base_version: int | None = None,
    protocol_version: int = 2,
) -> httpx.Response:
    body: dict[str, Any] = {
        "operation_id": op_id,
        "device_id": "pg-r1-1-device",
        "sync_protocol_version": protocol_version,
        "command_type": command_type,
        "entity_id": str(entity_id),
        "client_created_at": now.isoformat(),
        "payload": payload,
    }
    if base_version is not None:
        body["base_version"] = base_version
    return await client.post(
        "/api/v1/sync/commands",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
    )


async def test_migration_0005_reversibility_twice_and_zero_alembic_diff(
    migrator_db_url: str,
) -> None:
    """Migration 0005 MUST survive 2x upgrade->downgrade->upgrade with zero alembic check diff."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    for _ in range(2):
        down = _run_alembic(migrator_db_url, "downgrade", "20261204_0004")
        assert down.returncode == 0, down.stderr
        up = _run_alembic(migrator_db_url, "upgrade", "head")
        assert up.returncode == 0, up.stderr

    chk = _run_alembic(migrator_db_url, "check")
    assert chk.returncode == 0, f"Unexpected autogenerate diff: {chk.stdout}\n{chk.stderr}"

    mig_engine = create_async_db_engine(
        migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    try:
        async with mig_engine.connect() as conn:
            for tbl in _ALL_15_R1_1_TABLES:
                row = (
                    await conn.execute(
                        text(
                            "SELECT relrowsecurity, pg_get_userbyid(c.relowner), "
                            "has_table_privilege('tp_app', c.oid, 'SELECT'), "
                            "has_table_privilege('tp_app', c.oid, 'INSERT'), "
                            "has_table_privilege('tp_app', c.oid, 'UPDATE'), "
                            "has_table_privilege('tp_app', c.oid, 'DELETE') "
                            "FROM pg_class c "
                            "JOIN pg_namespace n ON n.oid = c.relnamespace "
                            "WHERE n.nspname = 'public' AND c.relname = :t"
                        ),
                        {"t": tbl},
                    )
                ).one()
                rls_on, owner_name, can_sel, can_ins, can_upd, can_del = row
                assert rls_on is True, f"RLS not enabled on {tbl}"
                assert owner_name == "tp_migrator", f"Unexpected owner on {tbl}: {owner_name}"
                assert can_sel is True, f"tp_app missing SELECT on {tbl}"
                assert can_ins is True, f"tp_app missing INSERT on {tbl}"
                assert can_del is False, f"tp_app MUST NOT have DELETE on {tbl}"
                if tbl in _APPEND_ONLY_R1_1_TABLES:
                    assert can_upd is False, f"tp_app MUST NOT have UPDATE on append-only {tbl}"
                else:
                    assert can_upd is True, f"tp_app missing UPDATE on {tbl}"
    finally:
        await mig_engine.dispose()


async def test_r1_1_postgres_rls_isolation_privilege_hardening_and_db_constraints(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """Verify tp_app 2-account RLS isolation, DELETE/UPDATE denial, and DB CHECK constraints."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_all_tables(migrator_db_url)

    now = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)

    try:
        with _running_ec_jwks() as (jwks_server, ec_priv):
            settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks_server.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
            )
            app = create_app(settings, clock=clock)
            alpha_tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-rls-alpha",
                session_id="sess-pg-rls-alpha",
                iat=now,
                exp=now + timedelta(hours=1),
            )
            beta_tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-rls-beta",
                session_id="sess-pg-rls-beta",
                iat=now,
                exp=now + timedelta(hours=1),
            )
            alpha_trip_id = uuid4()
            alpha_route_id = uuid4()
            alpha_plan_id = uuid4()
            alpha_budget_id = uuid4()
            beta_trip_id = uuid4()

            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                alpha_acct_id, _ = await _bootstrap_user(
                    client,
                    token=alpha_tok,
                    device_id="dev-alpha",
                    display_name="Alpha",
                    preferred_currency="VND",
                )
                beta_acct_id, _ = await _bootstrap_user(
                    client,
                    token=beta_tok,
                    device_id="dev-beta",
                    display_name="Beta",
                    preferred_currency="USD",
                )
                assert alpha_acct_id != beta_acct_id

                # Alpha creates Trip + full CandidateRoute + finalizes into Plan & Budget.
                assert (
                    await _post_cmd(
                        client,
                        alpha_tok,
                        op_id="rls-a-trip",
                        command_type="trip.create",
                        entity_id=alpha_trip_id,
                        now=now,
                        payload={"title": "Alpha Private Trip", "destination_summary": "Hanoi"},
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        alpha_tok,
                        op_id="rls-a-route",
                        command_type="route.create",
                        entity_id=alpha_route_id,
                        now=now,
                        payload={
                            "trip_id": str(alpha_trip_id),
                            "title": "Alpha Route",
                            "total_days": 5,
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
                                    "stop_key": "s1",
                                    "city_code": "HAN",
                                    "country_code": "VN",
                                    "timezone": "Asia/Ho_Chi_Minh",
                                    "nights": 2,
                                    "estimated_minor": "2000000",
                                },
                                {
                                    "stop_key": "s2",
                                    "city_code": "HUE",
                                    "country_code": "VN",
                                    "timezone": "Asia/Ho_Chi_Minh",
                                    "nights": 2,
                                    "estimated_minor": "1800000",
                                },
                            ],
                            "transits": [
                                {
                                    "transit_key": "t1",
                                    "from_stop_key": "s1",
                                    "to_stop_key": "s2",
                                    "status": "SPECIFIED",
                                    "estimated_minor": "900000",
                                    "estimated_duration_minutes": 90,
                                }
                            ],
                            "day_trips": [
                                {
                                    "day_trip_key": "dt1",
                                    "base_stop_key": "s1",
                                    "city_code": "NINHBINH",
                                    "country_code": "VN",
                                    "estimated_minor": "500000",
                                }
                            ],
                            "day_budget_contexts": [
                                [1, "s1"],
                                [2, "s1"],
                                [3, "s1"],
                                [4, "s2"],
                                [5, "s2"],
                            ],
                            "cost_lines": [
                                {
                                    "line_key": "cl-1",
                                    "level": "DESTINATION_MAIN_STOP",
                                    "source_ref_id": "s1",
                                    "category": "LODGING",
                                    "unit_basis": "GROUP_FLAT",
                                    "unit_amount_minor": "2000000",
                                    "unit_currency": "VND",
                                    "fx_snapshot": {
                                        "snapshot_key": "fx-vnd-id",
                                        "base_currency": "VND",
                                        "quote_currency": "VND",
                                        "rate": "1",
                                        "source_type": "PROVIDER_REFERENCE",
                                        "source_ref": "identity",
                                        "observed_at_utc": now.isoformat(),
                                    },
                                }
                            ],
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        alpha_tok,
                        op_id="rls-a-fin",
                        command_type="trip.finalize_route",
                        entity_id=alpha_trip_id,
                        base_version=1,
                        now=now,
                        payload={
                            "candidate_route_id": str(alpha_route_id),
                            "plan_id": str(alpha_plan_id),
                            "budget_id": str(alpha_budget_id),
                        },
                    )
                ).status_code == 200

                # Beta creates own Trip.
                assert (
                    await _post_cmd(
                        client,
                        beta_tok,
                        op_id="rls-b-trip",
                        command_type="trip.create",
                        entity_id=beta_trip_id,
                        now=now,
                        payload={"title": "Beta Trip", "destination_summary": "Seoul"},
                    )
                ).status_code == 201

                # HTTP 404 concealment for Beta on all 4 Alpha R1.1 endpoints.
                for path in (
                    f"/api/v1/trips/{alpha_trip_id}/routes",
                    f"/api/v1/trips/{alpha_trip_id}/routes/comparison",
                    f"/api/v1/trips/{alpha_trip_id}/plan",
                    f"/api/v1/trips/{alpha_trip_id}/budget",
                ):
                    resp = await client.get(path, headers={"Authorization": f"Bearer {beta_tok}"})
                    assert resp.status_code == 404

        # Direct PostgreSQL tp_app verification: RLS isolation + DELETE/UPDATE privilege denial.
        app_engine = create_async_db_engine(
            app_db_url,
            pool_size=2,
            max_overflow=0,
            connect_timeout_seconds=3.0,
        )
        try:
            # 1. Under Beta's RLS context, 0 rows visible from Alpha across all 15 new tables.
            async with app_engine.begin() as conn:
                await conn.execute(
                    text("SELECT set_config('app.account_id', :acct, true)"),
                    {"acct": beta_acct_id},
                )
                for tbl in _ALL_15_R1_1_TABLES:
                    cnt = await conn.scalar(
                        text(f"SELECT count(*) FROM public.{tbl} WHERE trip_id = :tid"),  # noqa: S608
                        {"tid": alpha_trip_id},
                    )
                    assert cnt == 0, f"RLS leaked Alpha rows to Beta in {tbl}"

            # 2. Under Alpha's RLS context, rows ARE visible in populated tables,
            #    and DELETE is denied by PostgreSQL privileges on ALL 15 tables!
            for tbl in _ALL_15_R1_1_TABLES:
                with pytest.raises(ProgrammingError) as exc_del:
                    async with app_engine.begin() as conn:
                        await conn.execute(
                            text("SELECT set_config('app.account_id', :acct, true)"),
                            {"acct": alpha_acct_id},
                        )
                        await conn.execute(text(f"DELETE FROM public.{tbl}"))  # noqa: S608
                assert isinstance(exc_del.value.orig, psycopg.errors.InsufficientPrivilege)

            # 3. Append-only tables MUST reject UPDATE by tp_app with InsufficientPrivilege.
            for tbl in _APPEND_ONLY_R1_1_TABLES:
                with pytest.raises(ProgrammingError) as exc_upd:
                    async with app_engine.begin() as conn:
                        await conn.execute(
                            text("SELECT set_config('app.account_id', :acct, true)"),
                            {"acct": alpha_acct_id},
                        )
                        await conn.execute(
                            text(f"UPDATE public.{tbl} SET scope_id = scope_id")  # noqa: S608
                        )
                assert isinstance(exc_upd.value.orig, psycopg.errors.InsufficientPrivilege)
        finally:
            await app_engine.dispose()

        # 4. DB CHECK constraint enforces UNSET <-> initial_target_budget_minor IS NULL.
        mig_engine = create_async_db_engine(
            migrator_db_url,
            pool_size=1,
            max_overflow=0,
            connect_timeout_seconds=3.0,
        )
        try:
            with pytest.raises(IntegrityError) as exc_chk:
                async with mig_engine.begin() as conn:
                    await conn.execute(
                        text(
                            "UPDATE public.trip_budget_states "
                            "SET initial_target_budget_status = 'UNSET', "
                            "initial_target_budget_minor = 12345 "
                            "WHERE id = :bid"
                        ),
                        {"bid": alpha_budget_id},
                    )
            assert isinstance(exc_chk.value.orig, psycopg.errors.CheckViolation)
        finally:
            await mig_engine.dispose()
    finally:
        await _cleanup_all_tables(migrator_db_url)


async def test_r1_1_full_vertical_slice_e2e_on_real_postgres_17(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """Full R1.1-B2 vertical slice on real Postgres 17: Explore->Compare->Finalize->Budget->v2."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_all_tables(migrator_db_url)

    now = datetime(2026, 12, 7, 13, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    private_note_sentinel = "PG17_SECRET_ITINERARY_NOTE_8877"

    try:
        with _running_ec_jwks() as (jwks_server, ec_priv):
            settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks_server.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
            )
            app = create_app(settings, clock=clock)
            tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-e2e-user",
                session_id="sess-pg-e2e",
                iat=now,
                exp=now + timedelta(hours=2),
            )
            trip_id = uuid4()
            route_a_id = uuid4()
            route_b_id = uuid4()
            plan_id = uuid4()
            budget_id = uuid4()
            mirror_1_id = uuid4()
            mirror_2_id = uuid4()

            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                await _bootstrap_user(
                    client,
                    token=tok,
                    device_id="dev-pg-e2e",
                    display_name="PG Explorer",
                    preferred_currency="VND",
                )

                # 1. v1 trip.create -> capture real PostgreSQL xid8 bare v1 cursor.
                r_trip = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-trip-1",
                    command_type="trip.create",
                    entity_id=trip_id,
                    now=now,
                    protocol_version=1,
                    payload={
                        "title": "Vietnam + Japan PG17",
                        "destination_summary": "Hanoi -> Da Nang -> Tokyo",
                        "expected_travelers": 2,
                        "notes": private_note_sentinel,
                    },
                )
                assert r_trip.status_code == 201
                r_v1_pull = await client.get(
                    "/api/v1/sync/changes?protocol_version=1",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_v1_pull.status_code == 200
                v1_cursor = r_v1_pull.json()["next_cursor"]
                assert not v1_cursor.startswith("v2:")

                # 2. Create Route A (0-night stop + N-1 transits + multi-currency cost lines).
                r_ra = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-route-a",
                    command_type="route.create",
                    entity_id=route_a_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "title": "Route A Full",
                        "notes": private_note_sentinel,
                        "total_days": 5,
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
                                "stop_key": "s-han",
                                "city_code": "HAN",
                                "country_code": "VN",
                                "timezone": "Asia/Ho_Chi_Minh",
                                "nights": 2,
                                "estimated_minor": "2000000",
                            },
                            {
                                "stop_key": "s-dad",
                                "city_code": "DAD",
                                "country_code": "VN",
                                "timezone": "Asia/Ho_Chi_Minh",
                                "nights": 0,
                                "estimated_minor": "250000",
                            },
                            {
                                "stop_key": "s-tyo",
                                "city_code": "TYO",
                                "country_code": "JP",
                                "timezone": "Asia/Tokyo",
                                "nights": 2,
                                "estimated_minor": "6000000",
                            },
                        ],
                        "transits": [
                            {
                                "transit_key": "t-1",
                                "from_stop_key": "s-han",
                                "to_stop_key": "s-dad",
                                "status": "SPECIFIED",
                                "estimated_minor": "1200000",
                                "estimated_duration_minutes": 80,
                            },
                            {
                                "transit_key": "t-2",
                                "from_stop_key": "s-dad",
                                "to_stop_key": "s-tyo",
                                "status": "SPECIFIED",
                                "estimated_minor": "5000000",
                                "estimated_duration_minutes": 320,
                            },
                        ],
                        "day_budget_contexts": [
                            [1, "s-han"],
                            [2, "s-han"],
                            [3, "s-dad"],
                            [4, "s-tyo"],
                            [5, "s-tyo"],
                        ],
                    },
                )
                assert r_ra.status_code == 201, r_ra.text
                assert r_ra.json()["affected_entities"][0]["snapshot"]["is_anchor"] is True

                # Upsert JPY cost line + second line reusing fx_snapshot_id + remove second line.
                r_cl1 = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-cl-1",
                    command_type="route.cost_line.upsert",
                    entity_id=route_a_id,
                    base_version=1,
                    now=now,
                    payload={
                        "line_key": "cl-tyo-room",
                        "level": "DESTINATION_MAIN_STOP",
                        "source_ref_id": "s-tyo",
                        "category": "LODGING",
                        "unit_basis": "PER_ROOM_PER_NIGHT",
                        "unit_amount_minor": "20000",
                        "unit_currency": "JPY",
                        "nights_applied": 2,
                        "room_capacity": 2,
                        "fx_snapshot": {
                            "snapshot_key": "fx-pg-jpy-vnd",
                            "base_currency": "JPY",
                            "quote_currency": "VND",
                            "rate": "165.50",
                            "source_type": "MANUAL_OVERRIDE",
                            "source_ref": "pg-test-manual",
                            "observed_at_utc": now.isoformat(),
                            "rounding_mode": "ROUND_HALF_EVEN",
                        },
                    },
                )
                assert r_cl1.status_code == 200, r_cl1.text
                fx_id = r_cl1.json()["affected_entities"][0]["snapshot"]["cost_lines"][0][
                    "fx_snapshot_id"
                ]

                r_cl2 = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-cl-2",
                    command_type="route.cost_line.upsert",
                    entity_id=route_a_id,
                    base_version=2,
                    now=now,
                    payload={
                        "line_key": "cl-drop",
                        "level": "TRIP_LEVEL",
                        "source_ref_id": str(trip_id),
                        "category": "OTHER",
                        "unit_basis": "GROUP_FLAT",
                        "unit_amount_minor": "1000",
                        "unit_currency": "JPY",
                        "fx_snapshot_id": fx_id,
                    },
                )
                assert r_cl2.status_code == 200
                r_cl_rm = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-cl-rm",
                    command_type="route.cost_line.remove",
                    entity_id=route_a_id,
                    base_version=3,
                    now=now,
                    payload={"line_key": "cl-drop"},
                )
                assert r_cl_rm.status_code == 200
                assert len(r_cl_rm.json()["affected_entities"][0]["snapshot"]["cost_lines"]) == 1

                # 3. Create Route B (incomplete) + route.set_anchor (atomic partial unique swap!).
                r_rb = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-route-b",
                    command_type="route.create",
                    entity_id=route_b_id,
                    now=now,
                    payload={
                        "trip_id": str(trip_id),
                        "title": "Route B Quick",
                        "total_days": 4,
                        "expected_travelers": 2,
                        "main_stops": [
                            {
                                "stop_key": "s-b-tyo",
                                "city_code": "TYO",
                                "country_code": "JP",
                                "timezone": "Asia/Tokyo",
                                "nights": 3,
                            }
                        ],
                    },
                )
                assert r_rb.status_code == 201

                r_anchor = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-anchor-swap",
                    command_type="route.set_anchor",
                    entity_id=route_b_id,
                    base_version=1,
                    now=now,
                    payload={},
                )
                assert r_anchor.status_code == 200
                assert len(r_anchor.json()["affected_entities"]) == 2

                # Explicit cl-tyo-room (20000 JPY * 2 * 165.50 = 6,620,000) overrides s-tyo only,
                # preserving s-han (2M) + s-dad (250k) + t-1 (1.2M) + t-2 (5M) = 15,070,000 VND.
                r_cmp = await client.get(
                    f"/api/v1/trips/{trip_id}/routes/comparison",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_cmp.status_code == 200
                entry_a = next(
                    e for e in r_cmp.json()["entries"] if e["route_id"] == str(route_a_id)
                )
                assert entry_a["group_total_minor"] == "15070000"

                # 4. EC-01.1 trip.start_known_route -> PLANNING + UNSET baseline.
                r_known = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-known",
                    command_type="trip.start_known_route",
                    entity_id=trip_id,
                    base_version=1,
                    now=now,
                    payload={
                        "candidate_route_id": str(route_b_id),
                        "plan_id": str(plan_id),
                        "budget_id": str(budget_id),
                        "expected_versions": {"candidate_route_version": 2},
                    },
                )
                assert r_known.status_code == 200, r_known.text
                assert r_known.json()["server_trip"]["status"] == "PLANNING"

                # 5. ReturnTripToExploring + idempotent unchanged re-finalize (stays rev=1, UNSET).
                r_ret1 = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-ret-1",
                    command_type="trip.return_to_exploring",
                    entity_id=trip_id,
                    base_version=2,
                    now=now,
                    payload={"new_route_id": str(mirror_1_id)},
                )
                assert r_ret1.status_code == 200
                r_refin_noop = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-refin-noop",
                    command_type="trip.finalize_route",
                    entity_id=trip_id,
                    base_version=3,
                    now=now,
                    payload={"candidate_route_id": str(mirror_1_id)},
                )
                assert r_refin_noop.status_code == 200
                assert (
                    await client.get(
                        f"/api/v1/trips/{trip_id}/plan",
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                ).json()["plan_revision"] == 1

                # 6. Confirm baseline UNSET -> SET (set-once!) + second attempt rejected.
                r_confirm = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-confirm-1",
                    command_type="budget.confirm_initial_baseline",
                    entity_id=budget_id,
                    base_version=1,
                    now=now,
                    payload={"target_amount_minor": "10000000"},
                )
                assert r_confirm.status_code == 200
                r_confirm_2 = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-confirm-2",
                    command_type="budget.confirm_initial_baseline",
                    entity_id=budget_id,
                    base_version=2,
                    now=now,
                    payload={"target_amount_minor": "20000000"},
                )
                assert r_confirm_2.status_code == 422

                # 7. Return -> modify + complete mirror -> re-finalize (rev=2, baseline locked).
                r_ret2 = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-ret-2",
                    command_type="trip.return_to_exploring",
                    entity_id=trip_id,
                    base_version=4,
                    now=now,
                    payload={"new_route_id": str(mirror_2_id)},
                )
                assert r_ret2.status_code == 200
                m2_stop = r_ret2.json()["affected_entities"][1]["snapshot"]["main_stops"][0][
                    "stop_key"
                ]
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-m2-stop",
                        command_type="route.stop.update_details",
                        entity_id=mirror_2_id,
                        base_version=1,
                        now=now,
                        payload={"stop_key": m2_stop, "estimated_minor": "12500000"},
                    )
                ).status_code == 200
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-m2-meta",
                        command_type="route.update_meta",
                        entity_id=mirror_2_id,
                        base_version=2,
                        now=now,
                        payload={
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
                            "day_budget_contexts": [
                                [1, m2_stop],
                                [2, m2_stop],
                                [3, m2_stop],
                                [4, m2_stop],
                            ],
                        },
                    )
                ).status_code == 200

                r_refin_mod = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-refin-mod",
                    command_type="trip.finalize_route",
                    entity_id=trip_id,
                    base_version=5,
                    now=now,
                    payload={
                        "candidate_route_id": str(mirror_2_id),
                        "expected_versions": {
                            "candidate_route_version": 3,
                            "plan_revision": 1,
                            "budget_version": 2,
                        },
                    },
                )
                assert r_refin_mod.status_code == 200, r_refin_mod.text

                # 8. budget.estimate.upsert -> increments forecast_revision, preserves 10M baseline.
                r_est = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-est-upsert",
                    command_type="budget.estimate.upsert",
                    entity_id=budget_id,
                    base_version=3,
                    now=now,
                    payload={
                        "estimate_key": "est-pg-food",
                        "level": "TRIP_LEVEL",
                        "source_ref_id": str(trip_id),
                        "category": "FOOD",
                        "source_amount_minor": "10000",
                        "source_currency": "JPY",
                        "fx_snapshot_id": fx_id,
                        "reason": "PG_EST_UPDATE",
                        "notes": private_note_sentinel,
                    },
                )
                assert r_est.status_code == 200, r_est.text
                r_budget = await client.get(
                    f"/api/v1/trips/{trip_id}/budget",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_budget.status_code == 200
                b_json = r_budget.json()
                assert b_json["initial_target_baseline"]["status"] == "SET"
                assert b_json["initial_target_baseline"]["amount_minor"] == "10000000"
                # 12,500,000 + (10,000 * 165.50 = 1,655,000) = 14,155,000 VND.
                assert b_json["current_forecast"]["total_minor"] == "14155000"

                # 9. Lost-ACK replay preserves committed_version=3 even though budget is now v4!
                r_replay = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-refin-mod",
                    command_type="trip.finalize_route",
                    entity_id=trip_id,
                    base_version=5,
                    now=now,
                    payload={
                        "candidate_route_id": str(mirror_2_id),
                        "expected_versions": {
                            "candidate_route_version": 3,
                            "plan_revision": 1,
                            "budget_version": 2,
                        },
                    },
                )
                assert r_replay.status_code == 200
                assert r_replay.json()["replayed"] is True
                rep_by_type = {e["entity_type"]: e for e in r_replay.json()["affected_entities"]}
                assert rep_by_type["trip_budget"]["committed_version"] == 3
                assert rep_by_type["trip_plan"]["committed_version"] == 2

                # 10. Real Postgres sync v1 compatibility, v2 bare-v1 410 guard, & v2 snapshot JCS!
                r_v1_after = await client.get(
                    f"/api/v1/sync/changes?protocol_version=1&cursor={v1_cursor}",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_v1_after.status_code == 200
                assert all(ch["entity_type"] == "trip" for ch in r_v1_after.json()["changes"])

                r_v1_snap = await client.get(
                    "/api/v1/sync/snapshot?protocol_version=1",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_v1_snap.status_code == 200
                v1_s = r_v1_snap.json()
                assert v1_s["checksum_sha256"] == compute_snapshot_checksum(
                    snapshot_cursor=v1_s["snapshot_cursor"],
                    authorized_scopes=v1_s["authorized_scopes"],
                    items=v1_s["items"],
                    tombstones=v1_s["tombstones"],
                )

                # Non-zero bare v1 cursor on v2 MUST fail 410 with entitlement_events!
                r_v2_410 = await client.get(
                    f"/api/v1/sync/changes?protocol_version=2&cursor={v1_cursor}",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_v2_410.status_code == 410
                assert r_v2_410.json()["code"] == "SYNC_CURSOR_EXPIRED"
                assert r_v2_410.json()["resync_required"] is True
                assert len(r_v2_410.json()["entitlement_events"]) >= 1

                # v2 snapshot returns valid v2 JCS SHA-256 checksum & v2:<xid>:<seq> cursor!
                r_v2_snap = await client.get(
                    "/api/v1/sync/snapshot?protocol_version=2",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_v2_snap.status_code == 200
                v2_s = r_v2_snap.json()
                assert v2_s["snapshot_cursor"].startswith("v2:")
                assert len(v2_s["trip_plans"]) == 1
                assert len(v2_s["trip_budgets"]) == 1
                assert v2_s["checksum_sha256"] == compute_snapshot_checksum_v2(
                    snapshot_cursor=v2_s["snapshot_cursor"],
                    authorized_scopes=v2_s["authorized_scopes"],
                    items=v2_s["items"],
                    tombstones=v2_s["tombstones"],
                    candidate_routes=v2_s["candidate_routes"],
                    candidate_route_tombstones=v2_s["candidate_route_tombstones"],
                    trip_plans=v2_s["trip_plans"],
                    trip_budgets=v2_s["trip_budgets"],
                )

        # Verify ZERO PII leaked into real PostgreSQL idempotency_records.response_payload!
        mig_engine = create_async_db_engine(
            migrator_db_url,
            pool_size=1,
            max_overflow=0,
            connect_timeout_seconds=3.0,
        )
        try:
            async with mig_engine.connect() as conn:
                payloads = (
                    await conn.scalars(
                        text("SELECT response_payload FROM public.idempotency_records")
                    )
                ).all()
                assert len(payloads) >= 10
                for p in payloads:
                    assert private_note_sentinel not in str(p)
        finally:
            await mig_engine.dispose()
    finally:
        await _cleanup_all_tables(migrator_db_url)


async def test_migration_0005_populated_downgrade_reconciles_v2_and_preserves_r1_0(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """P2 #5 regression: downgrade 0005 on populated v2 DB succeeds and preserves R1.0 rows."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_all_tables(migrator_db_url)

    now = datetime(2026, 12, 7, 16, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)

    try:
        with _running_ec_jwks() as (jwks_server, ec_priv):
            settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks_server.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
            )
            app = create_app(settings, clock=clock)
            tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-downgrade-user",
                session_id="sess-pg-downgrade",
                iat=now,
                exp=now + timedelta(hours=1),
            )
            trip_id = uuid4()
            route_id = uuid4()

            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                await _bootstrap_user(
                    client,
                    token=tok,
                    device_id="dev-pg-down",
                    display_name="Downgrade User",
                    preferred_currency="USD",
                )
                # Populate R1.0 v1 trip commands.
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="down-v1-trip-create",
                        command_type="trip.create",
                        entity_id=trip_id,
                        now=now,
                        protocol_version=1,
                        payload={
                            "title": "R1.0 Preserved Trip",
                            "destination_summary": "Kyoto",
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="down-v1-trip-update",
                        command_type="trip.update",
                        entity_id=trip_id,
                        base_version=1,
                        now=now,
                        protocol_version=1,
                        payload={"notes": "Keep me across downgrade"},
                    )
                ).status_code == 200

                # Populate R1.1 v2 candidate_route, trip_plan, and trip_budget sync rows.
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="down-v2-route",
                        command_type="route.create",
                        entity_id=route_id,
                        now=now,
                        payload={
                            "trip_id": str(trip_id),
                            "title": "Populated Route",
                            "total_days": 2,
                            "expected_travelers": 3,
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
                                    "stop_key": "s1",
                                    "city_code": "KIX",
                                    "country_code": "JP",
                                    "timezone": "Asia/Tokyo",
                                    "nights": 1,
                                    "estimated_minor": "10000",
                                }
                            ],
                            "day_budget_contexts": [[1, "s1"], [2, "s1"]],
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="down-v2-fin",
                        command_type="trip.finalize_route",
                        entity_id=trip_id,
                        base_version=2,
                        now=now,
                        payload={"candidate_route_id": str(route_id)},
                    )
                ).status_code == 200

        # Confirm populated v2 rows actually exist before downgrade.
        mig_engine = create_async_db_engine(
            migrator_db_url,
            pool_size=1,
            max_overflow=0,
            connect_timeout_seconds=3.0,
        )
        try:
            async with mig_engine.connect() as conn:
                v2_sync_count = await conn.scalar(
                    text("SELECT count(*) FROM public.sync_changes WHERE entity_type <> 'trip'")
                )
                assert v2_sync_count is not None and v2_sync_count >= 3
                trip_sync_count_before = await conn.scalar(
                    text("SELECT count(*) FROM public.sync_changes WHERE entity_type = 'trip'")
                )
                assert trip_sync_count_before == 3
        finally:
            await mig_engine.dispose()

        # Execute populated downgrade to 20261204_0004 (MUST succeed without CheckViolation 23514).
        down = _run_alembic(migrator_db_url, "downgrade", "20261204_0004")
        assert down.returncode == 0, down.stderr

        mig_engine = create_async_db_engine(
            migrator_db_url,
            pool_size=1,
            max_overflow=0,
            connect_timeout_seconds=3.0,
        )
        try:
            async with mig_engine.connect() as conn:
                # All R1.0 trip rows & trip sync_changes preserved verbatim!
                trips_left = await conn.scalar(
                    text("SELECT count(*) FROM public.trips WHERE id = :tid"),
                    {"tid": trip_id},
                )
                assert trips_left == 1
                trip_sync_after = await conn.scalar(
                    text("SELECT count(*) FROM public.sync_changes WHERE entity_type = 'trip'")
                )
                assert trip_sync_after == trip_sync_count_before
                non_trip_sync_after = await conn.scalar(
                    text("SELECT count(*) FROM public.sync_changes WHERE entity_type <> 'trip'")
                )
                assert non_trip_sync_after == 0
                # R1.0 trip idempotency preserved; R1.1 idempotency cleaned!
                idem_cmds = set(
                    (
                        await conn.scalars(
                            text("SELECT command_type FROM public.idempotency_records")
                        )
                    ).all()
                )
                assert {"trip.create", "trip.update"}.issubset(idem_cmds)
                assert "route.create" not in idem_cmds
                assert "trip.finalize_route" not in idem_cmds
        finally:
            await mig_engine.dispose()

        # Re-upgrade cleanly back to head with zero alembic check diff.
        up = _run_alembic(migrator_db_url, "upgrade", "head")
        assert up.returncode == 0, up.stderr
        chk = _run_alembic(migrator_db_url, "check")
        assert chk.returncode == 0, f"Unexpected diff after populated rollback: {chk.stdout}"
    finally:
        _run_alembic(migrator_db_url, "upgrade", "head")
        await _cleanup_all_tables(migrator_db_url)


async def test_r1_1_postgres_mirror_pricing_rules_visa_metadata_and_assumption_revision(
    migrator_db_url: str,
    app_db_url: str,
) -> None:
    """Real Postgres 17 check: budget_estimate_items pricing/visa columns + BR-01.9 revision."""
    up = _run_alembic(migrator_db_url, "upgrade", "head")
    assert up.returncode == 0, up.stderr
    await _cleanup_all_tables(migrator_db_url)

    now = datetime(2026, 12, 7, 19, 30, 0, tzinfo=UTC)
    clock = _MutableClock(now)

    try:
        with _running_ec_jwks() as (jwks_server, ec_priv):
            settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks_server.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
            )
            app = create_app(settings, clock=clock)
            tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-mirror-meta",
                session_id="sess-pg-mirror-meta",
                iat=now,
                exp=now + timedelta(hours=1),
            )
            trip_id = uuid4()
            route_id = uuid4()
            mirror_1_id = uuid4()
            mirror_2_id = uuid4()
            usd_fx = {
                "snapshot_key": "fx-usd-pg-mirror",
                "base_currency": "USD",
                "quote_currency": "USD",
                "rate": "1",
                "source_type": "PROVIDER_REFERENCE",
                "source_ref": "identity",
                "observed_at_utc": now.isoformat(),
            }

            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                await _bootstrap_user(
                    client,
                    token=tok,
                    device_id="dev-pg-mirror",
                    display_name="PG Mirror",
                    preferred_currency="USD",
                )
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-mm-trip",
                        command_type="trip.create",
                        entity_id=trip_id,
                        now=now,
                        payload={
                            "title": "PG Mirror Fidelity",
                            "destination_summary": "Hanoi & Tokyo",
                            "expected_travelers": 2,
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-mm-route",
                        command_type="route.create",
                        entity_id=route_id,
                        now=now,
                        payload={
                            "trip_id": str(trip_id),
                            "title": "HAN(VN)->TYO(JP) Dynamic",
                            "total_days": 4,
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
                                    "stop_key": "s-han",
                                    "city_code": "HAN",
                                    "country_code": "VN",
                                    "timezone": "Asia/Ho_Chi_Minh",
                                    "nights": 1,
                                    "estimated_minor": "100",
                                },
                                {
                                    "stop_key": "s-tyo",
                                    "city_code": "TYO",
                                    "country_code": "JP",
                                    "timezone": "Asia/Tokyo",
                                    "nights": 2,
                                    "estimated_minor": "300",
                                },
                            ],
                            "transits": [
                                {
                                    "transit_key": "t-han-tyo",
                                    "from_stop_key": "s-han",
                                    "to_stop_key": "s-tyo",
                                    "status": "SPECIFIED",
                                    "estimated_minor": "100",
                                    "estimated_duration_minutes": 300,
                                }
                            ],
                            "day_budget_contexts": [
                                [1, "s-han"],
                                [2, "s-tyo"],
                                [3, "s-tyo"],
                                [4, "s-tyo"],
                            ],
                            "cost_lines": [
                                {
                                    "line_key": "cl-ins-pp",
                                    "level": "TRIP_LEVEL",
                                    "source_ref_id": str(trip_id),
                                    "category": "INSURANCE",
                                    "unit_basis": "PER_PERSON",
                                    "unit_amount_minor": "50",
                                    "unit_currency": "USD",
                                    "fx_snapshot": usd_fx,
                                },
                                {
                                    "line_key": "cl-visa-jp",
                                    "level": "COUNTRY_VISA",
                                    "source_ref_id": "visa-item-1",
                                    "category": "VISA_DOCS",
                                    "unit_basis": "PER_PERSON",
                                    "unit_amount_minor": "25",
                                    "unit_currency": "USD",
                                    "fx_snapshot": usd_fx,
                                    "country_code": "JP",
                                    "is_reentry_surcharge": False,
                                },
                            ],
                        },
                    )
                ).status_code == 201

                # 2 travelers: 100 + 300 + 100 + (50*2) + (25*2) = 650.
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-mm-fin-1",
                        command_type="trip.finalize_route",
                        entity_id=trip_id,
                        base_version=1,
                        now=now,
                        payload={"candidate_route_id": str(route_id)},
                    )
                ).status_code == 200

                # Return to Exploring -> persisted pricing & visa metadata survive verbatim!
                r_ret1 = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-mm-ret-1",
                    command_type="trip.return_to_exploring",
                    entity_id=trip_id,
                    base_version=2,
                    now=now,
                    payload={"new_route_id": str(mirror_1_id)},
                )
                assert r_ret1.status_code == 200
                m1_lines = {
                    cl["line_key"]: cl
                    for cl in r_ret1.json()["affected_entities"][1]["snapshot"]["cost_lines"]
                }
                assert m1_lines["cl-ins-pp"]["unit_basis"] == "PER_PERSON"
                assert m1_lines["cl-ins-pp"]["unit_amount_minor"] == "50"
                assert m1_lines["cl-visa-jp"]["country_code"] == "JP"
                assert m1_lines["cl-visa-jp"]["is_reentry_surcharge"] is False

                # Increase travelers 2 -> 4: 100 + 300 + 100 + (50*4) + (25*4) = 800.
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-mm-trav-4",
                        command_type="route.update_meta",
                        entity_id=mirror_1_id,
                        base_version=1,
                        now=now,
                        payload={"expected_travelers": 4},
                    )
                ).status_code == 200
                r_fin2 = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-mm-fin-2",
                    command_type="trip.finalize_route",
                    entity_id=trip_id,
                    base_version=3,
                    now=now,
                    payload={"candidate_route_id": str(mirror_1_id)},
                )
                assert r_fin2.status_code == 200
                r_b2 = await client.get(
                    f"/api/v1/trips/{trip_id}/budget",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_b2.json()["initial_target_baseline"]["amount_minor"] == "650"
                assert r_b2.json()["current_forecast"]["total_minor"] == "800"
                assert r_b2.json()["current_forecast"]["forecast_revision"] == 2

                # Return again, change ONLY end_boundary (flat cost stays 800!) -> MUST create rev 3
                # and include trip_budget in ACK while keeping baseline at 650!
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-mm-ret-2",
                        command_type="trip.return_to_exploring",
                        entity_id=trip_id,
                        base_version=4,
                        now=now,
                        payload={"new_route_id": str(mirror_2_id)},
                    )
                ).status_code == 200
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-mm-boundary",
                        command_type="route.update_meta",
                        entity_id=mirror_2_id,
                        base_version=1,
                        now=now,
                        payload={
                            "end_boundary": {
                                "location_code": "DAD",
                                "country_code": "VN",
                                "timezone": "Asia/Ho_Chi_Minh",
                            }
                        },
                    )
                ).status_code == 200
                r_fin3 = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-mm-fin-3",
                    command_type="trip.finalize_route",
                    entity_id=trip_id,
                    base_version=5,
                    now=now,
                    payload={"candidate_route_id": str(mirror_2_id)},
                )
                assert r_fin3.status_code == 200
                fin3_types = {e["entity_type"]: e for e in r_fin3.json()["affected_entities"]}
                assert set(fin3_types) == {"trip", "trip_plan", "trip_budget"}
                assert fin3_types["trip_plan"]["committed_version"] == 3
                assert fin3_types["trip_budget"]["committed_version"] == 3

                r_b3 = await client.get(
                    f"/api/v1/trips/{trip_id}/budget",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_b3.json()["initial_target_baseline"]["amount_minor"] == "650"
                assert r_b3.json()["current_forecast"]["total_minor"] == "800"
                assert r_b3.json()["current_forecast"]["forecast_revision"] == 3
                assert len(r_b3.json()["current_forecast"]["revision_history"]) == 3

        # Verify Postgres DB CHECK constraint blocks COUNTRY_VISA estimate without country_code.
        mig_engine = create_async_db_engine(
            migrator_db_url,
            pool_size=1,
            max_overflow=0,
            connect_timeout_seconds=3.0,
        )
        try:
            async with mig_engine.begin() as conn:
                budget_row = (
                    await conn.execute(
                        text(
                            "SELECT id, scope_id, owner_account_id "
                            "FROM public.trip_budget_states WHERE trip_id = :tid"
                        ),
                        {"tid": trip_id},
                    )
                ).one()
                fx_row = (
                    await conn.execute(
                        text(
                            "SELECT id FROM public.fx_rate_snapshots WHERE trip_id = :tid LIMIT 1"
                        ),
                        {"tid": trip_id},
                    )
                ).one()
                with pytest.raises(IntegrityError):
                    await conn.execute(
                        text(
                            """
                            INSERT INTO public.budget_estimate_items (
                                id, budget_state_id, trip_id, scope_id, owner_account_id,
                                estimate_key, level, source_ref_id, category,
                                unit_basis, unit_amount_minor,
                                source_amount_minor, source_currency,
                                converted_trip_minor, trip_currency,
                                fx_snapshot_id, country_code
                            ) VALUES (
                                :id, :bid, :tid, :sid, :oid,
                                'bad-visa', 'COUNTRY_VISA', 'visa-bad', 'VISA_DOCS',
                                'GROUP_FLAT', 100, 100, 'USD', 100, 'USD', :fxid, NULL
                            )
                            """
                        ),
                        {
                            "id": uuid4(),
                            "bid": budget_row[0],
                            "tid": trip_id,
                            "sid": budget_row[1],
                            "oid": budget_row[2],
                            "fxid": fx_row[0],
                        },
                    )
        finally:
            await mig_engine.dispose()
    finally:
        await _cleanup_all_tables(migrator_db_url)
