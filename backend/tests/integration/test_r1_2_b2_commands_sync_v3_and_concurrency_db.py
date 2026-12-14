from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from tests.integration.test_r1_1_explore_plan_budget_db import _post_cmd
from tests.integration.test_r1_2_b2_migration_rls_and_authority_db import (
    _cleanup_b2_and_all,
    _create_planning_trip_v3,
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
from travel_partner.core.ports import AuditEventInput, OutboxMessageInput
from travel_partner.modules.sync.domain.entities import (
    compute_snapshot_checksum,
    compute_snapshot_checksum_v2,
    compute_snapshot_checksum_v3,
)
from travel_partner.platform.audit import AuditWriter
from travel_partner.platform.crypto import AesGcmBookingRefProtector
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.outbox import OutboxWriter
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration

_TEST_KEY_HEX = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"


async def test_b2_concurrent_1000_item_cap_and_atomic_rollback_on_audit_outbox_faults_db(
    app_db_url: str,
    migrator_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B2-SCHED-01 / B2-TXN-01: Concurrent 999->1000/1001 cap + atomic rollback on faults."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b2_and_all(migrator_db_url)

    now = datetime(2026, 12, 14, 11, 0, 0, tzinfo=UTC)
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
                booking_ref_encryption_key=_TEST_KEY_HEX,
            )
            app = create_app(settings, clock=clock)
            tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b2-cap",
                session_id="pg-b2-sess-cap",
                iat=now,
                exp=now + timedelta(hours=1),
            )

            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                    base_url="http://testserver",
                ) as client,
            ):
                acct_id_str, _ = await _bootstrap_user(
                    client,
                    token=tok,
                    device_id="pg-b2-dev-cap",
                    display_name="Cap Owner",
                    preferred_currency="JPY",
                )
                acct_id = UUID(acct_id_str)
                trip_id, plan_id, _budget_id, leg1_key, _ = await _create_planning_trip_v3(
                    client, tok, now=now, prefix="cap"
                )
                scope_id = f"trip:{trip_id}"

                # 1. Seed 999 active schedule_items via tp_migrator, then race #1000 vs #1001!
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    rows = [
                        {
                            "id": uuid4(),
                            "tid": trip_id,
                            "pid": plan_id,
                            "sid": scope_id,
                            "aid": acct_id,
                            "key": f"seed-item-{i:04d}",
                            "title": f"Seed Activity {i}",
                            "leg": leg1_key,
                            "now": now,
                        }
                        for i in range(999)
                    ]
                    async with mig_engine.begin() as conn:
                        await conn.execute(
                            text(
                                "INSERT INTO public.schedule_items "
                                "(id, trip_id, plan_id, scope_id, owner_account_id, item_key, "
                                "title, kind, fixity, execution_status, plan_status, leg_key, "
                                "day_index, time_basis, start_minute, end_minute, "
                                "duration_minutes, version, created_at, updated_at) "
                                "VALUES (:id, :tid, :pid, :sid, :aid, :key, :title, "
                                "'SINGLE_PLACE', 'FLEXIBLE', 'PLANNED', 'SCHEDULED', :leg, "
                                "1, 'RELATIVE_DAY', 600, 630, 30, 1, :now, :now)"
                            ),
                            rows,
                        )
                finally:
                    await mig_engine.dispose()

                r_a, r_b = await asyncio.gather(
                    _post_cmd(
                        client,
                        tok,
                        op_id="cap-race-a",
                        command_type="schedule.item.create",
                        entity_id=uuid4(),
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "item_key": "race-item-a",
                            "title": "Race A",
                            "leg_key": leg1_key,
                            "day_index": 1,
                            "time_basis": "RELATIVE_DAY",
                            "local_time": "11:00:00",
                            "duration_minutes": 30,
                        },
                    ),
                    _post_cmd(
                        client,
                        tok,
                        op_id="cap-race-b",
                        command_type="schedule.item.create",
                        entity_id=uuid4(),
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "item_key": "race-item-b",
                            "title": "Race B",
                            "leg_key": leg1_key,
                            "day_index": 1,
                            "time_basis": "RELATIVE_DAY",
                            "local_time": "12:00:00",
                            "duration_minutes": 30,
                        },
                    ),
                )
                assert sorted((r_a.status_code, r_b.status_code)) == [201, 422], (
                    f"r_a={r_a.status_code} {r_a.text} | r_b={r_b.status_code} {r_b.text}"
                )
                rejected = r_a if r_a.status_code == 422 else r_b
                assert "SCHEDULE_ITEM_LIMIT_EXCEEDED" in rejected.text

                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.connect() as conn:
                        active_cnt = await conn.scalar(
                            text(
                                "SELECT count(*) FROM public.schedule_items "
                                "WHERE trip_id = :tid AND deleted_at IS NULL"
                            ),
                            {"tid": trip_id},
                        )
                        assert active_cnt == 1000
                        # Clear seeded rows so fault injection tests can create fresh bookings/items
                        await conn.execute(text("DELETE FROM public.schedule_items"))
                    async with mig_engine.begin() as conn:
                        await conn.execute(text("DELETE FROM public.schedule_items"))
                finally:
                    await mig_engine.dispose()

                # 2. Injected Audit failure inside real PG17 tx MUST roll back ALL domain writes!
                orig_audit_record = AuditWriter.record

                async def _boom_audit(
                    self_aw: AuditWriter, session: AsyncSession, event: AuditEventInput
                ) -> Any:
                    _ = (self_aw, session, event)
                    raise RuntimeError("injected audit fault")

                monkeypatch.setattr(AuditWriter, "record", _boom_audit)
                bk_fail_id = uuid4()
                r_audit_fail = await _post_cmd(
                    client,
                    tok,
                    op_id="fault-audit-bk",
                    command_type="booking.upsert",
                    entity_id=bk_fail_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "bk-should-rollback",
                        "title": "Rollback Hotel",
                        "is_hard_booking": True,
                        "target_kind": "LEG",
                        "target_id": leg1_key,
                        "scheduled_day": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-20",
                        "local_time": "14:00:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                        "source_amount_minor": "25000",
                        "source_currency": "JPY",
                        "free_cancellation_deadline_utc": "2026-12-18T12:00:00Z",
                    },
                )
                assert r_audit_fail.status_code == 500
                monkeypatch.setattr(AuditWriter, "record", orig_audit_record)

                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.connect() as conn:
                        assert (
                            await conn.scalar(
                                text("SELECT count(*) FROM public.bookings WHERE id = :id"),
                                {"id": bk_fail_id},
                            )
                            == 0
                        )
                        assert (
                            await conn.scalar(
                                text("SELECT count(*) FROM public.schedule_items"),
                            )
                            == 0
                        )
                        assert (
                            await conn.scalar(
                                text("SELECT count(*) FROM public.budget_booking_commitments"),
                            )
                            == 0
                        )
                        assert (
                            await conn.scalar(
                                text("SELECT count(*) FROM public.outbox_messages"),
                            )
                            == 0
                        )
                        assert (
                            await conn.scalar(
                                text(
                                    "SELECT count(*) FROM public.sync_changes "
                                    "WHERE origin_operation_id = 'fault-audit-bk'"
                                )
                            )
                            == 0
                        )
                finally:
                    await mig_engine.dispose()

                # 3. Injected Outbox failure inside real PG17 tx MUST roll back ALL domain writes!
                orig_outbox_enqueue = OutboxWriter.enqueue

                async def _boom_outbox(
                    self_ow: OutboxWriter,
                    session: AsyncSession,
                    message: OutboxMessageInput,
                ) -> Any:
                    _ = (self_ow, session, message)
                    raise RuntimeError("injected outbox fault")

                monkeypatch.setattr(OutboxWriter, "enqueue", _boom_outbox)
                cl_fail_id = uuid4()
                r_outbox_fail = await _post_cmd(
                    client,
                    tok,
                    op_id="fault-outbox-cl",
                    command_type="checklist.item.create",
                    entity_id=cl_fail_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "title": "Should Rollback Checklist",
                        "due_date": "2026-12-25",
                    },
                )
                assert r_outbox_fail.status_code == 500
                monkeypatch.setattr(OutboxWriter, "enqueue", orig_outbox_enqueue)

                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.connect() as conn:
                        assert (
                            await conn.scalar(
                                text("SELECT count(*) FROM public.checklist_items WHERE id = :id"),
                                {"id": cl_fail_id},
                            )
                            == 0
                        )
                        assert (
                            await conn.scalar(
                                text(
                                    "SELECT count(*) FROM public.sync_changes "
                                    "WHERE origin_operation_id = 'fault-outbox-cl'"
                                )
                            )
                            == 0
                        )
                        assert (
                            await conn.scalar(
                                text(
                                    "SELECT count(*) FROM public.audit_events "
                                    "WHERE operation_id = 'fault-outbox-cl'"
                                )
                            )
                            == 0
                        )
                finally:
                    await mig_engine.dispose()
    finally:
        await _cleanup_b2_and_all(migrator_db_url)


async def test_b2_booking_finance_privacy_checklist_outbox_and_b1_f1_f7_persistence_db(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """B2-BOOK-01 / B2-CHECK-01 / B2-PREVIEW-01 / B2-EFFECTS-01: real PG17 E2E verification."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b2_and_all(migrator_db_url)

    now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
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
            tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b2-fin",
                session_id="pg-b2-sess-fin",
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
                acct_id_str, _ = await _bootstrap_user(
                    client,
                    token=tok,
                    device_id="pg-b2-dev-fin",
                    display_name="Fin Owner",
                    preferred_currency="JPY",
                )
                acct_id = UUID(acct_id_str)
                trip_id, plan_id, _budget_id, leg1_key, _leg2_key = await _create_planning_trip_v3(
                    client, tok, now=now, prefix="fin"
                )

                # Confirm InitialTargetBaseline once (immutable!).
                r_budget0 = await client.get(f"/api/v1/trips/{trip_id}/budget", headers=hdr)
                assert r_budget0.status_code == 200
                b0 = r_budget0.json()
                assert b0["initial_target_baseline"]["status"] == "SET"
                baseline_minor = b0["initial_target_baseline"]["amount_minor"]
                assert int(baseline_minor) == 49000  # 20000 + 15000 + 14000
                # Find the estimate key for leg1_key
                est_leg1 = next(
                    e["estimate_key"]
                    for e in b0["current_forecast"]["estimates"]
                    if e["source_ref_id"] == leg1_key and int(e["converted_trip_minor"]) == 20000
                )

                # 1. Booking linked to est_leg1 replaces 20000 with 25000 ONCE (no double count!).
                raw_pnr = "RAW-SECRET-PNR-4321"
                bk_id = uuid4()
                r_bk = await _post_cmd(
                    client,
                    tok,
                    op_id="fin-bk-create",
                    command_type="booking.upsert",
                    entity_id=bk_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "bk-hotel-fin",
                        "title": "Shinjuku Grand",
                        "is_hard_booking": True,
                        "target_kind": "LEG",
                        "target_id": leg1_key,
                        "scheduled_day": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-20",
                        "local_time": "14:00:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                        "confirmation_ref": raw_pnr,
                        "source_amount_minor": "25000",
                        "source_currency": "JPY",
                        "linked_estimate_key": est_leg1,
                        "free_cancellation_deadline_utc": "2026-12-18T12:00:00Z",
                    },
                )
                assert r_bk.status_code == 201, r_bk.text
                assert raw_pnr not in r_bk.text

                r_budget1 = await client.get(f"/api/v1/trips/{trip_id}/budget", headers=hdr)
                b1 = r_budget1.json()
                # 25000 (replaced 20000) + 15000 + 14000 = 54000 (NOT 74000!).
                assert b1["current_forecast"]["total_minor"] == "54000"
                assert b1["current_forecast"]["confirmed_bookings_minor"] == "25000"
                assert b1["current_forecast"]["unbooked_estimates_minor"] == "29000"
                assert b1["initial_target_baseline"]["amount_minor"] == baseline_minor
                assert b1["actual_spending"]["total_minor"] == "0"

                # Verify AES-GCM encryption with AAD & zero raw PNR across ALL PG17 tables!
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.connect() as conn:
                        stored_enc = await conn.scalar(
                            text(
                                "SELECT confirmation_ref_encrypted_or_redacted "
                                "FROM public.bookings WHERE id = :id"
                            ),
                            {"id": bk_id},
                        )
                        assert isinstance(stored_enc, str) and stored_enc.startswith("enc:v1:")
                        assert (
                            protector.decrypt(
                                stored_enc,
                                owner_account_id=acct_id,
                                trip_id=trip_id,
                                booking_id=bk_id,
                            )
                            == raw_pnr
                        )
                        with pytest.raises(InvalidTag):
                            protector.decrypt(
                                stored_enc,
                                owner_account_id=uuid4(),
                                trip_id=trip_id,
                                booking_id=bk_id,
                            )
                        for sql in (
                            "SELECT count(*) FROM public.bookings "
                            "WHERE confirmation_ref_redacted LIKE '%4321%' AND "
                            "confirmation_ref_encrypted_or_redacted LIKE '%RAW-SECRET%'",
                            "SELECT count(*) FROM public.sync_changes "
                            "WHERE payload_json::text LIKE '%RAW-SECRET%'",
                            "SELECT count(*) FROM public.idempotency_records "
                            "WHERE response_payload::text LIKE '%RAW-SECRET%'",
                            "SELECT count(*) FROM public.audit_events "
                            "WHERE metadata_json::text LIKE '%RAW-SECRET%'",
                            "SELECT count(*) FROM public.outbox_messages "
                            "WHERE payload_json::text LIKE '%RAW-SECRET%'",
                        ):
                            assert await conn.scalar(text(sql)) == 0, sql
                finally:
                    await mig_engine.dispose()

                # 2. Booking cancel restores linked estimate fallback cleanly (54000 -> 49000).
                r_cancel = await _post_cmd(
                    client,
                    tok,
                    op_id="fin-bk-cancel",
                    command_type="booking.cancel",
                    entity_id=bk_id,
                    base_version=1,
                    now=now,
                    protocol_version=3,
                    payload={"reason": "Plan changed", "remove_linked_schedule_items": True},
                )
                assert r_cancel.status_code == 200, r_cancel.text
                r_budget2 = await client.get(f"/api/v1/trips/{trip_id}/budget", headers=hdr)
                b2 = r_budget2.json()
                assert b2["current_forecast"]["total_minor"] == "49000"
                assert b2["current_forecast"]["confirmed_bookings_minor"] == "0"
                assert b2["current_forecast"]["unbooked_estimates_minor"] == "49000"
                assert b2["initial_target_baseline"]["amount_minor"] == baseline_minor

                # 3. Included-in-main-ticket transit rejects booking creation with 422.
                r_plan_fin = await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)
                assert r_plan_fin.status_code == 200
                actual_transit_key = r_plan_fin.json()["inter_leg_transits"][0]["transit_key"]
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.begin() as conn:
                        await conn.execute(
                            text(
                                "UPDATE public.inter_leg_transits "
                                "SET included_in_main_ticket = true "
                                "WHERE plan_id = :pid AND transit_key = :tk"
                            ),
                            {"pid": plan_id, "tk": actual_transit_key},
                        )
                finally:
                    await mig_engine.dispose()

                r_incl = await _post_cmd(
                    client,
                    tok,
                    op_id="fin-bk-incl-reject",
                    command_type="booking.upsert",
                    entity_id=uuid4(),
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "bk-incl-bad",
                        "title": "Duplicate Included Rail",
                        "is_hard_booking": True,
                        "target_kind": "TRANSIT",
                        "target_id": actual_transit_key,
                        "scheduled_day": 4,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-23",
                        "local_time": "09:00:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 140,
                        "source_amount_minor": "14000",
                        "source_currency": "JPY",
                    },
                )
                assert r_incl.status_code == 422
                assert "BOOKING_LINKED_TO_INCLUDED_TRANSIT" in r_incl.text

                # 4. Checklist independence, past-milestone skip, future outbox, schedules off.
                cl_past = uuid4()
                cl_future = uuid4()
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="cl-past",
                        command_type="checklist.item.create",
                        entity_id=cl_past,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "title": "Past Due Task",
                            "due_date": "2026-12-10",
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="cl-future",
                        command_type="checklist.item.create",
                        entity_id=cl_future,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "title": "Future Visa Check",
                            "due_date": "2026-12-19",
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="cl-future-done",
                        command_type="checklist.item.set_status",
                        entity_id=cl_future,
                        base_version=1,
                        now=now,
                        protocol_version=3,
                        payload={"status": "DONE"},
                    )
                ).status_code == 200

                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.connect() as conn:
                        past_outbox = await conn.scalar(
                            text(
                                "SELECT count(*) FROM public.outbox_messages "
                                "WHERE aggregate_id = :aid"
                            ),
                            {"aid": str(cl_past)},
                        )
                        assert past_outbox == 0
                        future_events = list(
                            (
                                await conn.execute(
                                    text(
                                        "SELECT event_type, status, dedup_key "
                                        "FROM public.outbox_messages "
                                        "WHERE aggregate_id = :aid ORDER BY created_at, event_type"
                                    ),
                                    {"aid": str(cl_future)},
                                )
                            ).all()
                        )
                        event_map = {r[0]: (r[1], r[2]) for r in future_events}
                        assert "reminder.checklist.scheduled" in event_map
                        assert event_map["reminder.checklist.scheduled"][0] == "CANCELLED"
                        assert "gen1" in event_map["reminder.checklist.scheduled"][1]
                        assert "reminder.checklist.cancelled" in event_map
                        assert event_map["reminder.checklist.cancelled"][0] == "PENDING"
                        assert "gen2" in event_map["reminder.checklist.cancelled"][1]

                        # All 4 B0 job_schedules MUST remain enabled=false in B2!
                        sched_rows = (
                            await conn.execute(
                                text("SELECT schedule_key, enabled FROM public.job_schedules")
                            )
                        ).all()
                        assert len(sched_rows) == 4
                        assert all(r[1] is False for r in sched_rows), sched_rows
                finally:
                    await mig_engine.dispose()

                # 5. B1 F1-F7 persistence round-trip (F6 seconds, F1 DST fold, Today read-only).
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.begin() as conn:
                        await conn.execute(
                            text(
                                "UPDATE public.trips "
                                "SET start_at_utc = :s, end_at_utc = :e WHERE id = :tid"
                            ),
                            {
                                "s": datetime(2026, 12, 10, 0, 0, 0, tzinfo=UTC),
                                "e": datetime(2026, 12, 25, 0, 0, 0, tzinfo=UTC),
                                "tid": trip_id,
                            },
                        )
                finally:
                    await mig_engine.dispose()

                s1_id = uuid4()
                s2_id = uuid4()
                dst_id = uuid4()
                for op_k, eid, ikey, title, ldate, ltime, tz_name, amb in (
                    (
                        "f6-s1",
                        s1_id,
                        "it-sec-05",
                        "Earlier Seconds",
                        "2026-12-20",
                        "10:00:05",
                        "Asia/Tokyo",
                        None,
                    ),
                    (
                        "f6-s2",
                        s2_id,
                        "it-sec-45",
                        "Anchor Seconds",
                        "2026-12-20",
                        "10:00:45",
                        "Asia/Tokyo",
                        None,
                    ),
                    (
                        "f1-dst",
                        dst_id,
                        "it-dst-fold",
                        "NYC Fold Visit",
                        "2026-11-01",
                        "01:45:00",
                        "America/New_York",
                        "EARLIER",
                    ),
                ):
                    pl: dict[str, Any] = {
                        "trip_id": str(trip_id),
                        "item_key": ikey,
                        "title": title,
                        "leg_key": leg1_key,
                        "day_index": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": ldate,
                        "local_time": ltime,
                        "iana_timezone": tz_name,
                        "duration_minutes": 30,
                    }
                    if amb is not None:
                        pl["ambiguous_policy"] = amb
                    r_cr = await _post_cmd(
                        client,
                        tok,
                        op_id=op_k,
                        command_type="schedule.item.create",
                        entity_id=eid,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload=pl,
                    )
                    assert r_cr.status_code == 201, r_cr.text

                # F6 check: ripple shift anchored at 10:00:45 MUST NOT shift 10:00:05!
                r_f6 = await client.post(
                    f"/api/v1/trips/{trip_id}/schedule/ripple-shift/preview",
                    json={
                        "request": {
                            "anchor_item_id": "it-sec-45",
                            "delta_minutes": 20,
                            "scope_leg_id": leg1_key,
                            "scope_day_index": 1,
                        }
                    },
                    headers=hdr,
                )
                assert r_f6.status_code == 200, r_f6.text
                shifted_ids = [s["item_id"] for s in r_f6.json()["shifted_items"]]
                assert "it-sec-45" in shifted_ids
                assert "it-sec-05" not in shifted_ids

                # F1 check: NYC DST fold persisted with fold=0 and offset=-14400 (EDT)
                r_sched_f = await client.get(f"/api/v1/trips/{trip_id}/schedule", headers=hdr)
                dst_row = next(
                    it for it in r_sched_f.json()["items"] if it["item_key"] == "it-dst-fold"
                )
                assert dst_row["fold"] == 0
                assert dst_row["offset_seconds"] == -14400
                assert dst_row["local_time"] == "01:45:00"

                # GET /today evaluates effective_trip_state=ACTIVE while DB stays PLANNING!
                r_today = await client.get(
                    f"/api/v1/trips/{trip_id}/today?device_timezone=Asia/Tokyo", headers=hdr
                )
                assert r_today.status_code == 200
                assert r_today.json()["stored_trip_state"] == "PLANNING"
                assert r_today.json()["effective_trip_state"] == "ACTIVE"

                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.connect() as conn:
                        db_status = await conn.scalar(
                            text("SELECT status FROM public.trips WHERE id = :tid"),
                            {"tid": trip_id},
                        )
                        assert db_status == "PLANNING"
                finally:
                    await mig_engine.dispose()
    finally:
        await _cleanup_b2_and_all(migrator_db_url)


async def test_b2_sync_v3_postgres_safe_xmin_concurrent_commits_replay_and_v1_v2_compat_db(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """B2-SYNC-01 / B2-SYNC-02 / B2-REPLAY-01: PG17 safe_xmin, 410 guard, JCS v3, replay."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b2_and_all(migrator_db_url)

    now = datetime(2026, 12, 14, 13, 0, 0, tzinfo=UTC)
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
                booking_ref_encryption_key=_TEST_KEY_HEX,
            )
            app = create_app(settings, clock=clock)
            tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b2-syncv3",
                session_id="pg-b2-sess-syncv3",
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
                acct_id_str, _ = await _bootstrap_user(
                    client,
                    token=tok,
                    device_id="pg-b2-dev-syncv3",
                    display_name="SyncV3 Owner",
                    preferred_currency="JPY",
                )
                acct_id = UUID(acct_id_str)
                trip_id, _plan_id, _budget_id, leg1_key, _ = await _create_planning_trip_v3(
                    client, tok, now=now, prefix="sv3"
                )
                trip_id_2, _plan_id_2, _budget_id_2, leg1_key_2, _ = await _create_planning_trip_v3(
                    client, tok, now=now, prefix="sv3b"
                )
                scope_id = f"trip:{trip_id}"

                # Capture baseline v3 cursor after trip setup.
                r_init = await client.get(
                    "/api/v1/sync/changes?protocol_version=3&cursor=v3:0:0&limit=200",
                    headers=hdr,
                )
                assert r_init.status_code == 200
                cur_after_setup = r_init.json()["next_cursor"]
                assert cur_after_setup.startswith("v3:")

                # 1. Real PG17 safe_xmin reversed-commit test for protocol_version=3:
                # Open Tx1 with an assigned xid8 inserting checklist_item + sync_changes,
                # commit Tx2 (schedule.item.create) with higher xid8, verify v3 pull holds Tx2
                # until Tx1 commits, then streams BOTH in (commit_xid ASC, change_seq ASC)!
                tx1_engine = create_async_db_engine(
                    app_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                tx1_factory = create_session_factory(tx1_engine)
                cl_tx1_id = uuid4()
                si_tx2_id = uuid4()
                try:
                    async with SqlAlchemyUnitOfWork(
                        tx1_factory,
                        actor_context=DbActorContext(
                            actor_id=f"acct:{acct_id}",
                            actor_type=ActorType.ACCOUNT,
                            account_id=acct_id,
                        ),
                    ) as tx1_uow:
                        tx1_xid = int(
                            await tx1_uow.session.scalar(
                                text("SELECT pg_current_xact_id()::text::bigint")
                            )
                        )
                        await tx1_uow.session.execute(
                            text(
                                "INSERT INTO public.checklist_items "
                                "(id, trip_id, scope_id, owner_account_id, title, status, "
                                "version, created_at, updated_at) "
                                "VALUES (:id, :tid, :sid, :aid, 'Tx1 Older Xid Task', "
                                "'NOT_STARTED', 1, :now, :now)"
                            ),
                            {
                                "id": cl_tx1_id,
                                "tid": trip_id,
                                "sid": scope_id,
                                "aid": acct_id,
                                "now": now,
                            },
                        )
                        await tx1_uow.session.execute(
                            text(
                                "INSERT INTO public.sync_changes "
                                "(scope_id, entity_type, entity_id, change_type, entity_version, "
                                "origin_operation_id, payload_json, occurred_at) "
                                "VALUES (:sid, 'checklist_item', :eid, 'UPSERT', 1, "
                                "'op-v3-tx1-older', CAST(:pl AS jsonb), :now)"
                            ),
                            {
                                "sid": scope_id,
                                "eid": cl_tx1_id,
                                "pl": '{"id":"'
                                + str(cl_tx1_id)
                                + '","title":"Tx1 Older Xid Task"}',
                                "now": now,
                            },
                        )

                        # Commit Tx2 via HTTP on a second trip while Tx1 is still open!
                        r_tx2 = await _post_cmd(
                            client,
                            tok,
                            op_id="op-v3-tx2-newer",
                            command_type="schedule.item.create",
                            entity_id=si_tx2_id,
                            base_version=0,
                            now=now,
                            protocol_version=3,
                            payload={
                                "trip_id": str(trip_id_2),
                                "item_key": "it-tx2",
                                "title": "Tx2 Newer Xid Item",
                                "leg_key": leg1_key_2,
                                "day_index": 1,
                                "time_basis": "FIXED_LOCAL",
                                "local_date": "2026-12-20",
                                "local_time": "09:30:00",
                                "iana_timezone": "Asia/Tokyo",
                                "duration_minutes": 45,
                            },
                        )
                        assert r_tx2.status_code == 201, r_tx2.text

                        # Pull on v3 while Tx1 is open -> Tx2 MUST NOT be returned yet!
                        r_held = await client.get(
                            "/api/v1/sync/changes",
                            params={"protocol_version": 3, "cursor": cur_after_setup},
                            headers=hdr,
                        )
                        assert r_held.status_code == 200
                        assert r_held.json()["changes"] == []
                        assert r_held.json()["next_cursor"] == cur_after_setup

                        # Now commit Tx1!
                        await tx1_uow.commit()
                finally:
                    await tx1_engine.dispose()

                # Pull on v3 after Tx1 commits -> Tx1 arrives BEFORE Tx2, and multi-entity Tx2
                # rows share exact commit_xid + origin_operation_id!
                r_rel = await client.get(
                    "/api/v1/sync/changes",
                    params={"protocol_version": 3, "cursor": cur_after_setup, "limit": 50},
                    headers=hdr,
                )
                assert r_rel.status_code == 200
                rel_changes = r_rel.json()["changes"]
                assert rel_changes[0]["origin_operation_id"] == "op-v3-tx1-older"
                tx2_changes = [
                    c for c in rel_changes if c["origin_operation_id"] == "op-v3-tx2-newer"
                ]
                assert {c["entity_type"] for c in tx2_changes} == {"schedule_item", "trip_plan"}
                tx1_cur_xid = int(rel_changes[0]["cursor"].split(":")[1])
                tx2_cur_xids = {int(c["cursor"].split(":")[1]) for c in tx2_changes}
                assert tx1_cur_xid == tx1_xid
                assert len(tx2_cur_xids) == 1
                assert next(iter(tx2_cur_xids)) > tx1_xid

                # 2. Real PG17 410 silent-skip guard for non-zero v1 and v2 cursors on v3.
                for foreign_cur in (f"{tx1_xid}:1", f"v2:{tx1_xid}:1"):
                    r_410 = await client.get(
                        "/api/v1/sync/changes",
                        params={
                            "protocol_version": 3,
                            "cursor": foreign_cur,
                            "control_cursor": "0:0",
                        },
                        headers=hdr,
                    )
                    assert r_410.status_code == 410
                    p410 = r_410.json()
                    assert p410["code"] == "SYNC_CURSOR_EXPIRED"
                    assert p410["resync_required"] is True
                    assert p410["min_retained_cursor"].startswith("v3:")
                    assert len(p410["entitlement_events"]) >= 1
                    assert p410["next_control_cursor"] != "0:0"

                # 3. Real PG17 lost-ACK replay across writes AND compacted-row fallback.
                bk_rep_id = uuid4()
                raw_pnr = "PG-REPLAY-SECRET-8888"
                bk_payload = {
                    "trip_id": str(trip_id),
                    "booking_key": "bk-pg-replay",
                    "title": "PG Replay Hotel V1",
                    "is_hard_booking": True,
                    "target_kind": "LEG",
                    "target_id": leg1_key,
                    "scheduled_day": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-20",
                    "local_time": "15:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                    "confirmation_ref": raw_pnr,
                }
                r_bk_c = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-op-bk-v1",
                    command_type="booking.upsert",
                    entity_id=bk_rep_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload=bk_payload,
                )
                assert r_bk_c.status_code == 201

                r_bk_u = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-op-bk-v2",
                    command_type="booking.upsert",
                    entity_id=bk_rep_id,
                    base_version=1,
                    now=now,
                    protocol_version=3,
                    payload={**bk_payload, "title": "PG Replay Hotel V2"},
                )
                assert r_bk_u.status_code == 200

                # Replay original op before compaction -> exact V1 snapshot + committed_version=1
                r_rep_a = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-op-bk-v1",
                    command_type="booking.upsert",
                    entity_id=bk_rep_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload=bk_payload,
                )
                assert r_rep_a.status_code == 200
                assert raw_pnr not in r_rep_a.text
                rep_a = r_rep_a.json()
                assert rep_a["replayed"] is True
                assert rep_a["version"] == 1
                aff_a = {e["entity_type"]: e for e in rep_a["affected_entities"]}
                assert aff_a["booking"]["committed_version"] == 1
                assert aff_a["booking"]["snapshot"]["title"] == "PG Replay Hotel V1"

                # Compact sync_changes rows in real PG17 -> live RLS fallback keeps version=1!
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.begin() as conn:
                        await conn.execute(
                            text(
                                "DELETE FROM public.sync_changes "
                                "WHERE origin_operation_id = 'pg-op-bk-v1'"
                            )
                        )
                finally:
                    await mig_engine.dispose()

                r_rep_b = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-op-bk-v1",
                    command_type="booking.upsert",
                    entity_id=bk_rep_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload=bk_payload,
                )
                assert r_rep_b.status_code == 200
                assert raw_pnr not in r_rep_b.text
                rep_b = r_rep_b.json()
                assert rep_b["replayed"] is True
                assert rep_b["version"] == 1
                aff_b = {e["entity_type"]: e for e in rep_b["affected_entities"]}
                assert aff_b["booking"]["committed_version"] == 1
                assert aff_b["booking"]["snapshot"]["title"] == "PG Replay Hotel V2"
                assert aff_b["booking"]["snapshot"]["confirmation_ref_redacted"] == "***8888"

                # 4. Real PG17 v1, v2, and v3 consistent REPEATABLE READ snapshots + JCS checksums!
                sn1 = (
                    await client.get("/api/v1/sync/snapshot?protocol_version=1", headers=hdr)
                ).json()
                assert sn1["checksum_sha256"] == compute_snapshot_checksum(
                    snapshot_cursor=sn1["snapshot_cursor"],
                    authorized_scopes=sn1["authorized_scopes"],
                    items=sn1["items"],
                    tombstones=sn1["tombstones"],
                )
                assert sn1["bookings"] is None

                sn2 = (
                    await client.get("/api/v1/sync/snapshot?protocol_version=2", headers=hdr)
                ).json()
                assert sn2["checksum_sha256"] == compute_snapshot_checksum_v2(
                    snapshot_cursor=sn2["snapshot_cursor"],
                    authorized_scopes=sn2["authorized_scopes"],
                    items=sn2["items"],
                    tombstones=sn2["tombstones"],
                    candidate_routes=sn2["candidate_routes"],
                    candidate_route_tombstones=sn2["candidate_route_tombstones"],
                    trip_plans=sn2["trip_plans"],
                    trip_budgets=sn2["trip_budgets"],
                    places=sn2["places"],
                    wishlist_items=sn2["wishlist_items"],
                    wishlist_item_tombstones=sn2["wishlist_item_tombstones"],
                )
                assert sn2["bookings"] is None

                r_sn3 = await client.get("/api/v1/sync/snapshot?protocol_version=3", headers=hdr)
                assert r_sn3.status_code == 200
                assert raw_pnr not in r_sn3.text
                sn3 = r_sn3.json()
                assert sn3["protocol_version"] == 3
                assert sn3["snapshot_cursor"].startswith("v3:")
                assert len(sn3["bookings"]) == 1
                assert len(sn3["schedule_items"]) == 2
                assert len(sn3["checklist_items"]) == 1
                assert sn3["checksum_sha256"] == compute_snapshot_checksum_v3(
                    snapshot_cursor=sn3["snapshot_cursor"],
                    authorized_scopes=sn3["authorized_scopes"],
                    items=sn3["items"],
                    tombstones=sn3["tombstones"],
                    candidate_routes=sn3["candidate_routes"],
                    candidate_route_tombstones=sn3["candidate_route_tombstones"],
                    trip_plans=sn3["trip_plans"],
                    trip_budgets=sn3["trip_budgets"],
                    places=sn3["places"],
                    wishlist_items=sn3["wishlist_items"],
                    wishlist_item_tombstones=sn3["wishlist_item_tombstones"],
                    bookings=sn3["bookings"],
                    booking_tombstones=sn3["booking_tombstones"],
                    schedule_items=sn3["schedule_items"],
                    schedule_item_tombstones=sn3["schedule_item_tombstones"],
                    trip_lodgings=sn3["trip_lodgings"],
                    trip_lodging_tombstones=sn3["trip_lodging_tombstones"],
                    checklist_items=sn3["checklist_items"],
                    checklist_item_tombstones=sn3["checklist_item_tombstones"],
                )
    finally:
        await _cleanup_b2_and_all(migrator_db_url)
