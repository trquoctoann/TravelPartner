from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, ProgrammingError

from tests.integration.test_r1_1_explore_plan_budget_db import (
    _cleanup_all_tables,
    _post_cmd,
)
from tests.integration.test_trips_and_sync_db import (
    _bootstrap_user,
    _MutableClock,
    _run_alembic,
    _running_ec_jwks,
    _sign_es256,
)
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AuthAlgorithm, load_app_settings
from travel_partner.core.auth import ActorType
from travel_partner.modules.itinerary.domain.records import (
    deterministic_booking_uuid,
    deterministic_schedule_item_uuid,
)
from travel_partner.platform.crypto import AesGcmBookingRefProtector
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration

_TEST_KEY_HEX = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

_B2_NEW_TABLES: tuple[str, ...] = (
    "bookings",
    "schedule_items",
    "trip_lodgings",
    "checklist_items",
    "budget_booking_commitments",
)


async def _cleanup_b2_and_all(migrator_db_url: str) -> None:
    mig_engine = create_async_db_engine(
        migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    try:
        async with mig_engine.begin() as conn:
            for tbl in ("outbox_messages", "jobs"):
                exists = await conn.scalar(text(f"SELECT to_regclass('public.{tbl}')"))
                if exists is not None:
                    await conn.execute(text(f"DELETE FROM public.{tbl}"))  # noqa: S608
    finally:
        await mig_engine.dispose()
    await _cleanup_all_tables(migrator_db_url)


async def _create_planning_trip_v3(
    client: httpx.AsyncClient,
    token: str,
    *,
    now: datetime,
    prefix: str,
) -> tuple[UUID, UUID, UUID, str, str]:
    trip_id = uuid4()
    route_id = uuid4()
    plan_id = uuid4()
    budget_id = uuid4()

    r_trip = await _post_cmd(
        client,
        token,
        op_id=f"{prefix}-trip",
        command_type="trip.create",
        entity_id=trip_id,
        now=now,
        protocol_version=3,
        payload={
            "title": f"{prefix} Japan Solo",
            "destination_summary": "Tokyo & Kyoto",
            "base_currency": "JPY",
            "start_timezone": "Asia/Tokyo",
            "end_timezone": "Asia/Tokyo",
        },
    )
    assert r_trip.status_code == 201, r_trip.text

    r_route = await _post_cmd(
        client,
        token,
        op_id=f"{prefix}-route",
        command_type="route.create",
        entity_id=route_id,
        now=now,
        protocol_version=3,
        payload={
            "trip_id": str(trip_id),
            "title": f"{prefix} Route",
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
            "day_budget_contexts": [
                [1, "stop-tyo"],
                [2, "stop-tyo"],
                [3, "stop-tyo"],
                [4, "stop-kyo"],
                [5, "stop-kyo"],
            ],
            "main_stops": [
                {
                    "stop_key": "stop-tyo",
                    "city_code": "TYO",
                    "country_code": "JP",
                    "timezone": "Asia/Tokyo",
                    "nights": 2,
                    "estimated_minor": "20000",
                },
                {
                    "stop_key": "stop-kyo",
                    "city_code": "KYO",
                    "country_code": "JP",
                    "timezone": "Asia/Tokyo",
                    "nights": 2,
                    "estimated_minor": "15000",
                },
            ],
            "transits": [
                {
                    "transit_key": "tr-tyo-kyo",
                    "from_stop_key": "stop-tyo",
                    "to_stop_key": "stop-kyo",
                    "status": "SPECIFIED",
                    "estimated_minor": "14000",
                    "estimated_duration_minutes": 140,
                }
            ],
        },
    )
    assert r_route.status_code == 201, r_route.text

    r_fin = await _post_cmd(
        client,
        token,
        op_id=f"{prefix}-fin",
        command_type="trip.finalize_route",
        entity_id=trip_id,
        base_version=1,
        now=now,
        protocol_version=3,
        payload={
            "candidate_route_id": str(route_id),
            "plan_id": str(plan_id),
            "budget_id": str(budget_id),
            "expected_versions": {"candidate_route_version": 1},
        },
    )
    assert r_fin.status_code == 200, r_fin.text
    aff = {e["entity_type"]: e for e in r_fin.json()["affected_entities"]}
    legs = aff["trip_plan"]["snapshot"]["legs"]
    return trip_id, plan_id, budget_id, legs[0]["leg_key"], legs[1]["leg_key"]


async def test_migration_0009_populated_reversibility_twice_backfill_parity_and_zero_drift(
    migrator_db_url: str,
) -> None:
    """B2-MIG-01 / B2-BACK-01: 2x populated 0008<->0009 reversibility, fail-closed, 0 drift."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b2_and_all(migrator_db_url)

    # Start at revision 0008 to seed legacy populated trip_plans JSON rows.
    down0 = _run_alembic(migrator_db_url, "downgrade", "20261209_0008")
    assert down0.returncode == 0, down0.stderr

    acct_id = uuid4()
    trip_id = uuid4()
    plan_id = uuid4()
    leg_id = uuid4()
    scope_id = f"trip:{trip_id}"
    now = datetime(2026, 12, 14, 4, 0, 0, tzinfo=UTC)

    legacy_bookings = [
        {
            "booking_id": "bk-legacy-1",
            "title": "Legacy Tokyo Hotel",
            "is_hard_booking": True,
            "target_kind": "LEG",
            "target_id": "leg-tokyo",
            "status": "ACTIVE",
        },
        {
            "booking_id": "bk-legacy-2",
            "title": "Legacy Rail Pass",
            "is_hard_booking": False,
            "target_kind": "LEG",
            "target_id": "leg-tokyo",
            "status": "NEEDS_REVIEW",
        },
    ]
    legacy_items = [
        {
            "item_id": "it-legacy-hard",
            "title": "Hotel Check-in",
            "leg_id": "leg-tokyo",
            "day_index": 1,
            "start_minute": 840,
            "end_minute": 900,
            "fixity": "HARD_BOOKING",
            "status": "SCHEDULED",
            "booking_id": "bk-legacy-1",
        },
        {
            "item_id": "it-legacy-flex",
            "title": "Phở Bát Đàn — 東京",
            "leg_id": "leg-tokyo",
            "day_index": 1,
            "start_minute": 540,
            "end_minute": 600,
            "fixity": "FLEXIBLE",
            "status": "SCHEDULED",
            "booking_id": None,
        },
    ]
    legacy_mat_events = [
        {
            "item_id": "it-legacy-flex",
            "time_basis": "FIXED_LOCAL",
            "local_date": "2026-12-20",
            "local_time": "09:00:05",
            "iana_timezone": "Asia/Tokyo",
            "utc_instant": "2026-12-20T00:00:05Z",
            "duration_minutes": 60,
            "offset_at_confirmation_seconds": 32400,
            "fold": 0,
            "disambiguation": "EARLIER",
            "nonexistent_policy": "NEXT_VALID",
            "tzdb_version": "tzdata-2026a",
        }
    ]

    mig_engine = create_async_db_engine(
        migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    try:
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO public.accounts "
                    "(id, issuer, external_subject, external_identity_hash, display_name, "
                    "preferred_currency, status, created_at, updated_at) "
                    "VALUES (:id, 'https://issuer.local', :sub, :h, 'Backfill Owner', "
                    "'JPY', 'ACTIVE', :now, :now)"
                ),
                {
                    "id": acct_id,
                    "sub": f"sub-{acct_id.hex}",
                    "h": f"ext:sha256:{acct_id.hex}{acct_id.hex}",
                    "now": now,
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO public.trips "
                    "(id, owner_account_id, scope_id, mode, status, title, destination_summary, "
                    "notes, base_currency, currency_registry_version, expected_travelers, "
                    "version, created_at, updated_at) "
                    "VALUES (:tid, :aid, :sid, 'SOLO', 'PLANNING', 'Backfill Trip', 'Tokyo', '', "
                    "'JPY', 'iso4217-2026-01', 1, 1, :now, :now)"
                ),
                {"tid": trip_id, "aid": acct_id, "sid": scope_id, "now": now},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.trip_memberships "
                    "(scope_id, account_id, trip_id, role, status, scope_version, key_epoch, "
                    "created_at, updated_at) "
                    "VALUES (:sid, :aid, :tid, 'OWNER', 'ACTIVE', 1, 1, :now, :now)"
                ),
                {"sid": scope_id, "aid": acct_id, "tid": trip_id, "now": now},
            )
            await conn.execute(
                text(
                    "INSERT INTO public.trip_plans "
                    "(id, trip_id, scope_id, owner_account_id, plan_revision, plan_revision_id, "
                    "rule_set_version, total_days, expected_travelers, day_budget_contexts_json, "
                    "wishlist_place_ids_json, bookings_json, schedule_items_json, "
                    "materialized_events_json, created_at, updated_at) "
                    "VALUES (:pid, :tid, :sid, :aid, 1, :rev_id, 'route-rules/v1', 3, 1, "
                    "'[]'::jsonb, '[]'::jsonb, CAST(:bk AS jsonb), CAST(:it AS jsonb), "
                    "CAST(:mat AS jsonb), :now, :now)"
                ),
                {
                    "pid": plan_id,
                    "tid": trip_id,
                    "sid": scope_id,
                    "aid": acct_id,
                    "rev_id": f"plan:{plan_id}:rev:1",
                    "bk": json.dumps(legacy_bookings),
                    "it": json.dumps(legacy_items),
                    "mat": json.dumps(legacy_mat_events),
                    "now": now,
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO public.trip_legs "
                    "(id, plan_id, trip_id, scope_id, owner_account_id, leg_key, position, "
                    "city_code, country_code, timezone, start_day, end_day, nights, started) "
                    "VALUES (:lid, :pid, :tid, :sid, :aid, 'leg-tokyo', 0, 'TYO', 'JP', "
                    "'Asia/Tokyo', 1, 3, 2, false)"
                ),
                {"lid": leg_id, "pid": plan_id, "tid": trip_id, "sid": scope_id, "aid": acct_id},
            )

        expected_bk1_uuid = deterministic_booking_uuid(plan_id, "bk-legacy-1")
        expected_bk2_uuid = deterministic_booking_uuid(plan_id, "bk-legacy-2")
        expected_it1_uuid = deterministic_schedule_item_uuid(plan_id, "it-legacy-hard")
        expected_it2_uuid = deterministic_schedule_item_uuid(plan_id, "it-legacy-flex")

        # Cycle 1 & Cycle 2: populated upgrade -> add v3 row -> downgrade -> verify re-projection.
        v3_extra_item_id = deterministic_schedule_item_uuid(plan_id, "it-v3-added")
        for cycle in (1, 2):
            up = _run_alembic(migrator_db_url, "upgrade", "head")
            assert up.returncode == 0, f"Cycle {cycle} upgrade failed:\n{up.stderr}"

            async with mig_engine.connect() as conn:
                bk_rows = (
                    (
                        await conn.execute(
                            text(
                                "SELECT id, booking_key, status, is_hard_booking "
                                "FROM public.bookings WHERE plan_id = :pid ORDER BY booking_key"
                            ),
                            {"pid": plan_id},
                        )
                    )
                    .mappings()
                    .all()
                )
                assert [(r["id"], r["booking_key"], r["status"]) for r in bk_rows] == [
                    (expected_bk1_uuid, "bk-legacy-1", "ACTIVE"),
                    (expected_bk2_uuid, "bk-legacy-2", "NEEDS_REVIEW"),
                ]

                it_rows = (
                    (
                        await conn.execute(
                            text(
                                "SELECT id, item_key, title, time_basis, local_time, "
                                "offset_seconds, tzdb_version, booking_id "
                                "FROM public.schedule_items WHERE plan_id = :pid ORDER BY item_key"
                            ),
                            {"pid": plan_id},
                        )
                    )
                    .mappings()
                    .all()
                )
                by_key = {r["item_key"]: r for r in it_rows}
                assert by_key["it-legacy-hard"]["id"] == expected_it1_uuid
                assert by_key["it-legacy-hard"]["booking_id"] == expected_bk1_uuid
                assert by_key["it-legacy-flex"]["id"] == expected_it2_uuid
                assert by_key["it-legacy-flex"]["title"] == "Phở Bát Đàn — 東京"
                assert by_key["it-legacy-flex"]["time_basis"] == "FIXED_LOCAL"
                assert by_key["it-legacy-flex"]["local_time"].strftime("%H:%M:%S") == "09:00:05"
                assert by_key["it-legacy-flex"]["offset_seconds"] == 32400
                assert by_key["it-legacy-flex"]["tzdb_version"] == "tzdata-2026a"
                if cycle == 2:
                    assert "it-v3-added" in by_key
                    assert by_key["it-v3-added"]["id"] == v3_extra_item_id

            if cycle == 1:
                # Insert a new normalized v3 schedule_item to prove downgrade re-projects it!
                async with mig_engine.begin() as conn:
                    await conn.execute(
                        text(
                            "INSERT INTO public.schedule_items "
                            "(id, trip_id, plan_id, scope_id, owner_account_id, item_key, title, "
                            "kind, fixity, execution_status, plan_status, leg_key, day_index, "
                            "time_basis, start_minute, end_minute, duration_minutes, version, "
                            "created_at, updated_at) "
                            "VALUES (:id, :tid, :pid, :sid, :aid, 'it-v3-added', "
                            "'Added in V3', 'SINGLE_PLACE', 'PINNED', 'PLANNED', 'SCHEDULED', "
                            "'leg-tokyo', 2, 'RELATIVE_DAY', 600, 660, 60, 1, :now, :now)"
                        ),
                        {
                            "id": v3_extra_item_id,
                            "tid": trip_id,
                            "pid": plan_id,
                            "sid": scope_id,
                            "aid": acct_id,
                            "now": now,
                        },
                    )

            down = _run_alembic(migrator_db_url, "downgrade", "20261209_0008")
            assert down.returncode == 0, f"Cycle {cycle} downgrade failed:\n{down.stderr}"

            async with mig_engine.connect() as conn:
                for tbl in _B2_NEW_TABLES:
                    reg = await conn.scalar(text(f"SELECT to_regclass('public.{tbl}')"))
                    assert reg is None, f"Table {tbl} still exists after downgrade!"
                reproj = (
                    (
                        await conn.execute(
                            text(
                                "SELECT bookings_json, schedule_items_json "
                                "FROM public.trip_plans WHERE id = :pid"
                            ),
                            {"pid": plan_id},
                        )
                    )
                    .mappings()
                    .one()
                )
                reproj_item_ids = {it["item_id"] for it in reproj["schedule_items_json"]}
                assert {"it-legacy-hard", "it-legacy-flex", "it-v3-added"} == reproj_item_ids

        # Fail-closed malformed legacy JSON at 0008 -> upgrade MUST fail and roll back cleanly.
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE public.trip_plans "
                    "SET bookings_json = CAST(:bad AS jsonb) WHERE id = :pid"
                ),
                {"bad": json.dumps([{"booking_id": "   ", "title": "Broken"}]), "pid": plan_id},
            )
        bad_up = _run_alembic(migrator_db_url, "upgrade", "head")
        assert bad_up.returncode != 0
        # Restore valid JSON and upgrade back to head.
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE public.trip_plans "
                    "SET bookings_json = CAST(:ok AS jsonb) WHERE id = :pid"
                ),
                {"ok": json.dumps(legacy_bookings), "pid": plan_id},
            )
        final_up = _run_alembic(migrator_db_url, "upgrade", "head")
        assert final_up.returncode == 0, final_up.stderr

        # Zero metadata drift via alembic check.
        chk = _run_alembic(migrator_db_url, "check")
        assert chk.returncode == 0, f"Unexpected autogenerate diff:\n{chk.stdout}\n{chk.stderr}"

        # Verify RLS, owner, tp_app least privilege, and tp_worker zero privilege on all 5 tables.
        async with mig_engine.connect() as conn:
            for tbl in _B2_NEW_TABLES:
                row = (
                    await conn.execute(
                        text(
                            "SELECT c.relrowsecurity, pg_get_userbyid(c.relowner), "
                            "has_table_privilege('tp_app', c.oid, 'SELECT'), "
                            "has_table_privilege('tp_app', c.oid, 'INSERT'), "
                            "has_table_privilege('tp_app', c.oid, 'UPDATE'), "
                            "has_table_privilege('tp_app', c.oid, 'DELETE'), "
                            "has_table_privilege('tp_worker', c.oid, 'SELECT'), "
                            "has_table_privilege('tp_worker', c.oid, 'INSERT'), "
                            "has_table_privilege('tp_worker', c.oid, 'UPDATE'), "
                            "has_table_privilege('tp_worker', c.oid, 'DELETE') "
                            "FROM pg_class c "
                            "JOIN pg_namespace n ON n.oid = c.relnamespace "
                            "WHERE n.nspname = 'public' AND c.relname = :t"
                        ),
                        {"t": tbl},
                    )
                ).one()
                (
                    rls_on,
                    owner_name,
                    app_sel,
                    app_ins,
                    app_upd,
                    app_del,
                    wrk_sel,
                    wrk_ins,
                    wrk_upd,
                    wrk_del,
                ) = row
                assert rls_on is True, f"RLS not enabled on {tbl}"
                assert owner_name == "tp_migrator", f"Unexpected owner on {tbl}: {owner_name}"
                assert (app_sel, app_ins, app_upd, app_del) == (True, True, True, False), tbl
                assert (wrk_sel, wrk_ins, wrk_upd, wrk_del) == (False, False, False, False), tbl
    finally:
        await mig_engine.dispose()
        await _cleanup_b2_and_all(migrator_db_url)


async def test_b2_rls_isolation_composite_fks_tp_worker_denials_and_sql_constraints(
    app_db_url: str,
    migrator_db_url: str,
    worker_db_url: str,
) -> None:
    """B2-RLS-01 / B2-AUTH-01 / B2-PRIV-01: 2-account RLS, composite FKs, tp_worker denials."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b2_and_all(migrator_db_url)

    now = datetime(2026, 12, 14, 9, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)
    protector = AesGcmBookingRefProtector.from_encoded_key(_TEST_KEY_HEX)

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
                booking_ref_encryption_key=_TEST_KEY_HEX,
            )
            app = create_app(settings, clock=clock, booking_ref_protector=protector)

            alpha_tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b2-alpha",
                session_id="pg-b2-sess-a",
                iat=now,
                exp=now + timedelta(hours=1),
            )
            beta_tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b2-beta",
                session_id="pg-b2-sess-b",
                iat=now,
                exp=now + timedelta(hours=1),
            )
            alpha_hdr = {"Authorization": f"Bearer {alpha_tok}"}
            beta_hdr = {"Authorization": f"Bearer {beta_tok}"}

            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                alpha_id_str, _ = await _bootstrap_user(
                    client,
                    token=alpha_tok,
                    device_id="pg-b2-dev-a",
                    display_name="Alpha",
                    preferred_currency="JPY",
                )
                alpha_id = UUID(alpha_id_str)
                await _bootstrap_user(
                    client,
                    token=beta_tok,
                    device_id="pg-b2-dev-b",
                    display_name="Beta",
                    preferred_currency="JPY",
                )

                t_a, _p_a, _b_a, leg_a, _ = await _create_planning_trip_v3(
                    client, alpha_tok, now=now, prefix="alpha"
                )
                t_b, _p_b, _b_b, leg_b, _ = await _create_planning_trip_v3(
                    client, beta_tok, now=now, prefix="beta"
                )

                bk_a = uuid4()
                si_a = uuid4()
                lg_a = uuid4()
                cl_a = uuid4()
                bk_b = uuid4()

                # Populate all 5 new tables for Alpha (booking + commitment + item + lodging + cl)
                assert (
                    await _post_cmd(
                        client,
                        alpha_tok,
                        op_id="a-bk-1",
                        command_type="booking.upsert",
                        entity_id=bk_a,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(t_a),
                            "booking_key": "bk-alpha",
                            "title": "Alpha Secret Ryokan",
                            "is_hard_booking": True,
                            "target_kind": "LEG",
                            "target_id": leg_a,
                            "scheduled_day": 1,
                            "time_basis": "FIXED_LOCAL",
                            "local_date": "2026-12-20",
                            "local_time": "14:00:00",
                            "iana_timezone": "Asia/Tokyo",
                            "duration_minutes": 60,
                            "confirmation_ref": "ALPHA-PNR-9999",
                            "source_amount_minor": "22000",
                            "source_currency": "JPY",
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        alpha_tok,
                        op_id="a-si-1",
                        command_type="schedule.item.create",
                        entity_id=si_a,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(t_a),
                            "item_key": "it-alpha",
                            "title": "Alpha Morning Walk",
                            "leg_key": leg_a,
                            "day_index": 1,
                            "time_basis": "FIXED_LOCAL",
                            "local_date": "2026-12-20",
                            "local_time": "09:00:00",
                            "iana_timezone": "Asia/Tokyo",
                            "duration_minutes": 60,
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        alpha_tok,
                        op_id="a-lg-1",
                        command_type="lodging.upsert",
                        entity_id=lg_a,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(t_a),
                            "leg_key": leg_a,
                            "name": "Alpha Stay",
                            "check_in_local_date": "2026-12-20",
                            "check_out_local_date": "2026-12-22",
                            "iana_timezone": "Asia/Tokyo",
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        alpha_tok,
                        op_id="a-cl-1",
                        command_type="checklist.item.create",
                        entity_id=cl_a,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={"trip_id": str(t_a), "title": "Alpha Passport"},
                    )
                ).status_code == 201

                # Populate Beta booking so Beta has real rows too.
                assert (
                    await _post_cmd(
                        client,
                        beta_tok,
                        op_id="b-bk-1",
                        command_type="booking.upsert",
                        entity_id=bk_b,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(t_b),
                            "booking_key": "bk-beta",
                            "title": "Beta Hotel",
                            "is_hard_booking": True,
                            "target_kind": "LEG",
                            "target_id": leg_b,
                            "scheduled_day": 1,
                            "time_basis": "FIXED_LOCAL",
                            "local_date": "2026-12-20",
                            "local_time": "15:00:00",
                            "iana_timezone": "Asia/Tokyo",
                            "duration_minutes": 60,
                            "source_amount_minor": "18000",
                            "source_currency": "JPY",
                        },
                    )
                ).status_code == 201

                # 1. Cross-account HTTP denial (reads, previews, commands) MUST conceal with 404.
                for path in (
                    f"/api/v1/trips/{t_a}/schedule",
                    f"/api/v1/trips/{t_a}/bookings",
                    f"/api/v1/trips/{t_a}/lodgings",
                    f"/api/v1/trips/{t_a}/conflicts",
                    f"/api/v1/trips/{t_a}/checklist",
                    f"/api/v1/trips/{t_a}/today",
                ):
                    r_cross = await client.get(path, headers=beta_hdr)
                    assert r_cross.status_code == 404, path
                    assert "Alpha" not in r_cross.text

                for prev_path, body in (
                    (
                        f"/api/v1/trips/{t_a}/schedule/ripple-shift/preview",
                        {
                            "request": {
                                "anchor_item_id": "it-alpha",
                                "delta_minutes": 15,
                                "scope_leg_id": leg_a,
                                "scope_day_index": 1,
                            }
                        },
                    ),
                    (
                        f"/api/v1/trips/{t_a}/schedule/disruption/preview",
                        {
                            "request": {
                                "trigger": "BAD_WEATHER",
                                "scope_leg_id": leg_a,
                                "scope_day_index": 1,
                                "resume_after_utc": "2026-12-20T00:00:00Z",
                            }
                        },
                    ),
                    (
                        f"/api/v1/trips/{t_a}/schedule/transport-switch/preview",
                        {
                            "request": {
                                "from_item_id": "it-alpha",
                                "to_item_id": "bk-alpha",
                                "planned_mode": "TRAIN",
                                "new_mode": "TAXI",
                            }
                        },
                    ),
                ):
                    r_p = await client.post(prev_path, json=body, headers=beta_hdr)
                    assert r_p.status_code == 404, prev_path
                    assert "Alpha" not in r_p.text

                for op_name, cmd_type, ent_id, bver, pl in (
                    ("x-si-upd", "schedule.item.update", si_a, 1, {"notes": "hijack"}),
                    ("x-bk-can", "booking.cancel", bk_a, 1, {}),
                    ("x-lg-del", "lodging.delete", lg_a, 1, {}),
                    ("x-cl-st", "checklist.item.set_status", cl_a, 1, {"status": "DONE"}),
                    (
                        "x-si-cr",
                        "schedule.item.create",
                        uuid4(),
                        0,
                        {
                            "trip_id": str(t_a),
                            "title": "Spoof",
                            "leg_key": leg_a,
                            "day_index": 1,
                            "time_basis": "RELATIVE_DAY",
                            "local_time": "10:00:00",
                            "duration_minutes": 30,
                        },
                    ),
                ):
                    r_cmd = await _post_cmd(
                        client,
                        beta_tok,
                        op_id=op_name,
                        command_type=cmd_type,
                        entity_id=ent_id,
                        base_version=bver,
                        now=now,
                        protocol_version=3,
                        payload=pl,
                    )
                    assert r_cmd.status_code == 404, f"{op_name}: {r_cmd.status_code} {r_cmd.text}"
                    assert "Alpha" not in r_cmd.text

                # Empty-string optional IDs rejected cleanly with 422 (F4 parity)
                r_empty_dt = await _post_cmd(
                    client,
                    alpha_tok,
                    op_id="a-empty-dt",
                    command_type="schedule.item.create",
                    entity_id=uuid4(),
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(t_a),
                        "title": "Bad empty day_trip_key",
                        "leg_key": leg_a,
                        "day_trip_key": "   ",
                        "day_index": 1,
                        "time_basis": "RELATIVE_DAY",
                        "local_time": "10:00:00",
                        "duration_minutes": 30,
                    },
                )
                assert r_empty_dt.status_code == 422

                # Beta sync snapshot sees zero Alpha entities.
                r_snap_b = await client.get(
                    "/api/v1/sync/snapshot?protocol_version=3", headers=beta_hdr
                )
                assert r_snap_b.status_code == 200
                assert "Alpha" not in r_snap_b.text
                assert str(bk_a) not in r_snap_b.text
                assert str(si_a) not in r_snap_b.text
                assert str(lg_a) not in r_snap_b.text
                assert str(cl_a) not in r_snap_b.text

                # Alpha snapshot still sees its own records cleanly.
                r_snap_a = await client.get(
                    "/api/v1/sync/snapshot?protocol_version=3", headers=alpha_hdr
                )
                assert r_snap_a.status_code == 200
                assert "Beta" not in r_snap_a.text

        # 2. Direct SQL tp_app RLS isolation, DELETE denial, and cross-account composite FK denial.
        app_engine = create_async_db_engine(
            app_db_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
        )
        session_factory = create_session_factory(app_engine)
        alpha_ctx = DbActorContext(
            actor_id=f"acct:{alpha_id}", actor_type=ActorType.ACCOUNT, account_id=alpha_id
        )
        try:
            async with SqlAlchemyUnitOfWork(session_factory, actor_context=alpha_ctx) as uow:
                for tbl in _B2_NEW_TABLES:
                    beta_visible = await uow.session.scalar(
                        text(f"SELECT count(*) FROM public.{tbl} WHERE trip_id = :tid"),  # noqa: S608
                        {"tid": t_b},
                    )
                    assert beta_visible == 0, f"Alpha saw Beta rows in {tbl}"

            # tp_app DELETE denied on all 5 new tables.
            for tbl in _B2_NEW_TABLES:
                with pytest.raises(ProgrammingError) as del_exc:
                    async with SqlAlchemyUnitOfWork(
                        session_factory, actor_context=alpha_ctx
                    ) as uow:
                        await uow.session.execute(text(f"DELETE FROM public.{tbl}"))  # noqa: S608
                        await uow.commit()
                assert isinstance(del_exc.value.orig, psycopg.errors.InsufficientPrivilege), tbl

            # Cross-account composite FK / RLS insert denial (Alpha owning row pointing at Beta).
            with pytest.raises((IntegrityError, ProgrammingError)):
                async with SqlAlchemyUnitOfWork(session_factory, actor_context=alpha_ctx) as uow:
                    await uow.session.execute(
                        text(
                            "INSERT INTO public.checklist_items "
                            "(id, trip_id, scope_id, owner_account_id, title, status, version, "
                            "created_at, updated_at) "
                            "VALUES (:id, :tid, :sid, :aid, 'Spoof', 'NOT_STARTED', "
                            "1, NOW(), NOW())"
                        ),
                        {"id": uuid4(), "tid": t_b, "sid": f"trip:{t_b}", "aid": alpha_id},
                    )
                    await uow.commit()
        finally:
            await app_engine.dispose()

        # 3. tp_worker denied SELECT/INSERT/UPDATE/DELETE (unscoped AND spoofed app.account_id).
        worker_engine = create_async_db_engine(
            worker_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
        )
        try:
            for spoof in (False, True):
                for tbl in _B2_NEW_TABLES:
                    for stmt in (
                        f"SELECT count(*) FROM public.{tbl}",  # noqa: S608
                        f"INSERT INTO public.{tbl} DEFAULT VALUES",
                        f"DELETE FROM public.{tbl}",  # noqa: S608
                        f"UPDATE public.{tbl} SET id = id",  # noqa: S608
                    ):
                        with pytest.raises(ProgrammingError) as wrk_exc:
                            async with worker_engine.begin() as conn:
                                if spoof:
                                    await conn.execute(
                                        text("SELECT set_config('app.account_id', :aid, true)"),
                                        {"aid": str(alpha_id)},
                                    )
                                await conn.execute(text(stmt))
                        assert isinstance(
                            wrk_exc.value.orig, psycopg.errors.InsufficientPrivilege
                        ), f"spoof={spoof} stmt={stmt}"
        finally:
            await worker_engine.dispose()

        # 4. SQL CHECK constraint ck_bookings_confirmation_ref_no_raw rejects raw plaintext PNR.
        mig_engine = create_async_db_engine(
            migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
        )
        try:
            with pytest.raises(IntegrityError) as chk_exc:
                async with mig_engine.begin() as conn:
                    await conn.execute(
                        text(
                            "UPDATE public.bookings "
                            "SET confirmation_ref_encrypted_or_redacted = 'RAW-PLAINTEXT-PNR' "
                            "WHERE id = :bid"
                        ),
                        {"bid": bk_a},
                    )
            assert isinstance(chk_exc.value.orig, psycopg.errors.CheckViolation)
            # Confirm stored ciphertext starts with enc:v1: and does NOT contain raw PNR.
            async with mig_engine.connect() as conn:
                stored_ref = await conn.scalar(
                    text(
                        "SELECT confirmation_ref_encrypted_or_redacted "
                        "FROM public.bookings WHERE id = :bid"
                    ),
                    {"bid": bk_a},
                )
            assert isinstance(stored_ref, str)
            assert stored_ref.startswith("enc:v1:")
            assert "ALPHA-PNR-9999" not in stored_ref
        finally:
            await mig_engine.dispose()
    finally:
        await _cleanup_b2_and_all(migrator_db_url)


async def test_b2_single_authority_mixed_v2_v3_coordination_diffing_and_locking_db(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """B2-AUTHORITY-01 / B2-MIX-01 / B2-MIX-02: single authority, stale 409 both ways, diffing."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b2_and_all(migrator_db_url)

    now = datetime(2026, 12, 14, 10, 0, 0, tzinfo=UTC)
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
                subject="pg-b2-mix",
                session_id="pg-b2-sess-mix",
                iat=now,
                exp=now + timedelta(hours=1),
            )
            hdr = {"Authorization": f"Bearer {tok}"}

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
                    device_id="pg-b2-dev-mix",
                    display_name="Mix Owner",
                    preferred_currency="JPY",
                )
                trip_id, plan_id, _budget_id, leg1_key, leg2_key = await _create_planning_trip_v3(
                    client, tok, now=now, prefix="mix"
                )

                # Create surviving item (leg1) and removable item (leg2) via v3.
                item_keep = uuid4()
                item_drop = uuid4()
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="mix-keep-c",
                        command_type="schedule.item.create",
                        entity_id=item_keep,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "item_key": "it-keep",
                            "title": "Keep Shrine",
                            "leg_key": leg1_key,
                            "day_index": 1,
                            "time_basis": "RELATIVE_DAY",
                            "local_time": "09:00:00",
                            "duration_minutes": 60,
                            "notes": "Survive v2 diff",
                            "segment_transport": {"mode": "WALK", "duration_minutes": 10},
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="mix-drop-c",
                        command_type="schedule.item.create",
                        entity_id=item_drop,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "item_key": "it-drop",
                            "title": "Drop Kyoto Walk",
                            "leg_key": leg2_key,
                            "day_index": 4,
                            "time_basis": "RELATIVE_DAY",
                            "local_time": "10:00:00",
                            "duration_minutes": 60,
                        },
                    )
                ).status_code == 201

                # Set dismissal + DONE on it-keep; verify pure set_status does NOT bump plan_rev!
                r_plan_before = await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)
                plan_rev_before = r_plan_before.json()["plan_revision"]
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="mix-keep-dism",
                        command_type="schedule.item.update",
                        entity_id=item_keep,
                        base_version=1,
                        now=now,
                        protocol_version=3,
                        payload={
                            "dismissed_warnings": [
                                {
                                    "finding_fingerprint": "fp-keep-1",
                                    "finding_code": "TIGHT_BUFFER",
                                    "input_revision_hash": "rev1",
                                }
                            ]
                        },
                    )
                ).status_code == 200
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="mix-keep-done",
                        command_type="schedule.item.set_status",
                        entity_id=item_keep,
                        base_version=2,
                        now=now,
                        protocol_version=3,
                        payload={"execution_status": "DONE"},
                    )
                ).status_code == 200
                r_plan_after_exec = await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)
                assert r_plan_after_exec.json()["plan_revision"] == plan_rev_before

                # Verify single authority: v2 /sync/snapshot projects derived normalized items!
                r_v2_snap = await client.get(
                    "/api/v1/sync/snapshot?protocol_version=2", headers=hdr
                )
                assert r_v2_snap.status_code == 200
                v2_plan_items = {
                    i["item_id"] for i in r_v2_snap.json()["trip_plans"][0]["schedule_items"]
                }
                assert {"it-keep", "it-drop"} == v2_plan_items

                # Stale Direction 1 (v3 bumps plan_revision -> older v2 structure.apply -> 409):
                rm_leg2_cmd = {"type": "RemoveTripLeg", "leg_key": leg2_key}
                r_v2_prev = await client.post(
                    f"/api/v1/trips/{trip_id}/structure/preview",
                    json={"command": rm_leg2_cmd},
                    headers=hdr,
                )
                assert r_v2_prev.status_code == 200, r_v2_prev.text
                v2_prev_stale = r_v2_prev.json()
                v2_decisions = (
                    {
                        "transit_data_actions": dict.fromkeys(
                            v2_prev_stale["broken_transits_with_data_ids"],
                            "DISCARD_WITH_CONFIRMATION",
                        )
                    }
                    if v2_prev_stale["broken_transits_with_data_ids"]
                    else None
                )

                # Bump plan_revision via v3 schedule.item.create
                item_extra = uuid4()
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="mix-v3-bump",
                        command_type="schedule.item.create",
                        entity_id=item_extra,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "item_key": "it-bump",
                            "title": "Afternoon Cafe",
                            "leg_key": leg1_key,
                            "day_index": 1,
                            "time_basis": "RELATIVE_DAY",
                            "local_time": "14:00:00",
                            "duration_minutes": 45,
                        },
                    )
                ).status_code == 201

                stale_v2_payload: dict[str, object] = {
                    "command": rm_leg2_cmd,
                    "rule_set_version": v2_prev_stale["rule_set_version"],
                    "preview_input_hash": v2_prev_stale["preview_input_hash"],
                    "preview_token": v2_prev_stale["preview_token"],
                }
                if v2_decisions is not None:
                    stale_v2_payload["decisions"] = v2_decisions
                r_stale_v2 = await _post_cmd(
                    client,
                    tok,
                    op_id="mix-v2-stale-apply",
                    command_type="plan.structure.apply",
                    entity_id=plan_id,
                    base_version=plan_rev_before,
                    now=now,
                    protocol_version=2,
                    payload=stale_v2_payload,
                )
                assert r_stale_v2.status_code == 409
                assert r_stale_v2.json()["code"] in {"REPREVIEW_REQUIRED", "VERSION_CONFLICT"}

                # Stale Direction 2 (v2 bumps plan_revision -> older v3 ripple_shift.apply -> 409):
                r_v3_prev = await client.post(
                    f"/api/v1/trips/{trip_id}/schedule/ripple-shift/preview",
                    json={
                        "request": {
                            "anchor_item_id": "it-bump",
                            "delta_minutes": 30,
                            "scope_leg_id": leg1_key,
                            "scope_day_index": 1,
                        }
                    },
                    headers=hdr,
                )
                assert r_v3_prev.status_code == 200, r_v3_prev.text
                v3_prev_stale = r_v3_prev.json()

                # Re-preview and apply v2 RemoveTripLeg(leg2_key) to remove it-drop & keep it-keep.
                r_v2_prev2 = await client.post(
                    f"/api/v1/trips/{trip_id}/structure/preview",
                    json={"command": rm_leg2_cmd},
                    headers=hdr,
                )
                assert r_v2_prev2.status_code == 200, r_v2_prev2.text
                v2_prev2 = r_v2_prev2.json()
                cur_rev = (await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)).json()[
                    "plan_revision"
                ]
                apply_v2_payload: dict[str, object] = {
                    "command": rm_leg2_cmd,
                    "rule_set_version": v2_prev2["rule_set_version"],
                    "preview_input_hash": v2_prev2["preview_input_hash"],
                    "preview_token": v2_prev2["preview_token"],
                }
                if v2_prev2["broken_transits_with_data_ids"]:
                    apply_v2_payload["decisions"] = {
                        "transit_data_actions": dict.fromkeys(
                            v2_prev2["broken_transits_with_data_ids"],
                            "DISCARD_WITH_CONFIRMATION",
                        )
                    }
                r_v2_apply = await _post_cmd(
                    client,
                    tok,
                    op_id="mix-v2-apply",
                    command_type="plan.structure.apply",
                    entity_id=plan_id,
                    base_version=cur_rev,
                    now=now,
                    protocol_version=2,
                    payload=apply_v2_payload,
                )
                assert r_v2_apply.status_code == 200, r_v2_apply.text

                # Now older v3 ripple-shift apply MUST fail with 409 REPREVIEW_REQUIRED!
                r_stale_v3 = await _post_cmd(
                    client,
                    tok,
                    op_id="mix-v3-stale-ripple",
                    command_type="schedule.ripple_shift.apply",
                    entity_id=plan_id,
                    base_version=cur_rev,
                    now=now,
                    protocol_version=3,
                    payload={
                        "preview_input_hash": v3_prev_stale["preview_input_hash"],
                        "preview_token": v3_prev_stale["preview_token"],
                        "rule_set_version": "execution-rules/v1",
                        "request": {
                            "anchor_item_id": "it-bump",
                            "delta_minutes": 30,
                            "scope_leg_id": leg1_key,
                            "scope_day_index": 1,
                        },
                    },
                )
                assert r_stale_v3.status_code == 409
                assert r_stale_v3.json()["code"] in {"REPREVIEW_REQUIRED", "VERSION_CONFLICT"}

                # Stable-key diffing verification (B2-MIX-02):
                # Surviving it-keep preserved DONE, notes, dismissed_warnings, segment_transport!
                # Removed-leg it-drop transitioned to UNSCHEDULED (leg_key=None, version=2).
                r_sched = await client.get(f"/api/v1/trips/{trip_id}/schedule", headers=hdr)
                assert r_sched.status_code == 200
                by_key = {it["item_key"]: it for it in r_sched.json()["items"]}
                assert "it-keep" in by_key
                assert by_key["it-keep"]["execution_status"] == "DONE"
                assert by_key["it-keep"]["notes"] == "Survive v2 diff"
                assert len(by_key["it-keep"]["dismissed_warnings"]) == 1
                assert by_key["it-keep"]["segment_transport"]["mode"] == "WALK"
                assert by_key["it-drop"]["plan_status"] == "UNSCHEDULED"
                assert by_key["it-drop"]["leg_key"] is None
                assert by_key["it-drop"]["version"] == 2

                # Stale status toggle against moved/unscheduled it-drop MUST fail with 409!
                r_stale_drop = await _post_cmd(
                    client,
                    tok,
                    op_id="mix-drop-stale-st",
                    command_type="schedule.item.set_status",
                    entity_id=item_drop,
                    base_version=1,
                    now=now,
                    protocol_version=3,
                    payload={"execution_status": "DONE"},
                )
                assert r_stale_drop.status_code == 409
                assert r_stale_drop.json()["code"] == "VERSION_CONFLICT"

                # Concurrent v2 + v3 writes serialize cleanly on Trip->TripPlan FOR UPDATE.
                cur_rev2 = (await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)).json()[
                    "plan_revision"
                ]
                r_mat_prev = await client.post(
                    f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                    json={"trip_start_date": "2026-12-20"},
                    headers=hdr,
                )
                assert r_mat_prev.status_code == 200, r_mat_prev.text
                mat_prev = r_mat_prev.json()
                res_v2, res_v3 = await asyncio.gather(
                    _post_cmd(
                        client,
                        tok,
                        op_id="mix-conc-v2",
                        command_type="plan.dates.materialize",
                        entity_id=plan_id,
                        base_version=cur_rev2,
                        now=now,
                        protocol_version=2,
                        payload={
                            "trip_start_date": "2026-12-20",
                            "rule_set_version": mat_prev["rule_set_version"],
                            "preview_input_hash": mat_prev["preview_input_hash"],
                            "preview_token": mat_prev["preview_token"],
                        },
                    ),
                    _post_cmd(
                        client,
                        tok,
                        op_id="mix-conc-v3",
                        command_type="schedule.item.create",
                        entity_id=uuid4(),
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "item_key": "it-conc-v3",
                            "title": "Concurrent V3 Activity",
                            "leg_key": leg1_key,
                            "day_index": 1,
                            "time_basis": "RELATIVE_DAY",
                            "local_time": "16:00:00",
                            "duration_minutes": 45,
                            "expected_versions": {"plan_revision": cur_rev2},
                        },
                    ),
                )
                statuses = sorted((res_v2.status_code, res_v3.status_code))
                assert statuses in ([200, 409], [201, 409]), (
                    "Expected exact 1 winner + 1 409 conflict without deadlock, got "
                    f"v2={res_v2.status_code} ({res_v2.text}) "
                    f"v3={res_v3.status_code} ({res_v3.text})"
                )
    finally:
        await _cleanup_b2_and_all(migrator_db_url)
