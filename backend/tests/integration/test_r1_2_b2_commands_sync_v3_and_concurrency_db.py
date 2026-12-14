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
                for op_k, eid, ikey, title, ldate, ltime, tz_name, amb, allow_nr in (
                    (
                        "f6-s1",
                        s1_id,
                        "it-sec-05",
                        "Earlier Seconds",
                        "2026-12-20",
                        "10:00:05",
                        "Asia/Tokyo",
                        None,
                        False,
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
                        True,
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
                        False,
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
                    if allow_nr:
                        # First prove overlapping create WITHOUT allow_needs_review fails closed!
                        r_rej = await _post_cmd(
                            client,
                            tok,
                            op_id=f"{op_k}-rej",
                            command_type="schedule.item.create",
                            entity_id=uuid4(),
                            base_version=0,
                            now=now,
                            protocol_version=3,
                            payload=pl,
                        )
                        assert r_rej.status_code == 422, r_rej.text
                        assert "SCHEDULE_OVERLAP_OR_TRAVEL_GAP" in r_rej.text
                        pl = {**pl, "allow_needs_review": True}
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


async def test_b2_review_findings_f1_to_f4_end_to_end_postgres_db(
    app_db_url: str,
    migrator_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real PG17 + HTTP regression proof for independent R1.2-B2 review findings F1-F4."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b2_and_all(migrator_db_url)

    now = datetime(2026, 12, 14, 14, 0, 0, tzinfo=UTC)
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
                subject="pg-b2-f1-f4",
                session_id="pg-b2-sess-f1-f4",
                iat=now,
                exp=now + timedelta(hours=1),
            )
            hdr = {"Authorization": f"Bearer {tok}"}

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
                    device_id="pg-b2-dev-f1-f4",
                    display_name="Review Fix Owner",
                    preferred_currency="JPY",
                )
                acct_id = UUID(acct_id_str)
                trip_id, plan_id, budget_id, leg1_key, leg2_key = await _create_planning_trip_v3(
                    client, tok, now=now, prefix="f14"
                )
                scope_id = f"trip:{trip_id}"

                # Seed two real PG17 places (place1 with Mon 06:00-17:00 hours; place2 unknown),
                # wishlist items, scheduled Day-2 DayTrip (return 18:00), unscheduled DayTrip,
                # and an unbooked LOCAL_TRANSIT estimate (3,000 JPY) on leg1_key.
                p1_id = uuid4()
                p2_id = uuid4()
                wl1_id = uuid4()
                wl2_id = uuid4()
                r_p1 = await _post_cmd(
                    client,
                    tok,
                    op_id="f14-p1",
                    command_type="place.create_manual",
                    entity_id=p1_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "display_name": "Senso-ji Temple",
                        "city": "Tokyo",
                        "country_code": "JP",
                        "iana_timezone": "Asia/Tokyo",
                        "category": "sightseeing",
                        "opening_hours": {
                            "weekly": {
                                "mon": "06:00-17:00",
                                "tue": "06:00-17:00",
                                "thu": "06:00-17:00",
                            }
                        },
                    },
                )
                assert r_p1.status_code == 201, r_p1.text

                r_p2 = await _post_cmd(
                    client,
                    tok,
                    op_id="f14-p2",
                    command_type="place.create_manual",
                    entity_id=p2_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "display_name": "Meiji Jingu Shrine",
                        "city": "Tokyo",
                        "country_code": "JP",
                        "iana_timezone": "Asia/Tokyo",
                        "category": "sightseeing",
                    },
                )
                assert r_p2.status_code == 201, r_p2.text

                for op_k, wid, pid, prio in (
                    ("f14-wl1", wl1_id, p1_id, "MUST_GO"),
                    ("f14-wl2", wl2_id, p2_id, "BACKUP"),
                ):
                    r_wl = await _post_cmd(
                        client,
                        tok,
                        op_id=op_k,
                        command_type="wishlist.upsert",
                        entity_id=wid,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "place_id": str(pid),
                            "priority": prio,
                            "leg_assignments": {leg1_key: "UNSCHEDULED"},
                        },
                    )
                    assert r_wl.status_code == 201, r_wl.text

                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.begin() as conn:
                        fx_id = await conn.scalar(
                            text(
                                "SELECT id FROM public.fx_rate_snapshots "
                                "WHERE trip_id = :tid LIMIT 1"
                            ),
                            {"tid": trip_id},
                        )
                        assert fx_id is not None
                        # Add scheduled Day-2 DayTrip (return 18:00) + unscheduled DayTrip
                        await conn.execute(
                            text(
                                "INSERT INTO public.day_trip_destinations "
                                "(id, plan_id, trip_id, scope_id, owner_account_id, day_trip_key, "
                                "base_leg_key, city_code, country_code, scheduled_day, "
                                "return_minute_of_day, place_ids_json, estimated_minor, notes, "
                                "created_at, updated_at) "
                                "VALUES "
                                "(:id1, :pid, :tid, :sid, :aid, 'dt-nikko', :leg, 'NIK', 'JP', "
                                "2, 1080, '[]'::jsonb, 5000, '', :now, :now), "
                                "(:id2, :pid, :tid, :sid, :aid, 'dt-kamakura-unsched', :leg, "
                                "'KAM', 'JP', NULL, 1080, '[]'::jsonb, 3000, '', :now, :now)"
                            ),
                            {
                                "id1": uuid4(),
                                "id2": uuid4(),
                                "pid": plan_id,
                                "tid": trip_id,
                                "sid": scope_id,
                                "aid": acct_id,
                                "leg": leg1_key,
                                "now": now,
                            },
                        )
                        # Add active unbooked LOCAL_TRANSIT estimate (3,000 JPY) on leg1_key
                        await conn.execute(
                            text(
                                "INSERT INTO public.budget_estimate_items "
                                "(id, budget_state_id, trip_id, scope_id, owner_account_id, "
                                "estimate_key, level, source_ref_id, category, unit_basis, "
                                "unit_amount_minor, days_applied, nights_applied, room_capacity, "
                                "vehicle_capacity, trips_count, source_amount_minor, "
                                "source_currency, converted_trip_minor, trip_currency, "
                                "currency_registry_version, fx_snapshot_id, "
                                "included_in_main_ticket, country_code, is_reentry_surcharge, "
                                "is_active, notes, created_at, updated_at) "
                                "VALUES "
                                "(:id, :bid, :tid, :sid, :aid, 'est-local-tyo', "
                                "'DESTINATION_MAIN_STOP', :leg, 'LOCAL_TRANSIT', 'GROUP_FLAT', "
                                "3000, 1, 0, 1, 1, 1, 3000, 'JPY', 3000, 'JPY', "
                                "'iso4217-subset/v1', :fxid, false, 'JP', false, true, '', "
                                ":now, :now)"
                            ),
                            {
                                "id": uuid4(),
                                "bid": budget_id,
                                "tid": trip_id,
                                "sid": scope_id,
                                "aid": acct_id,
                                "leg": leg1_key,
                                "fxid": fx_id,
                                "now": now,
                            },
                        )
                finally:
                    await mig_engine.dispose()

                # Baseline=49,000; Forecast=49,000 + 3,000 = 52,000
                b0 = (await client.get(f"/api/v1/trips/{trip_id}/budget", headers=hdr)).json()
                assert b0["initial_target_baseline"]["amount_minor"] == "49000"
                assert b0["current_forecast"]["total_minor"] == "52000"

                # --------------------------------------------------------------
                # F1 on real PG17: create/update/hard-booking/closed-hours/unknown
                # --------------------------------------------------------------
                si1_id = uuid4()
                r_si1 = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f1-si1",
                    command_type="schedule.item.create",
                    entity_id=si1_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "item_key": "pg-it-1",
                        "title": "Senso-ji Morning",
                        "leg_key": leg1_key,
                        "day_index": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-21",
                        "local_time": "10:00:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                        "place_id": str(p1_id),
                    },
                )
                assert r_si1.status_code == 201, r_si1.text

                # Overlapping create rejected 422 + zero DB row created
                bad_ov_id = uuid4()
                r_ov = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f1-overlap",
                    command_type="schedule.item.create",
                    entity_id=bad_ov_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "item_key": "pg-it-ov",
                        "title": "Overlapping Walk",
                        "leg_key": leg1_key,
                        "day_index": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-21",
                        "local_time": "10:30:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                    },
                )
                assert r_ov.status_code == 422
                assert "SCHEDULE_OVERLAP_OR_TRAVEL_GAP" in r_ov.json()["blocking_reasons"]

                # Closed hours (18:00 > 17:00) rejected 422
                r_cl = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f1-closed",
                    command_type="schedule.item.create",
                    entity_id=uuid4(),
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "item_key": "pg-it-closed",
                        "title": "Closed Temple",
                        "leg_key": leg1_key,
                        "day_index": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-21",
                        "local_time": "18:00:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                        "place_id": str(p1_id),
                    },
                )
                assert r_cl.status_code == 422
                assert "PLACE_CLOSED" in r_cl.json()["blocking_reasons"]

                # Unknown opening hours (p2) at 12:00 succeeds 201
                si2_id = uuid4()
                r_si2 = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f1-si2",
                    command_type="schedule.item.create",
                    entity_id=si2_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "item_key": "pg-it-2",
                        "title": "Meiji Jingu",
                        "leg_key": leg1_key,
                        "day_index": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-21",
                        "local_time": "12:00:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                        "place_id": str(p2_id),
                    },
                )
                assert r_si2.status_code == 201, r_si2.text

                # Updating si2 to 10:30 rejected 422
                r_u_ov = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f1-upd-ov",
                    command_type="schedule.item.update",
                    entity_id=si2_id,
                    base_version=1,
                    now=now,
                    protocol_version=3,
                    payload={"local_time": "10:30:00"},
                )
                assert r_u_ov.status_code == 422
                assert "SCHEDULE_OVERLAP_OR_TRAVEL_GAP" in r_u_ov.json()["blocking_reasons"]

                # HardBooking 14:00-15:00 + 15m buffer rejects encroaching create
                hb_id = uuid4()
                r_hb = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f1-hb",
                    command_type="booking.upsert",
                    entity_id=hb_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "pg-bk-train",
                        "title": "Reserved Museum Entry",
                        "is_hard_booking": True,
                        "target_kind": "LEG",
                        "target_id": leg1_key,
                        "scheduled_day": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-21",
                        "local_time": "14:00:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                        "check_in_buffer_minutes": 15,
                        "source_amount_minor": "4000",
                        "source_currency": "JPY",
                    },
                )
                assert r_hb.status_code == 201, r_hb.text

                r_hb_enc = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f1-hb-enc",
                    command_type="schedule.item.create",
                    entity_id=uuid4(),
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "item_key": "pg-it-hb-enc",
                        "title": "Encroaching Cafe",
                        "leg_key": leg1_key,
                        "day_index": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-21",
                        "local_time": "13:15:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 45,
                    },
                )
                assert r_hb_enc.status_code == 422
                assert "HARD_BOOKING_ENCROACHMENT" in r_hb_enc.json()["blocking_reasons"]

                # Explicit allow_needs_review=True persists NEEDS_REVIEW & keeps Red in /conflicts
                nr_si_id = uuid4()
                r_nr_cr = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f1-allow-nr",
                    command_type="schedule.item.create",
                    entity_id=nr_si_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "item_key": "pg-it-nr",
                        "title": "Explicit Needs Review",
                        "leg_key": leg1_key,
                        "day_index": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-21",
                        "local_time": "10:30:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 30,
                        "allow_needs_review": True,
                    },
                )
                assert r_nr_cr.status_code == 201, r_nr_cr.text
                cf_res = (
                    await client.get(f"/api/v1/trips/{trip_id}/conflicts", headers=hdr)
                ).json()
                assert any(
                    e["code"] == "SCHEDULE_OVERLAP_OR_TRAVEL_GAP"
                    and "pg-it-nr" in e["affected_item_ids"]
                    for e in cf_res["red_errors"]
                )
                # Move pg-it-nr to 08:00 so it clears cleanly
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-f1-clear-nr",
                        command_type="schedule.item.update",
                        entity_id=nr_si_id,
                        base_version=1,
                        now=now,
                        protocol_version=3,
                        payload={"local_time": "08:00:00"},
                    )
                ).status_code == 200

                # --------------------------------------------------------------
                # F2 on real PG17: forecast delta, receipt, replay, rollback,
                # unknown price, and booked-detach commitment preservation!
                # --------------------------------------------------------------
                # Current forecast: 49k + 3k (local) + 4k (hb) = 56,000 JPY
                b_pre_ts = (await client.get(f"/api/v1/trips/{trip_id}/budget", headers=hdr)).json()
                assert b_pre_ts["current_forecast"]["total_minor"] == "56000"
                plan_rev_ts = (
                    await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)
                ).json()["plan_revision"]
                ts_drop_req = {
                    "from_item_id": "pg-it-1",
                    "to_item_id": "pg-it-2",
                    "planned_mode": "TAXI",
                    "new_mode": "WALK",
                    "planned_duration_minutes": 15,
                    "new_duration_minutes": 30,
                    "planned_cost_minor": "1500",
                    "planned_cost_currency": "JPY",
                    "new_cost_minor": "0",
                    "new_cost_currency": "JPY",
                }
                ts_prev1 = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/schedule/transport-switch/preview",
                        json={"request": ts_drop_req},
                        headers=hdr,
                    )
                ).json()
                assert ts_prev1["cost_delta_vs_planned_minor_str"] == "-1500"
                ts_apply_payload = {
                    "preview_input_hash": ts_prev1["preview_input_hash"],
                    "preview_token": ts_prev1["preview_token"],
                    "rule_set_version": "execution-rules/v1",
                    "request": ts_drop_req,
                }
                r_ts_apply = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f2-ts-drop",
                    command_type="schedule.transport.switch",
                    entity_id=plan_id,
                    base_version=plan_rev_ts,
                    now=now,
                    protocol_version=3,
                    payload=ts_apply_payload,
                )
                assert r_ts_apply.status_code == 200, r_ts_apply.text
                ts_aff = {e["entity_type"]: e for e in r_ts_apply.json()["affected_entities"]}
                assert "trip_budget" in ts_aff
                ts_budget_ver = ts_aff["trip_budget"]["committed_version"]

                b_post_ts = (
                    await client.get(f"/api/v1/trips/{trip_id}/budget", headers=hdr)
                ).json()
                assert b_post_ts["current_forecast"]["total_minor"] == "54500"  # -1,500 JPY!
                assert b_post_ts["initial_target_baseline"]["amount_minor"] == "49000"
                assert b_post_ts["actual_spending"]["total_minor"] == "0"
                assert b_post_ts["current_forecast"]["confirmed_bookings_minor"] == "4000"

                # Lost-ACK replay preserves exact trip_budget committed_version!
                r_ts_replay = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f2-ts-drop",
                    command_type="schedule.transport.switch",
                    entity_id=plan_id,
                    base_version=plan_rev_ts,
                    now=now,
                    protocol_version=3,
                    payload=ts_apply_payload,
                )
                assert r_ts_replay.status_code == 200
                assert r_ts_replay.json()["replayed"] is True
                rep_aff = {e["entity_type"]: e for e in r_ts_replay.json()["affected_entities"]}
                assert rep_aff["trip_budget"]["committed_version"] == ts_budget_ver

                # Injected Audit failure on transport switch MUST roll back budget in real PG17!
                plan_rev_rb = (
                    await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)
                ).json()["plan_revision"]
                ts_rb_req = {
                    "from_item_id": "pg-it-1",
                    "to_item_id": "pg-it-2",
                    "planned_mode": "WALK",
                    "new_mode": "TAXI",
                    "planned_duration_minutes": 30,
                    "new_duration_minutes": 15,
                    "planned_cost_minor": "0",
                    "planned_cost_currency": "JPY",
                    "new_cost_minor": "2500",
                    "new_cost_currency": "JPY",
                }
                ts_prev_rb = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/schedule/transport-switch/preview",
                        json={"request": ts_rb_req},
                        headers=hdr,
                    )
                ).json()
                orig_audit_rec = AuditWriter.record

                async def _boom_audit_f2(
                    self_aw: AuditWriter, session: AsyncSession, event: AuditEventInput
                ) -> Any:
                    _ = (self_aw, session, event)
                    raise RuntimeError("injected audit fault on transport switch")

                monkeypatch.setattr(AuditWriter, "record", _boom_audit_f2)
                r_ts_fail = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f2-ts-rollback",
                    command_type="schedule.transport.switch",
                    entity_id=plan_id,
                    base_version=plan_rev_rb,
                    now=now,
                    protocol_version=3,
                    payload={
                        "preview_input_hash": ts_prev_rb["preview_input_hash"],
                        "preview_token": ts_prev_rb["preview_token"],
                        "rule_set_version": "execution-rules/v1",
                        "request": ts_rb_req,
                    },
                )
                assert r_ts_fail.status_code == 500
                monkeypatch.setattr(AuditWriter, "record", orig_audit_rec)
                b_after_rb = (
                    await client.get(f"/api/v1/trips/{trip_id}/budget", headers=hdr)
                ).json()
                assert b_after_rb["current_forecast"]["total_minor"] == "54500"
                assert b_after_rb["version"] == ts_budget_ver

                # Booked-detach switch keeps booking NEEDS_REVIEW & CONFIRMED commitment intact!
                ts_det_req = {
                    "from_item_id": "pg-it-1",
                    "to_item_id": "pg-it-2",
                    "planned_mode": "TRAIN",
                    "new_mode": "BUS",
                    "planned_duration_minutes": 25,
                    "new_duration_minutes": 40,
                    "new_cost_minor": "1200",
                    "new_cost_currency": "JPY",
                    "inter_leg_booking_id": "pg-bk-train",
                    "confirm_hard_booking_detach": True,
                }
                ts_prev_det = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/schedule/transport-switch/preview",
                        json={"request": ts_det_req},
                        headers=hdr,
                    )
                ).json()
                r_ts_det = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f2-ts-detach",
                    command_type="schedule.transport.switch",
                    entity_id=plan_id,
                    base_version=plan_rev_rb,
                    now=now,
                    protocol_version=3,
                    payload={
                        "preview_input_hash": ts_prev_det["preview_input_hash"],
                        "preview_token": ts_prev_det["preview_token"],
                        "rule_set_version": "execution-rules/v1",
                        "request": ts_det_req,
                    },
                )
                assert r_ts_det.status_code == 200, r_ts_det.text
                b_post_det = (
                    await client.get(f"/api/v1/trips/{trip_id}/budget", headers=hdr)
                ).json()
                assert b_post_det["current_forecast"]["confirmed_bookings_minor"] == "4000"
                assert b_post_det["current_forecast"]["total_minor"] == "55700"  # 54500 + 1200
                bks_det = (
                    await client.get(f"/api/v1/trips/{trip_id}/bookings", headers=hdr)
                ).json()["bookings"]
                assert next(b for b in bks_det if b["booking_key"] == "pg-bk-train")["status"] == (
                    "NEEDS_REVIEW"
                )

                # Unknown new_cost_minor leaves forecast and budget version untouched (no fake 0)
                plan_rev_unk = (
                    await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)
                ).json()["plan_revision"]
                b_ver_pre_unk = b_post_det["version"]
                ts_unk_req = {
                    "from_item_id": "pg-it-1",
                    "to_item_id": "pg-it-2",
                    "planned_mode": "BUS",
                    "new_mode": "PRIVATE_TRANSFER",
                    "planned_duration_minutes": 40,
                    "new_duration_minutes": 20,
                    "planned_cost_minor": "1200",
                    "planned_cost_currency": "JPY",
                }
                ts_prev_unk = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/schedule/transport-switch/preview",
                        json={"request": ts_unk_req},
                        headers=hdr,
                    )
                ).json()
                assert ts_prev_unk["cost_delta_vs_planned_minor_str"] is None
                r_ts_unk = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f2-ts-unknown",
                    command_type="schedule.transport.switch",
                    entity_id=plan_id,
                    base_version=plan_rev_unk,
                    now=now,
                    protocol_version=3,
                    payload={
                        "preview_input_hash": ts_prev_unk["preview_input_hash"],
                        "preview_token": ts_prev_unk["preview_token"],
                        "rule_set_version": "execution-rules/v1",
                        "request": ts_unk_req,
                    },
                )
                assert r_ts_unk.status_code == 200, r_ts_unk.text
                b_post_unk = (
                    await client.get(f"/api/v1/trips/{trip_id}/budget", headers=hdr)
                ).json()
                assert b_post_unk["current_forecast"]["total_minor"] == "55700"
                assert b_post_unk["version"] == b_ver_pre_unk

                # --------------------------------------------------------------
                # F3 on real PG17: DayTrip wrong-day, unscheduled, return window
                # --------------------------------------------------------------
                r_f3_wrong = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f3-wrong-day",
                    command_type="schedule.item.create",
                    entity_id=uuid4(),
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "item_key": "pg-nikko-bad-day",
                        "title": "Nikko Wrong Day",
                        "leg_key": leg1_key,
                        "day_trip_key": "dt-nikko",
                        "day_index": 1,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-21",
                        "local_time": "16:00:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                    },
                )
                assert r_f3_wrong.status_code == 422
                assert "DAY_TRIP_DAY_MISMATCH" in r_f3_wrong.json()["blocking_reasons"]

                r_f3_unsched = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f3-unsched",
                    command_type="schedule.item.create",
                    entity_id=uuid4(),
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "item_key": "pg-kam-unsched",
                        "title": "Kamakura Unscheduled",
                        "leg_key": leg1_key,
                        "day_trip_key": "dt-kamakura-unsched",
                        "day_index": 2,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-22",
                        "local_time": "10:00:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                    },
                )
                assert r_f3_unsched.status_code == 422
                assert "DAY_TRIP_UNSCHEDULED" in r_f3_unsched.json()["blocking_reasons"]

                r_f3_ret = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f3-return-overflow",
                    command_type="schedule.item.create",
                    entity_id=uuid4(),
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "item_key": "pg-nikko-late",
                        "title": "Nikko Past Return",
                        "leg_key": leg1_key,
                        "day_trip_key": "dt-nikko",
                        "day_index": 2,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-22",
                        "local_time": "17:30:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                    },
                )
                assert r_f3_ret.status_code == 422
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_f3_ret.json()["blocking_reasons"]

                # Valid Day-2 Nikko visit (second visit of p1_id on leg1_key for F4!)
                si_nikko_id = uuid4()
                r_f3_ok = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f3-ok",
                    command_type="schedule.item.create",
                    entity_id=si_nikko_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "item_key": "pg-nikko-ok",
                        "title": "Nikko Toshogu",
                        "leg_key": leg1_key,
                        "day_trip_key": "dt-nikko",
                        "day_index": 2,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": "2026-12-22",
                        "local_time": "10:00:00",
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": 60,
                        "place_id": str(p1_id),
                    },
                )
                assert r_f3_ok.status_code == 201, r_f3_ok.text

                # Updating Day-2 Nikko item to Day 1 rejected 422 with zero DB change
                r_f3_u = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f3-u-bad",
                    command_type="schedule.item.update",
                    entity_id=si_nikko_id,
                    base_version=1,
                    now=now,
                    protocol_version=3,
                    payload={"day_index": 1},
                )
                assert r_f3_u.status_code == 422
                assert "DAY_TRIP_DAY_MISMATCH" in r_f3_u.json()["blocking_reasons"]

                # --------------------------------------------------------------
                # F4 on real PG17: multi-visit delete, place swap, leg move
                # --------------------------------------------------------------
                async def _wl_state(wid: UUID) -> tuple[str, dict[str, str], int]:
                    sn = (
                        await client.get("/api/v1/sync/snapshot?protocol_version=3", headers=hdr)
                    ).json()
                    row = next(w for w in sn["wishlist_items"] if w["id"] == str(wid))
                    return row["priority"], row["leg_assignments"], row["version"]

                # Delete Day 1 visit of p1 -> Day 2 survives -> leg1 stays SCHEDULED, MUST_GO!
                r_del1 = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f4-del1",
                    command_type="schedule.item.delete",
                    entity_id=si1_id,
                    base_version=1,
                    now=now,
                    protocol_version=3,
                    payload={"return_to_backup": True},
                )
                assert r_del1.status_code == 200, r_del1.text
                prio1, asgn1, _ = await _wl_state(wl1_id)
                assert prio1 == "MUST_GO"
                assert asgn1[leg1_key] == "SCHEDULED"

                # Delete Day 2 visit (last visit of p1) -> leg1 becomes UNSCHEDULED + BACKUP!
                r_del2 = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f4-del2",
                    command_type="schedule.item.delete",
                    entity_id=si_nikko_id,
                    base_version=1,
                    now=now,
                    protocol_version=3,
                    payload={"return_to_backup": True},
                )
                assert r_del2.status_code == 200, r_del2.text
                prio1b, asgn1b, _ = await _wl_state(wl1_id)
                assert prio1b == "BACKUP"
                assert asgn1b[leg1_key] == "UNSCHEDULED"

                # Replace place on si2 (p2 -> p1): p2 -> UNSCHEDULED, p1 -> SCHEDULED!
                si2_cur_ver = next(
                    it["version"]
                    for it in (
                        await client.get(f"/api/v1/trips/{trip_id}/schedule", headers=hdr)
                    ).json()["items"]
                    if it["id"] == str(si2_id)
                )
                r_rep_p = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f4-replace-place",
                    command_type="schedule.item.update",
                    entity_id=si2_id,
                    base_version=si2_cur_ver,
                    now=now,
                    protocol_version=3,
                    payload={"place_id": str(p1_id)},
                )
                assert r_rep_p.status_code == 200, r_rep_p.text
                _, asgn1c, wl1_v_before_move = await _wl_state(wl1_id)
                _, asgn2c, _ = await _wl_state(wl2_id)
                assert asgn1c[leg1_key] == "SCHEDULED"
                assert asgn2c[leg1_key] == "UNSCHEDULED"

                # Move si2 from leg1_key to leg2_key -> leg1 UNSCHEDULED, leg2 SCHEDULED (1 bump)!
                r_mv = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f4-move-leg",
                    command_type="schedule.item.update",
                    entity_id=si2_id,
                    base_version=si2_cur_ver + 1,
                    now=now,
                    protocol_version=3,
                    payload={
                        "leg_key": leg2_key,
                        "day_index": 4,
                        "local_date": "2026-12-24",
                    },
                )
                assert r_mv.status_code == 200, r_mv.text
                _, asgn1d, wl1_v_after_move = await _wl_state(wl1_id)
                assert asgn1d[leg1_key] == "UNSCHEDULED"
                assert asgn1d[leg2_key] == "SCHEDULED"
                assert wl1_v_after_move == wl1_v_before_move + 1
    finally:
        await _cleanup_b2_and_all(migrator_db_url)


async def test_b2_rereview_f3_execution_window_and_f5_needs_review_postgres_db(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """Real PG17 + HTTP regression proof for re-review findings F3 (execution) and F5."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b2_and_all(migrator_db_url)

    now = datetime(2026, 12, 14, 15, 0, 0, tzinfo=UTC)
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
                subject="pg-b2-rerev-f3-f5",
                session_id="pg-b2-sess-rerev",
                iat=now,
                exp=now + timedelta(hours=1),
            )
            hdr = {"Authorization": f"Bearer {tok}"}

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
                    device_id="pg-b2-dev-rerev",
                    display_name="ReReview PG Owner",
                    preferred_currency="JPY",
                )
                acct_id = UUID(acct_id_str)
                trip_id, plan_id, _budget_id, leg1_key, _leg2_key = await _create_planning_trip_v3(
                    client, tok, now=now, prefix="rerev"
                )
                scope_id = f"trip:{trip_id}"

                # Seed Day-2 DayTrip dt-nikko (return 18:00 Asia/Tokyo)
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.begin() as conn:
                        await conn.execute(
                            text(
                                "INSERT INTO public.day_trip_destinations "
                                "(id, plan_id, trip_id, scope_id, owner_account_id, day_trip_key, "
                                "base_leg_key, city_code, country_code, scheduled_day, "
                                "return_minute_of_day, place_ids_json, estimated_minor, notes, "
                                "created_at, updated_at) "
                                "VALUES (:id, :pid, :tid, :sid, :aid, 'dt-nikko', :leg, "
                                "'NIK', 'JP', 2, 1080, '[]'::jsonb, 5000, '', :now, :now)"
                            ),
                            {
                                "id": uuid4(),
                                "pid": plan_id,
                                "tid": trip_id,
                                "sid": scope_id,
                                "aid": acct_id,
                                "leg": leg1_key,
                                "now": now,
                            },
                        )
                finally:
                    await mig_engine.dispose()

                # --------------------------------------------------------------
                # F3 on real PG17: Ripple/Disruption/Transport vs DayTrip cutoff
                # --------------------------------------------------------------
                prot_id = uuid4()
                a_id = uuid4()
                b_id = uuid4()
                for op_k, iid, ikey, fix, ltime in (
                    ("pg-f3-prot", prot_id, "pg-dt-prot", "PINNED", "15:00:00"),
                    ("pg-f3-a", a_id, "pg-dt-a", "FLEXIBLE", "16:30:00"),
                    ("pg-f3-b", b_id, "pg-dt-b", "FLEXIBLE", "17:00:00"),
                ):
                    r_cr = await _post_cmd(
                        client,
                        tok,
                        op_id=op_k,
                        command_type="schedule.item.create",
                        entity_id=iid,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "item_key": ikey,
                            "title": f"Nikko {ikey}",
                            "fixity": fix,
                            "leg_key": leg1_key,
                            "day_trip_key": "dt-nikko",
                            "day_index": 2,
                            "time_basis": "FIXED_LOCAL",
                            "local_date": "2026-12-22",
                            "local_time": ltime,
                            "iana_timezone": "Asia/Tokyo",
                            "duration_minutes": 30,
                        },
                    )
                    assert r_cr.status_code == 201, r_cr.text

                # Reviewer repro: +60m moves pg-dt-a -> 17:30-18:00 (OK) & pg-dt-b -> 18:00-18:30!
                rev_before = (
                    await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)
                ).json()["plan_revision"]
                rip_ov_req = {
                    "anchor_item_id": "pg-dt-a",
                    "delta_minutes": 60,
                    "scope_leg_id": leg1_key,
                    "scope_day_index": 2,
                    "scope_day_trip_id": "dt-nikko",
                }
                r_rp_ov = await client.post(
                    f"/api/v1/trips/{trip_id}/schedule/ripple-shift/preview",
                    json={"request": rip_ov_req},
                    headers=hdr,
                )
                assert r_rp_ov.status_code == 200, r_rp_ov.text
                rp_ov = r_rp_ov.json()
                assert rp_ov["can_apply"] is False
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in rp_ov["blocking_reason_codes"]

                r_ra_ov = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f3-rip-ov-apply",
                    command_type="schedule.ripple_shift.apply",
                    entity_id=plan_id,
                    base_version=rev_before,
                    now=now,
                    protocol_version=3,
                    payload={
                        "preview_input_hash": rp_ov["preview_input_hash"],
                        "preview_token": rp_ov["preview_token"],
                        "rule_set_version": "execution-rules/v1",
                        "request": rip_ov_req,
                    },
                )
                assert r_ra_ov.status_code == 422, r_ra_ov.text
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_ra_ov.json()["blocking_reasons"]
                # Verify zero partial writes in PostgreSQL!
                sched_after_rej = {
                    it["item_key"]: it
                    for it in (
                        await client.get(f"/api/v1/trips/{trip_id}/schedule", headers=hdr)
                    ).json()["items"]
                }
                assert sched_after_rej["pg-dt-a"]["local_time"] == "16:30:00"
                assert sched_after_rej["pg-dt-a"]["version"] == 1
                assert sched_after_rej["pg-dt-b"]["local_time"] == "17:00:00"
                assert sched_after_rej["pg-dt-b"]["version"] == 1
                assert sched_after_rej["pg-dt-prot"]["local_time"] == "15:00:00"
                assert (await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)).json()[
                    "plan_revision"
                ] == rev_before

                # Skip pg-dt-b to backup so pg-dt-a lands on EXACT 18:00 cutoff -> succeeds!
                rip_ok_req = {
                    **rip_ov_req,
                    "decisions": {
                        "item_actions": {
                            "pg-dt-b": {"action": "SKIP_TO_BACKUP", "return_to_backup": True},
                        }
                    },
                }
                rp_ok = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/schedule/ripple-shift/preview",
                        json={"request": rip_ok_req},
                        headers=hdr,
                    )
                ).json()
                assert rp_ok["can_apply"] is True
                r_ra_ok = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f3-rip-exact-cutoff",
                    command_type="schedule.ripple_shift.apply",
                    entity_id=plan_id,
                    base_version=rev_before,
                    now=now,
                    protocol_version=3,
                    payload={
                        "preview_input_hash": rp_ok["preview_input_hash"],
                        "preview_token": rp_ok["preview_token"],
                        "rule_set_version": "execution-rules/v1",
                        "request": rip_ok_req,
                    },
                )
                assert r_ra_ok.status_code == 200, r_ra_ok.text
                sched_ok = {
                    it["item_key"]: it
                    for it in (
                        await client.get(f"/api/v1/trips/{trip_id}/schedule", headers=hdr)
                    ).json()["items"]
                }
                assert sched_ok["pg-dt-a"]["local_time"] == "17:30:00"
                assert sched_ok["pg-dt-a"]["day_trip_key"] == "dt-nikko"
                assert sched_ok["pg-dt-b"]["plan_status"] == "UNSCHEDULED"
                assert sched_ok["pg-dt-prot"]["local_time"] == "15:00:00"

                # Disruption DELAY (+30m on pg-dt-a at 17:30-18:00) blocked in preview & Apply!
                rev_post_rip = (
                    await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)
                ).json()["plan_revision"]
                dis_ov_req = {
                    "trigger": "DELAY",
                    "scope_leg_id": leg1_key,
                    "scope_day_index": 2,
                    "scope_day_trip_id": "dt-nikko",
                    "resume_after_utc": "2026-12-22T07:00:00Z",
                    "delay_minutes": 30,
                }
                dp_ov = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/schedule/disruption/preview",
                        json={"request": dis_ov_req},
                        headers=hdr,
                    )
                ).json()
                assert dp_ov["can_apply"] is False
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in dp_ov["blocking_reason_codes"]
                r_da_ov = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f3-dis-ov-apply",
                    command_type="schedule.disruption.apply",
                    entity_id=plan_id,
                    base_version=rev_post_rip,
                    now=now,
                    protocol_version=3,
                    payload={
                        "preview_input_hash": dp_ov["preview_input_hash"],
                        "preview_token": dp_ov["preview_token"],
                        "rule_set_version": "execution-rules/v1",
                        "request": dis_ov_req,
                    },
                )
                assert r_da_ov.status_code == 422
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_da_ov.json()["blocking_reasons"]

                # Transport Switch with apply_ripple_shift=True pushing pg-dt-a past 18:00 blocked!
                ts_ov_req = {
                    "from_item_id": "pg-dt-prot",
                    "to_item_id": "pg-dt-a",
                    "planned_mode": "BUS",
                    "new_mode": "WALK",
                    "planned_duration_minutes": 15,
                    "new_duration_minutes": 45,
                    "apply_ripple_shift": True,
                    "confirm_keep_needs_review": True,
                }
                tp_ov = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/schedule/transport-switch/preview",
                        json={"request": ts_ov_req},
                        headers=hdr,
                    )
                ).json()
                assert tp_ov["can_apply"] is False
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in tp_ov["blocking_reason_codes"]
                r_ta_ov = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f3-ts-ov-apply",
                    command_type="schedule.transport.switch",
                    entity_id=plan_id,
                    base_version=rev_post_rip,
                    now=now,
                    protocol_version=3,
                    payload={
                        "preview_input_hash": tp_ov["preview_input_hash"],
                        "preview_token": tp_ov["preview_token"],
                        "rule_set_version": "execution-rules/v1",
                        "request": ts_ov_req,
                    },
                )
                assert r_ta_ov.status_code == 422
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_ta_ov.json()["blocking_reasons"]
                assert (await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)).json()[
                    "plan_revision"
                ] == rev_post_rip

                # --------------------------------------------------------------
                # F5 on real PG17: Parked & detached HardBooking title edit must
                # preserve NEEDS_REVIEW, while normal Red-conflict clear succeeds
                # --------------------------------------------------------------
                parked_bk_id = uuid4()
                parked_it_id = uuid4()
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.begin() as conn:
                        await conn.execute(
                            text(
                                "INSERT INTO public.bookings "
                                "(id, plan_id, trip_id, scope_id, owner_account_id, booking_key, "
                                "sort_order, title, is_hard_booking, target_kind, target_id, "
                                "scheduled_day, status, time_basis, local_date, local_time, "
                                "iana_timezone, duration_minutes, check_in_buffer_minutes, "
                                "provider_name, notes, version, created_at, updated_at) "
                                "VALUES (:bid, :pid, :tid, :sid, :aid, 'pg-bk-parked', 0, "
                                "'Orphaned Shinkansen', true, 'LEG', 'leg-removed', NULL, "
                                "'NEEDS_REVIEW', 'FIXED_LOCAL', DATE '2026-12-23', "
                                "TIME '10:00:00', 'Asia/Tokyo', 60, 0, '', '', 1, :now, :now)"
                            ),
                            {
                                "bid": parked_bk_id,
                                "pid": plan_id,
                                "tid": trip_id,
                                "sid": scope_id,
                                "aid": acct_id,
                                "now": now,
                            },
                        )
                        await conn.execute(
                            text(
                                "INSERT INTO public.schedule_items "
                                "(id, plan_id, trip_id, scope_id, owner_account_id, item_key, "
                                "sort_order, leg_key, day_trip_key, title, kind, fixity, "
                                "plan_status, execution_status, day_index, start_minute, "
                                "end_minute, time_basis, local_date, local_time, iana_timezone, "
                                "duration_minutes, booking_id, version, "
                                "created_at, updated_at) "
                                "VALUES (:iid, :pid, :tid, :sid, :aid, 'pg-it-parked-bk', 50, "
                                "NULL, NULL, 'Orphaned Shinkansen', 'SINGLE_PLACE', "
                                "'HARD_BOOKING', 'NEEDS_REVIEW', 'PLANNED', NULL, 600, 660, "
                                "'FIXED_LOCAL', DATE '2026-12-23', TIME '10:00:00', 'Asia/Tokyo', "
                                "60, :bid, 1, :now, :now)"
                            ),
                            {
                                "iid": parked_it_id,
                                "pid": plan_id,
                                "tid": trip_id,
                                "sid": scope_id,
                                "aid": acct_id,
                                "bid": parked_bk_id,
                                "now": now,
                            },
                        )
                        await conn.execute(
                            text(
                                "INSERT INTO public.needs_review_entries "
                                "(id, plan_id, trip_id, scope_id, owner_account_id, entry_key, "
                                "source_kind, source_id, reason, original_target_id, "
                                "resolution_status, resolved_at, created_at, updated_at) "
                                "VALUES (:nid, :pid, :tid, :sid, :aid, 'pg-nr-parked-bk', "
                                "'HARD_BOOKING', 'pg-bk-parked', 'STRUCTURAL_ROUTE_CHANGE', "
                                "'leg-removed', 'OPEN', NULL, :now, :now)"
                            ),
                            {
                                "nid": uuid4(),
                                "pid": plan_id,
                                "tid": trip_id,
                                "sid": scope_id,
                                "aid": acct_id,
                                "now": now,
                            },
                        )
                finally:
                    await mig_engine.dispose()

                # Exact reviewer repro: title-only update on parked HardBooking keeps NEEDS_REVIEW!
                r_f5_pg = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f5-rename-parked",
                    command_type="schedule.item.update",
                    entity_id=parked_it_id,
                    base_version=1,
                    now=now,
                    protocol_version=3,
                    payload={"title": "Renamed Parked Shinkansen"},
                )
                assert r_f5_pg.status_code == 200, r_f5_pg.text

                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.connect() as conn:
                        row_it = (
                            await conn.execute(
                                text(
                                    "SELECT title, plan_status, leg_key, day_index "
                                    "FROM public.schedule_items WHERE id = :id"
                                ),
                                {"id": parked_it_id},
                            )
                        ).one()
                        assert row_it == ("Renamed Parked Shinkansen", "NEEDS_REVIEW", None, None)
                        bk_status = await conn.scalar(
                            text("SELECT status FROM public.bookings WHERE id = :id"),
                            {"id": parked_bk_id},
                        )
                        assert bk_status == "NEEDS_REVIEW"
                        nr_status = await conn.scalar(
                            text(
                                "SELECT resolution_status FROM public.needs_review_entries "
                                "WHERE entry_key = 'pg-nr-parked-bk'"
                            )
                        )
                        assert nr_status == "OPEN"
                finally:
                    await mig_engine.dispose()

                # Normal F1 conflict clear STILL works on PG17 without disturbing parked entries!
                d1_a = uuid4()
                d1_b = uuid4()
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-f5-d1a",
                        command_type="schedule.item.create",
                        entity_id=d1_a,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "item_key": "pg-d1-a",
                            "title": "Tokyo Morning",
                            "leg_key": leg1_key,
                            "day_index": 1,
                            "time_basis": "FIXED_LOCAL",
                            "local_date": "2026-12-21",
                            "local_time": "09:00:00",
                            "iana_timezone": "Asia/Tokyo",
                            "duration_minutes": 60,
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-f5-d1b-nr",
                        command_type="schedule.item.create",
                        entity_id=d1_b,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "item_key": "pg-d1-b",
                            "title": "Overlapping Coffee",
                            "leg_key": leg1_key,
                            "day_index": 1,
                            "time_basis": "FIXED_LOCAL",
                            "local_date": "2026-12-21",
                            "local_time": "09:30:00",
                            "iana_timezone": "Asia/Tokyo",
                            "duration_minutes": 30,
                            "allow_needs_review": True,
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-f5-d1b-clear",
                        command_type="schedule.item.update",
                        entity_id=d1_b,
                        base_version=1,
                        now=now,
                        protocol_version=3,
                        payload={"local_time": "11:00:00"},
                    )
                ).status_code == 200
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.connect() as conn:
                        assert (
                            await conn.scalar(
                                text(
                                    "SELECT plan_status FROM public.schedule_items WHERE id = :id"
                                ),
                                {"id": d1_b},
                            )
                            == "SCHEDULED"
                        )
                        assert (
                            await conn.scalar(
                                text(
                                    "SELECT resolution_status FROM public.needs_review_entries "
                                    "WHERE source_id = 'pg-d1-b'"
                                )
                            )
                            == "RESOLVED"
                        )
                        assert (
                            await conn.scalar(
                                text(
                                    "SELECT resolution_status FROM public.needs_review_entries "
                                    "WHERE entry_key = 'pg-nr-parked-bk'"
                                )
                            )
                            == "OPEN"
                        )
                finally:
                    await mig_engine.dispose()
    finally:
        await _cleanup_b2_and_all(migrator_db_url)


async def test_b2_rereview_f6_dst_fallback_day_trip_return_window_postgres_db(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """Real PG17 + HTTP regression proof for re-review finding F6 (DST fall-back return cutoff)."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b2_and_all(migrator_db_url)

    now = datetime(2026, 12, 14, 16, 0, 0, tzinfo=UTC)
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
                subject="pg-b2-f6-dst",
                session_id="pg-b2-sess-f6-dst",
                iat=now,
                exp=now + timedelta(hours=1),
            )
            hdr = {"Authorization": f"Bearer {tok}"}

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
                    device_id="pg-b2-dev-f6",
                    display_name="DST Owner",
                    preferred_currency="USD",
                )
                acct_id = UUID(acct_id_str)
                trip_id = uuid4()
                route_id = uuid4()
                plan_id = uuid4()
                budget_id = uuid4()
                scope_id = f"trip:{trip_id}"

                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-f6-trip",
                        command_type="trip.create",
                        entity_id=trip_id,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "title": "New York Fall DST",
                            "destination_summary": "New York",
                            "base_currency": "USD",
                            "start_timezone": "America/New_York",
                            "end_timezone": "America/New_York",
                            "start_at_utc": "2026-11-01T04:00:00Z",
                            "end_at_utc": "2026-11-04T05:00:00Z",
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-f6-route",
                        command_type="route.create",
                        entity_id=route_id,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "title": "NY Route",
                            "total_days": 3,
                            "start_boundary": {
                                "location_code": "JFK",
                                "country_code": "US",
                                "timezone": "America/New_York",
                            },
                            "end_boundary": {
                                "location_code": "JFK",
                                "country_code": "US",
                                "timezone": "America/New_York",
                            },
                            "day_budget_contexts": [
                                [1, "stop-nyc"],
                                [2, "stop-nyc"],
                                [3, "stop-nyc"],
                            ],
                            "main_stops": [
                                {
                                    "stop_key": "stop-nyc",
                                    "city_code": "NYC",
                                    "country_code": "US",
                                    "timezone": "America/New_York",
                                    "nights": 2,
                                    "estimated_minor": "50000",
                                }
                            ],
                            "transits": [],
                        },
                    )
                ).status_code == 201
                r_fin = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f6-fin",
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
                leg_ny_key = aff["trip_plan"]["snapshot"]["legs"][0]["leg_key"]

                # Seed Day-1 DayTrip dt-hudson with 02:00 return (07:00:00Z on 2026-11-01)
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.begin() as conn:
                        await conn.execute(
                            text(
                                "INSERT INTO public.day_trip_destinations "
                                "(id, plan_id, trip_id, scope_id, owner_account_id, day_trip_key, "
                                "base_leg_key, city_code, country_code, scheduled_day, "
                                "return_minute_of_day, place_ids_json, estimated_minor, notes, "
                                "created_at, updated_at) "
                                "VALUES (:id, :pid, :tid, :sid, :aid, 'dt-hudson', :leg, "
                                "'HUD', 'US', 1, 120, '[]'::jsonb, 2000, '', :now, :now)"
                            ),
                            {
                                "id": uuid4(),
                                "pid": plan_id,
                                "tid": trip_id,
                                "sid": scope_id,
                                "aid": acct_id,
                                "leg": leg_ny_key,
                                "now": now,
                            },
                        )
                finally:
                    await mig_engine.dispose()

                # 1) Ordinary control: 04:45Z-05:15Z -> 201
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-f6-bk-ord",
                        command_type="booking.upsert",
                        entity_id=uuid4(),
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "booking_key": "pg-ny-ord",
                            "title": "Early Ferry",
                            "is_hard_booking": True,
                            "target_kind": "DAY_TRIP",
                            "target_id": "dt-hudson",
                            "scheduled_day": 1,
                            "time_basis": "FIXED_INSTANT",
                            "start_utc": "2026-11-01T04:45:00Z",
                            "end_utc": "2026-11-01T05:15:00Z",
                            "iana_timezone": "America/New_York",
                        },
                    )
                ).status_code == 201

                # 2) Cross-fold valid booking (exact reviewer F6 repro): 05:45Z-06:15Z -> 201!
                bk_fold_id = uuid4()
                r_fold = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f6-bk-fold",
                    command_type="booking.upsert",
                    entity_id=bk_fold_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "pg-ny-fold",
                        "title": "Cross-Fold Return Train",
                        "is_hard_booking": True,
                        "target_kind": "DAY_TRIP",
                        "target_id": "dt-hudson",
                        "scheduled_day": 1,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-11-01T05:45:00Z",
                        "end_utc": "2026-11-01T06:15:00Z",
                        "iana_timezone": "America/New_York",
                    },
                )
                assert r_fold.status_code == 201, r_fold.text

                # 3) Exact cutoff: 06:30Z-07:00Z (01:30-05:00 -> 02:00-05:00) -> 201!
                bk_ex_id = uuid4()
                r_ex = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f6-bk-exact",
                    command_type="booking.upsert",
                    entity_id=bk_ex_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "pg-ny-exact",
                        "title": "Exact Cutoff Train",
                        "is_hard_booking": True,
                        "target_kind": "DAY_TRIP",
                        "target_id": "dt-hudson",
                        "scheduled_day": 1,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-11-01T06:30:00Z",
                        "end_utc": "2026-11-01T07:00:00Z",
                        "iana_timezone": "America/New_York",
                    },
                )
                assert r_ex.status_code == 201, r_ex.text

                # 4) Exact-second overflow: 06:30:05Z-07:00:05Z -> 422!
                bad_5s_id = uuid4()
                r_5s = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f6-bk-5s",
                    command_type="booking.upsert",
                    entity_id=bad_5s_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "pg-ny-5s",
                        "title": "Five Seconds Late",
                        "is_hard_booking": True,
                        "target_kind": "DAY_TRIP",
                        "target_id": "dt-hudson",
                        "scheduled_day": 1,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-11-01T06:30:05Z",
                        "end_utc": "2026-11-01T07:00:05Z",
                        "iana_timezone": "America/New_York",
                    },
                )
                assert r_5s.status_code == 422
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_5s.json()["blocking_reasons"]

                # 5) Genuine overflow control: 06:45Z-07:15Z (01:45-05:00 -> 02:15-05:00) -> 422!
                bad_late_id = uuid4()
                r_late = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f6-bk-late",
                    command_type="booking.upsert",
                    entity_id=bad_late_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "pg-ny-late",
                        "title": "Too Late Train",
                        "is_hard_booking": True,
                        "target_kind": "DAY_TRIP",
                        "target_id": "dt-hudson",
                        "scheduled_day": 1,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-11-01T06:45:00Z",
                        "end_utc": "2026-11-01T07:15:00Z",
                        "iana_timezone": "America/New_York",
                    },
                )
                assert r_late.status_code == 422
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_late.json()["blocking_reasons"]

                # Verify exact DB state: cross-fold booking saved, rejected bookings absent!
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.connect() as conn:
                        row_fold = (
                            await conn.execute(
                                text(
                                    "SELECT status, start_utc, end_utc "
                                    "FROM public.bookings WHERE id = :id"
                                ),
                                {"id": bk_fold_id},
                            )
                        ).one()
                        assert row_fold == (
                            "ACTIVE",
                            datetime(2026, 11, 1, 5, 45, 0, tzinfo=UTC),
                            datetime(2026, 11, 1, 6, 15, 0, tzinfo=UTC),
                        )
                        assert (
                            await conn.scalar(
                                text("SELECT count(*) FROM public.bookings WHERE id IN (:a, :b)"),
                                {"a": bad_5s_id, "b": bad_late_id},
                            )
                            == 0
                        )
                finally:
                    await mig_engine.dispose()

                # 6) Shared Preview + locked-Apply Ripple Shift across 2026-11-01 fall-back fold!
                for op_c, bid in (("pg-f6-can-fold", bk_fold_id), ("pg-f6-can-ex", bk_ex_id)):
                    assert (
                        await _post_cmd(
                            client,
                            tok,
                            op_id=op_c,
                            command_type="booking.cancel",
                            entity_id=bid,
                            base_version=1,
                            now=now,
                            protocol_version=3,
                            payload={"remove_linked_schedule_items": True},
                        )
                    ).status_code == 200

                flex_id = uuid4()
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-f6-flex-create",
                        command_type="schedule.item.create",
                        entity_id=flex_id,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "item_key": "pg-ny-flex",
                            "title": "Hudson Walk",
                            "leg_key": leg_ny_key,
                            "day_trip_key": "dt-hudson",
                            "day_index": 1,
                            "time_basis": "FIXED_LOCAL",
                            "local_date": "2026-11-01",
                            "local_time": "00:15:00",
                            "iana_timezone": "America/New_York",
                            "duration_minutes": 30,
                        },
                    )
                ).status_code == 201

                rev_pre = (await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)).json()[
                    "plan_revision"
                ]
                rip_later = {
                    "anchor_item_id": "pg-ny-flex",
                    "delta_minutes": 90,
                    "scope_leg_id": leg_ny_key,
                    "scope_day_index": 1,
                    "scope_day_trip_id": "dt-hudson",
                    "dst_resolutions": {
                        "pg-ny-flex": {
                            "ambiguous_policy": "LATER",
                            "nonexistent_policy": "REJECT",
                        }
                    },
                }
                rp_later = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/schedule/ripple-shift/preview",
                        json={"request": rip_later},
                        headers=hdr,
                    )
                ).json()
                assert rp_later["can_apply"] is False
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in rp_later["blocking_reason_codes"]
                r_al = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f6-rip-later",
                    command_type="schedule.ripple_shift.apply",
                    entity_id=plan_id,
                    base_version=rev_pre,
                    now=now,
                    protocol_version=3,
                    payload={
                        "preview_input_hash": rp_later["preview_input_hash"],
                        "preview_token": rp_later["preview_token"],
                        "rule_set_version": "execution-rules/v1",
                        "request": rip_later,
                    },
                )
                assert r_al.status_code == 422
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_al.json()["blocking_reasons"]

                rip_earlier = {
                    **rip_later,
                    "dst_resolutions": {
                        "pg-ny-flex": {
                            "ambiguous_policy": "EARLIER",
                            "nonexistent_policy": "REJECT",
                        }
                    },
                }
                rp_earlier = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/schedule/ripple-shift/preview",
                        json={"request": rip_earlier},
                        headers=hdr,
                    )
                ).json()
                assert rp_earlier["can_apply"] is True
                r_ae = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f6-rip-earlier",
                    command_type="schedule.ripple_shift.apply",
                    entity_id=plan_id,
                    base_version=rev_pre,
                    now=now,
                    protocol_version=3,
                    payload={
                        "preview_input_hash": rp_earlier["preview_input_hash"],
                        "preview_token": rp_earlier["preview_token"],
                        "rule_set_version": "execution-rules/v1",
                        "request": rip_earlier,
                    },
                )
                assert r_ae.status_code == 200, r_ae.text
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.connect() as conn:
                        row_fl = (
                            await conn.execute(
                                text(
                                    "SELECT start_utc, end_utc, fold, offset_seconds "
                                    "FROM public.schedule_items WHERE id = :id"
                                ),
                                {"id": flex_id},
                            )
                        ).one()
                        assert row_fl == (
                            datetime(2026, 11, 1, 5, 45, 0, tzinfo=UTC),
                            datetime(2026, 11, 1, 6, 15, 0, tzinfo=UTC),
                            0,
                            -14400,
                        )
                finally:
                    await mig_engine.dispose()
    finally:
        await _cleanup_b2_and_all(migrator_db_url)


async def test_b2_rereview_f7_confirmed_and_unresolved_dst_cutoffs_postgres_db(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    """Real PG17 + HTTP proof for re-review-3 finding F7 (confirmed/unresolved DST cutoffs)."""
    assert _run_alembic(migrator_db_url, "upgrade", "head").returncode == 0
    await _cleanup_b2_and_all(migrator_db_url)

    now = datetime(2026, 12, 14, 17, 0, 0, tzinfo=UTC)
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
                subject="pg-b2-f7-dst",
                session_id="pg-b2-sess-f7-dst",
                iat=now,
                exp=now + timedelta(hours=1),
            )
            hdr = {"Authorization": f"Bearer {tok}"}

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
                    device_id="pg-b2-dev-f7",
                    display_name="F7 DST Owner",
                    preferred_currency="USD",
                )
                acct_id = UUID(acct_id_str)
                trip_id = uuid4()
                route_id = uuid4()
                plan_id = uuid4()
                budget_id = uuid4()
                scope_id = f"trip:{trip_id}"

                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-f7-trip",
                        command_type="trip.create",
                        entity_id=trip_id,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "title": "New York Fall Ambiguous Cutoff",
                            "destination_summary": "New York",
                            "base_currency": "USD",
                            "start_timezone": "America/New_York",
                            "end_timezone": "America/New_York",
                            "start_at_utc": "2026-11-01T04:00:00Z",
                            "end_at_utc": "2026-11-04T04:59:59Z",
                        },
                    )
                ).status_code == 201
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-f7-route",
                        command_type="route.create",
                        entity_id=route_id,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "title": "NY F7 Route",
                            "total_days": 3,
                            "start_boundary": {
                                "location_code": "JFK",
                                "country_code": "US",
                                "timezone": "America/New_York",
                            },
                            "end_boundary": {
                                "location_code": "JFK",
                                "country_code": "US",
                                "timezone": "America/New_York",
                            },
                            "day_budget_contexts": [
                                [1, "stop-nyc"],
                                [2, "stop-nyc"],
                                [3, "stop-nyc"],
                            ],
                            "main_stops": [
                                {
                                    "stop_key": "stop-nyc",
                                    "city_code": "NYC",
                                    "country_code": "US",
                                    "timezone": "America/New_York",
                                    "nights": 2,
                                    "estimated_minor": "50000",
                                }
                            ],
                            "transits": [],
                        },
                    )
                ).status_code == 201
                r_fin = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f7-fin",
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
                leg_ny_key = aff["trip_plan"]["snapshot"]["legs"][0]["leg_key"]

                # Seed Day-1 DayTrip nyc-night with ambiguous 01:30 return + one early item
                early_item_id = uuid4()
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.begin() as conn:
                        await conn.execute(
                            text(
                                "INSERT INTO public.day_trip_destinations "
                                "(id, plan_id, trip_id, scope_id, owner_account_id, day_trip_key, "
                                "base_leg_key, city_code, country_code, scheduled_day, "
                                "return_minute_of_day, place_ids_json, estimated_minor, notes, "
                                "created_at, updated_at) "
                                "VALUES (:id, :pid, :tid, :sid, :aid, 'nyc-night', :leg, "
                                "'BK', 'US', 1, 90, '[]'::jsonb, 2000, '', :now, :now)"
                            ),
                            {
                                "id": uuid4(),
                                "pid": plan_id,
                                "tid": trip_id,
                                "sid": scope_id,
                                "aid": acct_id,
                                "leg": leg_ny_key,
                                "now": now,
                            },
                        )
                        await conn.execute(
                            text(
                                "INSERT INTO public.schedule_items "
                                "(id, plan_id, trip_id, scope_id, owner_account_id, item_key, "
                                "sort_order, leg_key, day_trip_key, title, kind, fixity, "
                                "plan_status, execution_status, day_index, start_minute, "
                                "end_minute, time_basis, start_utc, end_utc, local_date, "
                                "local_time, iana_timezone, offset_seconds, fold, "
                                "duration_minutes, version, created_at, updated_at) "
                                "VALUES (:iid, :pid, :tid, :sid, :aid, 'pg-nyc-early', 1, :leg, "
                                "'nyc-night', 'Midnight Walk', 'SINGLE_PLACE', 'FLEXIBLE', "
                                "'SCHEDULED', 'PLANNED', 1, 15, 45, 'FIXED_LOCAL', "
                                "'2026-11-01T04:15:00Z', '2026-11-01T04:45:00Z', "
                                "DATE '2026-11-01', TIME '00:15:00', 'America/New_York', "
                                "-14400, 0, 30, 1, :now, :now)"
                            ),
                            {
                                "iid": early_item_id,
                                "pid": plan_id,
                                "tid": trip_id,
                                "sid": scope_id,
                                "aid": acct_id,
                                "leg": leg_ny_key,
                                "now": now,
                            },
                        )
                finally:
                    await mig_engine.dispose()

                # 1) Unresolved fold cutoff -> ordinary write & execution preview/Apply FAIL CLOSED
                unres_bk_id = uuid4()
                r_unres = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f7-bk-unres",
                    command_type="booking.upsert",
                    entity_id=unres_bk_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "pg-nyc-unres",
                        "title": "Unresolved Fold Booking",
                        "is_hard_booking": True,
                        "target_kind": "DAY_TRIP",
                        "target_id": "nyc-night",
                        "scheduled_day": 1,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-11-01T05:00:00Z",
                        "end_utc": "2026-11-01T05:15:00Z",
                        "iana_timezone": "America/New_York",
                    },
                )
                assert r_unres.status_code == 422, r_unres.text
                assert set(r_unres.json()["blocking_reasons"]) >= {
                    "UNRESOLVED_DST_TIME",
                    "AMBIGUOUS_LOCAL_TIME",
                }
                assert r_unres.json()["required_decisions"] == ["day_trip:nyc-night"]

                rip_req = {
                    "anchor_item_id": "pg-nyc-early",
                    "delta_minutes": 60,
                    "scope_leg_id": leg_ny_key,
                    "scope_day_index": 1,
                    "scope_day_trip_id": "nyc-night",
                    "dst_resolutions": {
                        "pg-nyc-early": {
                            "ambiguous_policy": "EARLIER",
                            "nonexistent_policy": "REJECT",
                        }
                    },
                }
                rp_u = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/schedule/ripple-shift/preview",
                        json={"request": rip_req},
                        headers=hdr,
                    )
                ).json()
                assert rp_u["can_apply"] is False
                assert "UNRESOLVED_DST_TIME" in rp_u["blocking_reason_codes"]
                assert "day_trip:nyc-night" in rp_u["unresolved_dst_item_ids"]
                rev_u = (await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)).json()[
                    "plan_revision"
                ]
                r_ra_u = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f7-rip-unres",
                    command_type="schedule.ripple_shift.apply",
                    entity_id=plan_id,
                    base_version=rev_u,
                    now=now,
                    protocol_version=3,
                    payload={
                        "preview_input_hash": rp_u["preview_input_hash"],
                        "preview_token": rp_u["preview_token"],
                        "rule_set_version": "execution-rules/v1",
                        "request": rip_req,
                    },
                )
                assert r_ra_u.status_code == 422
                assert set(r_ra_u.json()["blocking_reasons"]) >= {
                    "UNRESOLVED_DST_TIME",
                    "AMBIGUOUS_LOCAL_TIME",
                }

                # 2) Exact reviewer F7 repro: materialize nyc-night with EARLIER (05:30Z, fold=0)!
                earlier_res = {"day_trip:nyc-night": {"ambiguous_policy": "EARLIER"}}
                mp_e = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                        json={"trip_start_date": "2026-11-01", "resolutions": earlier_res},
                        headers=hdr,
                    )
                ).json()
                assert mp_e["can_apply_directly"] is True
                r_mat_e = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f7-mat-earlier",
                    command_type="plan.dates.materialize",
                    entity_id=plan_id,
                    base_version=rev_u,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_start_date": "2026-11-01",
                        "rule_set_version": mp_e["rule_set_version"],
                        "preview_input_hash": mp_e["preview_input_hash"],
                        "preview_token": mp_e["preview_token"],
                        "resolutions": earlier_res,
                    },
                )
                assert r_mat_e.status_code == 200, r_mat_e.text
                plan_after_e = (
                    await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)
                ).json()
                ev_e = next(
                    ev
                    for ev in plan_after_e["materialized_events"]
                    if ev["item_id"] == "day_trip:nyc-night"
                )
                assert ev_e["utc_instant"] == "2026-11-01T05:30:00Z"
                assert ev_e["fold"] == 0
                assert ev_e["offset_at_confirmation_seconds"] == -14400
                assert ev_e["disambiguation"] == "EARLIER"

                # Exact repro: 05:40Z-05:50Z ends 20m AFTER confirmed 05:30Z -> 422!
                repro_bk_id = uuid4()
                r_repro = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f7-repro-540z",
                    command_type="booking.upsert",
                    entity_id=repro_bk_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "pg-nyc-repro-540z",
                        "title": "Past Confirmed Earlier",
                        "is_hard_booking": True,
                        "target_kind": "DAY_TRIP",
                        "target_id": "nyc-night",
                        "scheduled_day": 1,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-11-01T05:40:00Z",
                        "end_utc": "2026-11-01T05:50:00Z",
                        "iana_timezone": "America/New_York",
                    },
                )
                assert r_repro.status_code == 422, r_repro.text
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_repro.json()["blocking_reasons"]

                # Exact confirmed EARLIER cutoff 04:45Z-05:30Z (ends at exact 05:30Z) -> 201!
                ok_e_bk_id = uuid4()
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-f7-earlier-ok",
                        command_type="booking.upsert",
                        entity_id=ok_e_bk_id,
                        base_version=0,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_id": str(trip_id),
                            "booking_key": "pg-nyc-530z",
                            "title": "Exact Earlier Cutoff",
                            "is_hard_booking": True,
                            "target_kind": "DAY_TRIP",
                            "target_id": "nyc-night",
                            "scheduled_day": 1,
                            "time_basis": "FIXED_INSTANT",
                            "start_utc": "2026-11-01T04:45:00Z",
                            "end_utc": "2026-11-01T05:30:00Z",
                            "iana_timezone": "America/New_York",
                        },
                    )
                ).status_code == 201

                # Ripple Shift +60m EARLIER (05:15Z-05:45Z > 05:30Z) blocked in preview & Apply!
                rp_e = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/schedule/ripple-shift/preview",
                        json={"request": rip_req},
                        headers=hdr,
                    )
                ).json()
                assert rp_e["can_apply"] is False
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in rp_e["blocking_reason_codes"]
                rev_e = (await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)).json()[
                    "plan_revision"
                ]
                r_ra_e = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f7-rip-e-block",
                    command_type="schedule.ripple_shift.apply",
                    entity_id=plan_id,
                    base_version=rev_e,
                    now=now,
                    protocol_version=3,
                    payload={
                        "preview_input_hash": rp_e["preview_input_hash"],
                        "preview_token": rp_e["preview_token"],
                        "rule_set_version": "execution-rules/v1",
                        "request": rip_req,
                    },
                )
                assert r_ra_e.status_code == 422
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_ra_e.json()["blocking_reasons"]

                # 3) Explicitly confirmed LATER (06:30Z, fold=1) control via plan.dates.materialize
                later_res = {"day_trip:nyc-night": {"ambiguous_policy": "LATER"}}
                mp_l = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                        json={"trip_start_date": "2026-11-01", "resolutions": later_res},
                        headers=hdr,
                    )
                ).json()
                assert mp_l["can_apply_directly"] is True
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-f7-mat-later",
                        command_type="plan.dates.materialize",
                        entity_id=plan_id,
                        base_version=rev_e,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_start_date": "2026-11-01",
                            "rule_set_version": mp_l["rule_set_version"],
                            "preview_input_hash": mp_l["preview_input_hash"],
                            "preview_token": mp_l["preview_token"],
                            "resolutions": later_res,
                        },
                    )
                ).status_code == 200

                later_ok_id = uuid4()
                r_l_ok = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f7-later-ok",
                    command_type="booking.upsert",
                    entity_id=later_ok_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "pg-nyc-540z-later",
                        "title": "Valid Before Confirmed Later",
                        "is_hard_booking": True,
                        "target_kind": "DAY_TRIP",
                        "target_id": "nyc-night",
                        "scheduled_day": 1,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-11-01T05:40:00Z",
                        "end_utc": "2026-11-01T05:50:00Z",
                        "iana_timezone": "America/New_York",
                    },
                )
                assert r_l_ok.status_code == 201, r_l_ok.text

                later_over_id = uuid4()
                r_l_over = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f7-later-over",
                    command_type="booking.upsert",
                    entity_id=later_over_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "pg-nyc-640z-over",
                        "title": "Past Confirmed Later",
                        "is_hard_booking": True,
                        "target_kind": "DAY_TRIP",
                        "target_id": "nyc-night",
                        "scheduled_day": 1,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-11-01T06:40:00Z",
                        "end_utc": "2026-11-01T06:50:00Z",
                        "iana_timezone": "America/New_York",
                    },
                )
                assert r_l_over.status_code == 422
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_l_over.json()["blocking_reasons"]

                # Cancel overlapping bookings so Ripple Shift +60m EARLIER succeeds under LATER!
                for op_c, bid in (("pg-f7-can-e", ok_e_bk_id), ("pg-f7-can-l", later_ok_id)):
                    assert (
                        await _post_cmd(
                            client,
                            tok,
                            op_id=op_c,
                            command_type="booking.cancel",
                            entity_id=bid,
                            base_version=1,
                            now=now,
                            protocol_version=3,
                            payload={"remove_linked_schedule_items": True},
                        )
                    ).status_code == 200
                rev_l = (await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)).json()[
                    "plan_revision"
                ]
                rp_l = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/schedule/ripple-shift/preview",
                        json={"request": rip_req},
                        headers=hdr,
                    )
                ).json()
                assert rp_l["can_apply"] is True
                r_ra_l = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f7-rip-l-ok",
                    command_type="schedule.ripple_shift.apply",
                    entity_id=plan_id,
                    base_version=rev_l,
                    now=now,
                    protocol_version=3,
                    payload={
                        "preview_input_hash": rp_l["preview_input_hash"],
                        "preview_token": rp_l["preview_token"],
                        "rule_set_version": "execution-rules/v1",
                        "request": rip_req,
                    },
                )
                assert r_ra_l.status_code == 200, r_ra_l.text

                # Verify fall-back Ripple Shift persisted exact EARLIER fold/offset in PostgreSQL!
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.connect() as conn:
                        row_early = (
                            await conn.execute(
                                text(
                                    "SELECT start_utc, end_utc, fold, offset_seconds "
                                    "FROM public.schedule_items WHERE id = :id"
                                ),
                                {"id": early_item_id},
                            )
                        ).one()
                        assert row_early == (
                            datetime(2026, 11, 1, 5, 15, 0, tzinfo=UTC),
                            datetime(2026, 11, 1, 5, 45, 0, tzinfo=UTC),
                            0,
                            -14400,
                        )
                finally:
                    await mig_engine.dispose()

                # 4) Spring-forward gap (2026-03-08 America/New_York, DayTrip return 02:30):
                #    unresolved -> 422, NEXT_VALID -> 07:00Z, SHIFT_FORWARD -> 07:30Z!
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.begin() as conn:
                        for dt_k, cc in (("nyc-spring-nv", "QN"), ("nyc-spring-sf", "BX")):
                            await conn.execute(
                                text(
                                    "INSERT INTO public.day_trip_destinations "
                                    "(id, plan_id, trip_id, scope_id, owner_account_id, "
                                    "day_trip_key, base_leg_key, city_code, country_code, "
                                    "scheduled_day, return_minute_of_day, place_ids_json, "
                                    "estimated_minor, notes, created_at, updated_at) "
                                    "VALUES (:id, :pid, :tid, :sid, :aid, :dtk, :leg, "
                                    ":cc, 'US', 1, 150, '[]'::jsonb, 2000, '', :now, :now)"
                                ),
                                {
                                    "id": uuid4(),
                                    "pid": plan_id,
                                    "tid": trip_id,
                                    "sid": scope_id,
                                    "aid": acct_id,
                                    "dtk": dt_k,
                                    "leg": leg_ny_key,
                                    "cc": cc,
                                    "now": now,
                                },
                            )
                        await conn.execute(
                            text(
                                "UPDATE public.trips "
                                "SET start_at_utc = '2026-03-08T05:00:00Z', "
                                "    end_at_utc = '2026-03-11T03:59:59Z' "
                                "WHERE id = :tid"
                            ),
                            {"tid": trip_id},
                        )
                        await conn.execute(
                            text(
                                "UPDATE public.trip_plans "
                                "SET materialized_events_json = '[]'::jsonb "
                                "WHERE id = :pid"
                            ),
                            {"pid": plan_id},
                        )
                finally:
                    await mig_engine.dispose()

                gap_unres_id = uuid4()
                r_gap_u = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f7-gap-unres",
                    command_type="booking.upsert",
                    entity_id=gap_unres_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "pg-gap-unres",
                        "title": "Gap Unresolved",
                        "is_hard_booking": True,
                        "target_kind": "DAY_TRIP",
                        "target_id": "nyc-spring-nv",
                        "scheduled_day": 1,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-03-08T06:15:00Z",
                        "end_utc": "2026-03-08T06:45:00Z",
                        "iana_timezone": "America/New_York",
                    },
                )
                assert r_gap_u.status_code == 422
                assert set(r_gap_u.json()["blocking_reasons"]) >= {
                    "UNRESOLVED_DST_TIME",
                    "NONEXISTENT_LOCAL_TIME",
                }
                assert r_gap_u.json()["required_decisions"] == ["day_trip:nyc-spring-nv"]

                rev_g = (await client.get(f"/api/v1/trips/{trip_id}/plan", headers=hdr)).json()[
                    "plan_revision"
                ]
                gap_res = {
                    "day_trip:nyc-spring-nv": {"nonexistent_policy": "NEXT_VALID"},
                    "day_trip:nyc-spring-sf": {"nonexistent_policy": "SHIFT_FORWARD"},
                }
                mp_gap = (
                    await client.post(
                        f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                        json={"trip_start_date": "2026-03-08", "resolutions": gap_res},
                        headers=hdr,
                    )
                ).json()
                assert mp_gap["can_apply_directly"] is True
                assert (
                    await _post_cmd(
                        client,
                        tok,
                        op_id="pg-f7-mat-gap",
                        command_type="plan.dates.materialize",
                        entity_id=plan_id,
                        base_version=rev_g,
                        now=now,
                        protocol_version=3,
                        payload={
                            "trip_start_date": "2026-03-08",
                            "rule_set_version": mp_gap["rule_set_version"],
                            "preview_input_hash": mp_gap["preview_input_hash"],
                            "preview_token": mp_gap["preview_token"],
                            "resolutions": gap_res,
                        },
                    )
                ).status_code == 200
                nv_over_id = uuid4()
                r_nv_over = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f7-nv-over",
                    command_type="booking.upsert",
                    entity_id=nv_over_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "pg-gap-nv-over",
                        "title": "Past Next Valid 07:00Z",
                        "is_hard_booking": True,
                        "target_kind": "DAY_TRIP",
                        "target_id": "nyc-spring-nv",
                        "scheduled_day": 1,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-03-08T06:45:00Z",
                        "end_utc": "2026-03-08T07:15:00Z",
                        "iana_timezone": "America/New_York",
                    },
                )
                assert r_nv_over.status_code == 422
                assert "DAY_TRIP_RETURN_WINDOW_EXCEEDED" in r_nv_over.json()["blocking_reasons"]

                sf_ok_id = uuid4()
                r_sf_ok = await _post_cmd(
                    client,
                    tok,
                    op_id="pg-f7-sf-ok",
                    command_type="booking.upsert",
                    entity_id=sf_ok_id,
                    base_version=0,
                    now=now,
                    protocol_version=3,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "pg-gap-sf-ok",
                        "title": "Fits Shift Forward 07:30Z",
                        "is_hard_booking": True,
                        "target_kind": "DAY_TRIP",
                        "target_id": "nyc-spring-sf",
                        "scheduled_day": 1,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": "2026-03-08T07:00:00Z",
                        "end_utc": "2026-03-08T07:30:00Z",
                        "iana_timezone": "America/New_York",
                    },
                )
                assert r_sf_ok.status_code == 201, r_sf_ok.text

                # SQL proof: zero rows for rejected writes, exact rows for accepted writes.
                mig_engine = create_async_db_engine(
                    migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
                )
                try:
                    async with mig_engine.connect() as conn:
                        rej_count = await conn.scalar(
                            text(
                                "SELECT count(*) FROM public.bookings "
                                "WHERE id IN (:a, :b, :c, :d, :e)"
                            ),
                            {
                                "a": unres_bk_id,
                                "b": repro_bk_id,
                                "c": later_over_id,
                                "d": gap_unres_id,
                                "e": nv_over_id,
                            },
                        )
                        assert rej_count == 0
                        row_sf = (
                            await conn.execute(
                                text(
                                    "SELECT status, start_utc, end_utc "
                                    "FROM public.bookings WHERE id = :id"
                                ),
                                {"id": sf_ok_id},
                            )
                        ).one()
                        assert row_sf == (
                            "ACTIVE",
                            datetime(2026, 3, 8, 7, 0, 0, tzinfo=UTC),
                            datetime(2026, 3, 8, 7, 30, 0, tzinfo=UTC),
                        )
                finally:
                    await mig_engine.dispose()
    finally:
        await _cleanup_b2_and_all(migrator_db_url)
