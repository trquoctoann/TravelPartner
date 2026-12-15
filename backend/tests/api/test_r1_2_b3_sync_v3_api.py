"""End-to-end FastAPI tests for R1.2-B3 lifecycle, boundaries, settings, and Sync v3 parity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from tests.api.test_r1_2_b2_sync_v3_api import _build_full_app, _make_token, _post_cmd
from tests.api.test_trips_and_sync_api import _InMemorySyncStore, _running_ec_jwks
from travel_partner.core.clock import FixedClock
from travel_partner.modules.sync.domain.entities import (
    compute_snapshot_checksum,
    compute_snapshot_checksum_v2,
    compute_snapshot_checksum_v3,
)
from travel_partner.modules.trips.domain.entities import (
    DEFAULT_ALERT_SETTINGS,
    LIFECYCLE_RULE_SET_VERSION,
    TRIP_V1_SYNC_KEYS,
    TripStatus,
)


class _MutableClock:
    def __init__(self, current: datetime) -> None:
        self._now = current

    def now(self) -> datetime:
        return self._now

    def set(self, new_now: datetime) -> None:
        self._now = new_now


async def _bootstrap_user(
    client: httpx.AsyncClient,
    priv: Any,
    issuer: str,
    *,
    sub: str,
    now: datetime,
) -> tuple[str, str]:
    session_id = str(uuid4())
    tok = _make_token(priv, issuer=issuer, sub=sub, now=now, session_id=session_id)
    r = await client.post(
        "/api/v1/account/bootstrap",
        json={"display_name": sub, "preferred_currency": "JPY"},
        headers={"Authorization": f"Bearer {tok}"},
    )
    assert r.status_code in {200, 201}, r.text
    return tok, session_id


async def _create_planning_trip_with_plan(
    client: httpx.AsyncClient,
    tok: str,
    *,
    now: datetime,
    start_at_utc: datetime,
    end_at_utc: datetime,
    start_tz: str = "Asia/Bangkok",
    end_tz: str = "Asia/Tokyo",
) -> tuple[UUID, UUID, int, int, str]:
    trip_id = uuid4()
    r_create = await _post_cmd(
        client,
        tok,
        op_id=f"op-create-{trip_id}",
        command_type="trip.create",
        entity_id=trip_id,
        now=now,
        payload={
            "title": "Bangkok to Tokyo Solo",
            "destination_summary": "Japan",
            "base_currency": "JPY",
            "expected_travelers": 1,
            "start_timezone": start_tz,
            "end_timezone": end_tz,
            "start_at_utc": start_at_utc.isoformat(),
            "end_at_utc": end_at_utc.isoformat(),
        },
    )
    assert r_create.status_code == 201, r_create.text
    v_trip = int(r_create.json()["version"])

    route_id = uuid4()
    r_route = await _post_cmd(
        client,
        tok,
        op_id=f"op-route-{trip_id}",
        command_type="route.create",
        entity_id=route_id,
        now=now,
        payload={
            "trip_id": str(trip_id),
            "title": "Tokyo Solo Route",
            "total_days": 5,
            "start_boundary": {
                "location_code": "BKK",
                "country_code": "TH",
                "timezone": start_tz,
            },
            "end_boundary": {
                "location_code": "HND",
                "country_code": "JP",
                "timezone": end_tz,
            },
            "main_stops": [
                {
                    "stop_key": "stop-tokyo",
                    "city_code": "TYO",
                    "country_code": "JP",
                    "timezone": "Asia/Tokyo",
                    "nights": 4,
                }
            ],
        },
    )
    assert r_route.status_code == 201, r_route.text

    plan_id = uuid4()
    r_plan = await _post_cmd(
        client,
        tok,
        op_id=f"op-known-{trip_id}",
        command_type="trip.start_known_route",
        entity_id=trip_id,
        base_version=v_trip,
        now=now,
        payload={
            "candidate_route_id": str(route_id),
            "plan_id": str(plan_id),
            "budget_id": str(uuid4()),
            "expected_versions": {"candidate_route_version": 1},
        },
    )
    assert r_plan.status_code == 200, r_plan.text
    ack_trip = next(a for a in r_plan.json()["affected_entities"] if a["entity_type"] == "trip")
    ack_plan = next(
        a for a in r_plan.json()["affected_entities"] if a["entity_type"] == "trip_plan"
    )
    leg_key = str(ack_plan["snapshot"]["legs"][0]["leg_key"])
    return (
        trip_id,
        plan_id,
        int(ack_trip["committed_version"]),
        int(ack_plan["committed_version"]),
        leg_key,
    )


@pytest.mark.asyncio
async def test_b3_protocol_gating_authorization_and_read_non_mutation() -> None:
    now = datetime(2026, 8, 10, 12, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    with _running_ec_jwks() as (jwks, priv):
        store, app = _build_full_app(clock, jwks)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            tok_a, sess_a = await _bootstrap_user(client, priv, jwks.issuer, sub="user-a", now=now)
            tok_b, _ = await _bootstrap_user(client, priv, jwks.issuer, sub="user-b", now=now)
            tok_a_read = _make_token(
                priv,
                issuer=jwks.issuer,
                sub="user-a",
                now=now,
                session_id=sess_a,
                scope="trips:read",
            )

            # Create a PLANNING trip whose start_at_utc is ALREADY due (1h ago), end is in 4 days
            trip_id, _, v_trip, _, _ = await _create_planning_trip_with_plan(
                client,
                tok_a,
                now=now,
                start_at_utc=now - timedelta(hours=1),
                end_at_utc=now + timedelta(days=4),
            )

            # 1. Opening reads & previews NEVER mutate a due PLANNING trip to ACTIVE
            r_get = await client.get(
                f"/api/v1/trips/{trip_id}", headers={"Authorization": f"Bearer {tok_a}"}
            )
            assert r_get.status_code == 200
            assert r_get.json()["status"] == "PLANNING"
            assert r_get.json()["alert_settings"] == DEFAULT_ALERT_SETTINGS

            r_list = await client.get("/api/v1/trips", headers={"Authorization": f"Bearer {tok_a}"})
            assert r_list.status_code == 200
            assert r_list.json()["items"][0]["status"] == "PLANNING"

            r_snap = await client.get(
                "/api/v1/sync/snapshot?protocol_version=3",
                headers={"Authorization": f"Bearer {tok_a}"},
            )
            assert r_snap.status_code == 200
            assert r_snap.json()["items"][0]["status"] == "PLANNING"

            # Narrowed trips:read token CAN call previews (read-only) and NEVER mutates state
            r_cprev = await client.post(
                f"/api/v1/trips/{trip_id}/cancel/preview",
                headers={"Authorization": f"Bearer {tok_a_read}"},
            )
            assert r_cprev.status_code == 200, r_cprev.text
            assert r_cprev.json()["current_status"] == "PLANNING"

            r_bprev = await client.post(
                f"/api/v1/trips/{trip_id}/boundaries/preview",
                json={"end_at_utc": (now + timedelta(days=6)).isoformat()},
                headers={"Authorization": f"Bearer {tok_a_read}"},
            )
            assert r_bprev.status_code == 200, r_bprev.text
            assert store.trips[trip_id].status == TripStatus.PLANNING
            assert store.trips[trip_id].version == v_trip

            # 2. Narrowed trips:read token DENIED (403) on all 7 B3 write commands
            b3_samples: list[tuple[str, dict[str, Any]]] = [
                ("trip.activate", {}),
                ("trip.complete", {"confirm_complete": True}),
                (
                    "trip.cancel",
                    {
                        "confirm_cancel": True,
                        "rule_set_version": LIFECYCLE_RULE_SET_VERSION,
                        "preview_input_hash": r_cprev.json()["preview_input_hash"],
                    },
                ),
                ("trip.archive", {}),
                ("trip.restore", {"restore_kind": "ARCHIVE"}),
                (
                    "trip.update_boundaries",
                    {
                        "end_at_utc": (now + timedelta(days=6)).isoformat(),
                        "rule_set_version": LIFECYCLE_RULE_SET_VERSION,
                        "preview_input_hash": r_bprev.json()["preview_input_hash"],
                    },
                ),
                ("trip.settings.update", {"long_travel_minutes": 45}),
            ]
            for cmd_type, payload in b3_samples:
                r_denied = await _post_cmd(
                    client,
                    tok_a_read,
                    op_id=f"op-read-deny-{cmd_type}",
                    command_type=cmd_type,
                    entity_id=trip_id,
                    base_version=v_trip,
                    now=now,
                    payload=payload,
                    protocol_version=3,
                )
                assert r_denied.status_code == 403, f"{cmd_type}: {r_denied.text}"

                # 3. Protocol gating: v1 and v2 reject ALL 7 B3 commands with 426 UPGRADE_REQUIRED
                for old_pv in (1, 2):
                    r_426 = await _post_cmd(
                        client,
                        tok_a,
                        op_id=f"op-426-{old_pv}-{cmd_type}",
                        command_type=cmd_type,
                        entity_id=trip_id,
                        base_version=v_trip,
                        now=now,
                        payload=payload,
                        protocol_version=old_pv,
                    )
                    assert r_426.status_code == 426, f"pv={old_pv} {cmd_type}: {r_426.text}"

            # 4. Two-account isolation: Account B gets 404 on previews & commands (zero leak)
            r_b_cp = await client.post(
                f"/api/v1/trips/{trip_id}/cancel/preview",
                headers={"Authorization": f"Bearer {tok_b}"},
            )
            assert r_b_cp.status_code == 404
            assert str(trip_id) not in r_b_cp.text

            r_b_bp = await client.post(
                f"/api/v1/trips/{trip_id}/boundaries/preview",
                json={"end_at_utc": (now + timedelta(days=6)).isoformat()},
                headers={"Authorization": f"Bearer {tok_b}"},
            )
            assert r_b_bp.status_code == 404

            r_b_cmd = await _post_cmd(
                client,
                tok_b,
                op_id="op-foreign-settings",
                command_type="trip.settings.update",
                entity_id=trip_id,
                base_version=v_trip,
                now=now,
                payload={"long_travel_minutes": 45},
            )
            assert r_b_cmd.status_code in {403, 404}
            assert store.trips[trip_id].version == v_trip


@pytest.mark.asyncio
async def test_b3_lifecycle_boundaries_archive_trash_rehydration_and_sync_parity() -> None:
    start = datetime(2026, 8, 10, 0, 0, 0, tzinfo=UTC)
    end = datetime(2026, 8, 15, 14, 59, 59, tzinfo=UTC)
    now = start - timedelta(hours=24)  # Exact 24h boundary!
    clock = _MutableClock(now)

    with _running_ec_jwks() as (jwks, priv):
        store, app = _build_full_app(clock, jwks)  # type: ignore[arg-type]
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            tok, sess_id = await _bootstrap_user(
                client, priv, jwks.issuer, sub="solo-life", now=now
            )
            trip_id, _plan_id, v_trip, _v_plan, leg_key = await _create_planning_trip_with_plan(
                client,
                tok,
                now=now,
                start_at_utc=start,
                end_at_utc=end,
            )

            # Create a future HardBooking on Day 5 and a checklist item (one future, one past)
            bk_id = uuid4()
            r_bk = await _post_cmd(
                client,
                tok,
                op_id="op-bk-1",
                command_type="booking.upsert",
                entity_id=bk_id,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "booking_key": "bk-day5",
                    "title": "Narita Express Reserved",
                    "is_hard_booking": True,
                    "target_kind": "LEG",
                    "target_id": leg_key,
                    "scheduled_day": 5,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-08-14T10:00:00Z",
                    "end_utc": "2026-08-14T11:30:00Z",
                    "iana_timezone": "Asia/Tokyo",
                    "free_cancellation_deadline_utc": "2026-08-12T10:00:00Z",
                },
            )
            assert r_bk.status_code == 201, r_bk.text
            assert any(a["entity_type"] == "trip_plan" for a in r_bk.json()["affected_entities"])

            cl_future = uuid4()
            r_cl1 = await _post_cmd(
                client,
                tok,
                op_id="op-cl-future",
                command_type="checklist.item.create",
                entity_id=cl_future,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "title": "Buy JR Pass",
                    "phase": "BOOKING",
                    "due_date": "2026-08-14",
                },
            )
            assert r_cl1.status_code == 201, r_cl1.text

            cl_past = uuid4()
            r_cl2 = await _post_cmd(
                client,
                tok,
                op_id="op-cl-past",
                command_type="checklist.item.create",
                entity_id=cl_past,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "title": "Renew passport",
                    "phase": "DOCUMENTS",
                    "due_date": "2026-08-01",
                },
            )
            assert r_cl2.status_code == 201, r_cl2.text

            # 0. Soft-delete PLANNING trip -> TRASH restore (<30d) -> child rehydration & reminders
            r_del = await _post_cmd(
                client,
                tok,
                op_id="op-trash-1",
                command_type="trip.delete",
                entity_id=trip_id,
                base_version=v_trip,
                now=now,
                payload={},
            )
            assert r_del.status_code == 200, r_del.text
            v_trip = int(r_del.json()["version"])
            assert not any(
                m["status"] == "PENDING" and m["event_type"] == "trip.lifecycle.transition"
                for m in store.r1_1.outbox_messages
            )

            # Wrong restore_kind (ARCHIVE) on trashed trip -> 422 RESTORE_KIND_MISMATCH
            r_wrong_rk = await _post_cmd(
                client,
                tok,
                op_id="op-restore-wrong-kind",
                command_type="trip.restore",
                entity_id=trip_id,
                base_version=v_trip,
                now=now,
                payload={"restore_kind": "ARCHIVE"},
            )
            assert r_wrong_rk.status_code == 422
            assert "RESTORE_KIND_MISMATCH" in r_wrong_rk.json()["blocking_reasons"]

            # Restore at 2026-08-09T01:00:00Z (after expired cl_past 08-01, before future
            # booking 08-14 & cl_future 08-14 & free_cancel 08-12, inside 30d window & 24h activate)
            restore_now = now + timedelta(minutes=30)
            clock.set(restore_now)
            outbox_before_restore = len(store.r1_1.outbox_messages)
            r_rest = await _post_cmd(
                client,
                tok,
                op_id="op-restore-trash-ok",
                command_type="trip.restore",
                entity_id=trip_id,
                base_version=v_trip,
                now=restore_now,
                payload={"restore_kind": "TRASH"},
            )
            assert r_rest.status_code == 200, r_rest.text
            v_trip = int(r_rest.json()["version"])
            aff_types = {a["entity_type"] for a in r_rest.json()["affected_entities"]}
            assert {"trip", "trip_plan", "booking", "checklist_item"}.issubset(aff_types)
            new_outbox = store.r1_1.outbox_messages[outbox_before_restore:]
            rem_kinds = [
                (m["event_type"], m["payload"].get("milestone_kind"))
                for m in new_outbox
                if m["event_type"].startswith("reminder.")
            ]
            assert ("reminder.booking.changed", "booking_start") in rem_kinds
            assert ("reminder.booking.changed", "free_cancel_deadline") in rem_kinds
            assert ("reminder.checklist.scheduled", "due_date") in rem_kinds
            assert all(
                m["payload"].get("checklist_item_id") != str(cl_past)
                for m in new_outbox
                if m["event_type"] == "reminder.checklist.scheduled"
            )

            # 1. Manual activation inside 24h window succeeds!
            r_act = await _post_cmd(
                client,
                tok,
                op_id="op-act-1",
                command_type="trip.activate",
                entity_id=trip_id,
                base_version=v_trip,
                now=restore_now,
                payload={},
            )
            assert r_act.status_code == 200, r_act.text
            v_trip = int(r_act.json()["version"])
            assert store.trips[trip_id].status == TripStatus.ACTIVE
            # Pending lifecycle outbox must now target COMPLETED at gen=v_trip
            pending_lc = [
                m
                for m in store.r1_1.outbox_messages
                if m["status"] == "PENDING" and m["event_type"] == "trip.lifecycle.transition"
            ]
            assert len(pending_lc) == 1
            assert pending_lc[0]["payload"]["target_status"] == "COMPLETED"
            assert f":gen{v_trip}" in pending_lc[0]["dedup_key"]

            # 2. Boundaries preview: ACTIVE shortening across future HardBooking -> blocked
            r_short_prev = await client.post(
                f"/api/v1/trips/{trip_id}/boundaries/preview",
                json={"end_at_utc": "2026-08-14T11:29:59Z"},
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_short_prev.status_code == 200
            assert r_short_prev.json()["can_apply"] is False
            assert (
                "ACTIVE_TRIP_END_SHORTEN_BLOCKED_BY_HARD_BOOKING"
                in r_short_prev.json()["blocking_reasons"]
            )
            assert str(bk_id) in r_short_prev.json()["protected_hard_booking_ids"]

            # Even with confirm_hard_booking_impact=True, ACTIVE shortening stays blocked!
            r_short_apply = await _post_cmd(
                client,
                tok,
                op_id="op-short-block",
                command_type="trip.update_boundaries",
                entity_id=trip_id,
                base_version=v_trip,
                now=now,
                payload={
                    "end_at_utc": "2026-08-14T11:29:59Z",
                    "rule_set_version": LIFECYCLE_RULE_SET_VERSION,
                    "preview_input_hash": r_short_prev.json()["preview_input_hash"],
                    "preview_token": r_short_prev.json()["preview_token"],
                    "confirm_hard_booking_impact": True,
                },
            )
            assert r_short_apply.status_code == 422
            assert store.trips[trip_id].version == v_trip

            # 3. Boundaries extension + stale 409 REPREVIEW_REQUIRED + A->B->A generation!
            ext_b = "2026-08-17T14:59:59Z"
            r_ext_prev = await client.post(
                f"/api/v1/trips/{trip_id}/boundaries/preview",
                json={"end_at_utc": ext_b},
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_ext_prev.status_code == 200
            assert r_ext_prev.json()["can_apply"] is True

            # Mutate settings first so preview becomes stale -> 409 REPREVIEW_REQUIRED!
            r_set_mid = await _post_cmd(
                client,
                tok,
                op_id="op-set-mid",
                command_type="trip.settings.update",
                entity_id=trip_id,
                base_version=v_trip,
                now=now,
                payload={"long_travel_minutes": 45},
            )
            assert r_set_mid.status_code == 200
            v_trip = int(r_set_mid.json()["version"])

            # Verify unrelated trip.settings.update replaced the valid COMPLETED job at new gen!
            pending_lc_after_set = [
                m
                for m in store.r1_1.outbox_messages
                if m["status"] == "PENDING" and m["event_type"] == "trip.lifecycle.transition"
            ]
            assert len(pending_lc_after_set) == 1
            assert f":gen{v_trip}" in pending_lc_after_set[0]["dedup_key"]

            # Now apply stale boundary preview -> 409 REPREVIEW_REQUIRED with fresh impact, 0 writes
            r_stale_bnd = await _post_cmd(
                client,
                tok,
                op_id="op-bnd-stale",
                command_type="trip.update_boundaries",
                entity_id=trip_id,
                base_version=v_trip - 1,
                now=now,
                payload={
                    "end_at_utc": ext_b,
                    "rule_set_version": LIFECYCLE_RULE_SET_VERSION,
                    "preview_input_hash": r_ext_prev.json()["preview_input_hash"],
                    "preview_token": r_ext_prev.json()["preview_token"],
                },
            )
            assert r_stale_bnd.status_code == 409
            assert r_stale_bnd.json()["code"] == "REPREVIEW_REQUIRED"
            fresh_imp = r_stale_bnd.json()["impact_preview"]
            assert fresh_imp["trip_version"] == v_trip
            assert store.trips[trip_id].version == v_trip  # Zero writes!

            # Apply fresh preview (A -> B)
            r_ext_ok = await _post_cmd(
                client,
                tok,
                op_id="op-bnd-to-b",
                command_type="trip.update_boundaries",
                entity_id=trip_id,
                base_version=v_trip,
                now=now,
                payload={
                    "end_at_utc": ext_b,
                    "rule_set_version": LIFECYCLE_RULE_SET_VERSION,
                    "preview_input_hash": fresh_imp["preview_input_hash"],
                    "preview_token": fresh_imp["preview_token"],
                },
            )
            assert r_ext_ok.status_code == 200, r_ext_ok.text
            v_trip = int(r_ext_ok.json()["version"])
            gen_b_key = next(
                m["dedup_key"]
                for m in store.r1_1.outbox_messages
                if m["status"] == "PENDING" and m["event_type"] == "trip.lifecycle.transition"
            )

            # Move back to A (B -> A): no dedup_key collision because generation incremented!
            r_back_prev = await client.post(
                f"/api/v1/trips/{trip_id}/boundaries/preview",
                json={"end_at_utc": "2026-08-15T14:59:59Z"},
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_back_prev.status_code == 200
            r_back_ok = await _post_cmd(
                client,
                tok,
                op_id="op-bnd-back-a",
                command_type="trip.update_boundaries",
                entity_id=trip_id,
                base_version=v_trip,
                now=now,
                payload={
                    "end_at_utc": "2026-08-15T14:59:59Z",
                    "rule_set_version": LIFECYCLE_RULE_SET_VERSION,
                    "preview_input_hash": r_back_prev.json()["preview_input_hash"],
                    "preview_token": r_back_prev.json()["preview_token"],
                },
            )
            assert r_back_ok.status_code == 200, r_back_ok.text
            v_trip = int(r_back_ok.json()["version"])
            gen_a2_key = next(
                m["dedup_key"]
                for m in store.r1_1.outbox_messages
                if m["status"] == "PENDING" and m["event_type"] == "trip.lifecycle.transition"
            )
            assert gen_a2_key != gen_b_key
            assert f":gen{v_trip}" in gen_a2_key

            # ACTIVE trip CANNOT be soft-deleted (409)
            r_del_active = await _post_cmd(
                client,
                tok,
                op_id="op-del-active-denied",
                command_type="trip.delete",
                entity_id=trip_id,
                base_version=v_trip,
                now=restore_now,
                payload={},
            )
            assert r_del_active.status_code == 409

            # 5. Complete -> Archive -> Restore(ARCHIVE) -> cannot reactivate!
            r_comp = await _post_cmd(
                client,
                tok,
                op_id="op-complete-1",
                command_type="trip.complete",
                entity_id=trip_id,
                base_version=v_trip,
                now=restore_now,
                payload={"confirm_complete": True},
            )
            assert r_comp.status_code == 200, r_comp.text
            v_trip = int(r_comp.json()["version"])
            assert store.trips[trip_id].status == TripStatus.COMPLETED

            r_arch = await _post_cmd(
                client,
                tok,
                op_id="op-archive-1",
                command_type="trip.archive",
                entity_id=trip_id,
                base_version=v_trip,
                now=restore_now,
                payload={},
            )
            assert r_arch.status_code == 200, r_arch.text
            v_trip = int(r_arch.json()["version"])
            assert store.trips[trip_id].status == TripStatus.ARCHIVED
            assert store.trips[trip_id].previous_status == "COMPLETED"

            # Sync v1/v2/v3 compatibility check while previous_status & alert_settings are set
            for pv in (1, 2, 3):
                r_sn = await client.get(
                    f"/api/v1/sync/snapshot?protocol_version={pv}",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_sn.status_code == 200, r_sn.text
                sn = r_sn.json()
                trip_item = sn["items"][0]
                if pv < 3:
                    assert set(trip_item.keys()) == TRIP_V1_SYNC_KEYS
                else:
                    assert set(trip_item.keys()) == TRIP_V1_SYNC_KEYS | {
                        "previous_status",
                        "alert_settings",
                    }
                    assert trip_item["previous_status"] == "COMPLETED"
                    assert trip_item["alert_settings"]["long_travel_minutes"] == 45
                if pv == 1:
                    assert sn["checksum_sha256"] == compute_snapshot_checksum(
                        snapshot_cursor=sn["snapshot_cursor"],
                        authorized_scopes=sn["authorized_scopes"],
                        items=sn["items"],
                        tombstones=sn["tombstones"],
                    )
                elif pv == 2:
                    assert sn["checksum_sha256"] == compute_snapshot_checksum_v2(
                        snapshot_cursor=sn["snapshot_cursor"],
                        authorized_scopes=sn["authorized_scopes"],
                        items=sn["items"],
                        tombstones=sn["tombstones"],
                        candidate_routes=sn["candidate_routes"],
                        candidate_route_tombstones=sn["candidate_route_tombstones"],
                        trip_plans=sn["trip_plans"],
                        trip_budgets=sn["trip_budgets"],
                    )
                else:
                    assert sn["checksum_sha256"] == compute_snapshot_checksum_v3(
                        snapshot_cursor=sn["snapshot_cursor"],
                        authorized_scopes=sn["authorized_scopes"],
                        items=sn["items"],
                        tombstones=sn["tombstones"],
                        candidate_routes=sn["candidate_routes"],
                        candidate_route_tombstones=sn["candidate_route_tombstones"],
                        trip_plans=sn["trip_plans"],
                        trip_budgets=sn["trip_budgets"],
                        places=sn["places"],
                        wishlist_items=sn["wishlist_items"],
                        wishlist_item_tombstones=sn["wishlist_item_tombstones"],
                        bookings=sn["bookings"],
                        booking_tombstones=sn["booking_tombstones"],
                        schedule_items=sn["schedule_items"],
                        schedule_item_tombstones=sn["schedule_item_tombstones"],
                        trip_lodgings=sn["trip_lodgings"],
                        trip_lodging_tombstones=sn["trip_lodging_tombstones"],
                        checklist_items=sn["checklist_items"],
                        checklist_item_tombstones=sn["checklist_item_tombstones"],
                    )

                r_ch = await client.get(
                    f"/api/v1/sync/changes?protocol_version={pv}",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r_ch.status_code == 200
                trip_upserts = [
                    c
                    for c in r_ch.json()["changes"]
                    if c["entity_type"] == "trip" and c["change_type"] == "UPSERT"
                ]
                assert trip_upserts
                if pv < 3:
                    assert all(set(c["payload"].keys()) == TRIP_V1_SYNC_KEYS for c in trip_upserts)
                else:
                    assert all(
                        set(c["payload"].keys())
                        == TRIP_V1_SYNC_KEYS | {"previous_status", "alert_settings"}
                        for c in trip_upserts
                    )

            # Archive restore -> exact COMPLETED & previous_status cleared
            r_unarch = await _post_cmd(
                client,
                tok,
                op_id="op-unarchive-1",
                command_type="trip.restore",
                entity_id=trip_id,
                base_version=v_trip,
                now=restore_now,
                payload={"restore_kind": "ARCHIVE"},
            )
            assert r_unarch.status_code == 200, r_unarch.text
            v_trip = int(r_unarch.json()["version"])
            assert store.trips[trip_id].status == TripStatus.COMPLETED
            assert store.trips[trip_id].previous_status is None

            # Idempotent replay returns exact same committed receipt
            r_unarch_replay = await _post_cmd(
                client,
                tok,
                op_id="op-unarchive-1",
                command_type="trip.restore",
                entity_id=trip_id,
                base_version=v_trip - 1,
                now=restore_now,
                payload={"restore_kind": "ARCHIVE"},
            )
            assert r_unarch_replay.status_code == 200
            assert r_unarch_replay.json() == {**r_unarch.json(), "replayed": True}

            # Terminal trip CANNOT reactivate
            r_react = await _post_cmd(
                client,
                tok,
                op_id="op-reactivate-fail",
                command_type="trip.activate",
                entity_id=trip_id,
                base_version=v_trip,
                now=restore_now,
                payload={},
            )
            assert r_react.status_code == 422

            # Soft-delete again, advance to EXACT deleted_at + 30 days -> REJECTED!
            r_del2 = await _post_cmd(
                client,
                tok,
                op_id="op-trash-2",
                command_type="trip.delete",
                entity_id=trip_id,
                base_version=v_trip,
                now=restore_now,
                payload={},
            )
            assert r_del2.status_code == 200
            v_trip = int(r_del2.json()["version"])
            exact_30d = restore_now + timedelta(days=30)
            clock.set(exact_30d)
            tok_30d = _make_token(
                priv, issuer=jwks.issuer, sub="solo-life", now=exact_30d, session_id=sess_id
            )
            r_exp = await _post_cmd(
                client,
                tok_30d,
                op_id="op-restore-expired",
                command_type="trip.restore",
                entity_id=trip_id,
                base_version=v_trip,
                now=exact_30d,
                payload={"restore_kind": "TRASH"},
            )
            assert r_exp.status_code == 422
            assert "TRASH_RETENTION_WINDOW_EXPIRED" in r_exp.json()["blocking_reasons"]


@pytest.mark.asyncio
async def test_b3_settings_drive_live_conflicts_and_invalidate_execution_previews() -> None:
    now = datetime(2026, 8, 1, 12, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)

    with _running_ec_jwks() as (jwks, priv):
        store, app = _build_full_app(clock, jwks)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            tok, _ = await _bootstrap_user(client, priv, jwks.issuer, sub="solo-settings", now=now)
            trip_id, plan_id, v_trip, _v_plan, leg_key = await _create_planning_trip_with_plan(
                client,
                tok,
                now=now,
                start_at_utc=datetime(2026, 8, 10, 0, 0, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 8, 15, 0, 0, 0, tzinfo=UTC),
            )

            # Add two consecutive schedule items with a 40-minute travel segment between them
            si1 = uuid4()
            r1 = await _post_cmd(
                client,
                tok,
                op_id="op-si-1",
                command_type="schedule.item.create",
                entity_id=si1,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "item_key": "item-1",
                    "title": "Sensoji Temple",
                    "kind": "SINGLE_PLACE",
                    "fixity": "FLEXIBLE",
                    "leg_key": leg_key,
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-08-10",
                    "local_time": "09:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                },
            )
            assert r1.status_code == 201, r1.text
            v_plan = next(
                a["committed_version"]
                for a in r1.json()["affected_entities"]
                if a["entity_type"] == "trip_plan"
            )

            si2 = uuid4()
            r2 = await _post_cmd(
                client,
                tok,
                op_id="op-si-2",
                command_type="schedule.item.create",
                entity_id=si2,
                now=now,
                payload={
                    "trip_id": str(trip_id),
                    "item_key": "item-2",
                    "title": "Shibuya Sky",
                    "kind": "SINGLE_PLACE",
                    "fixity": "FLEXIBLE",
                    "leg_key": leg_key,
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-08-10",
                    "local_time": "11:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                    "segment_transport": {
                        "from_item_id": "item-1",
                        "mode": "PUBLIC_TRANSIT",
                        "duration_minutes": 40,
                    },
                },
            )
            assert r2.status_code == 201, r2.text
            v_plan = next(
                a["committed_version"]
                for a in r2.json()["affected_entities"]
                if a["entity_type"] == "trip_plan"
            )

            # Default long_travel_minutes = 60 -> 40 min travel does NOT emit LONG_TRAVEL_SEGMENT
            r_conf0 = await client.get(
                f"/api/v1/trips/{trip_id}/conflicts",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_conf0.status_code == 200, r_conf0.text
            codes0 = [f["code"] for f in r_conf0.json()["yellow_warnings"]]
            assert "LONG_TRAVEL_SEGMENT" not in codes0

            # Lower threshold to 30 min -> LONG_TRAVEL_SEGMENT immediately appears!
            r_set1 = await _post_cmd(
                client,
                tok,
                op_id="op-set-30",
                command_type="trip.settings.update",
                entity_id=trip_id,
                base_version=v_trip,
                now=now,
                payload={"long_travel_minutes": 30},
            )
            assert r_set1.status_code == 200, r_set1.text
            v_trip = int(r_set1.json()["version"])

            r_conf1 = await client.get(
                f"/api/v1/trips/{trip_id}/conflicts",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_conf1.status_code == 200
            codes1 = [f["code"] for f in r_conf1.json()["yellow_warnings"]]
            assert "LONG_TRAVEL_SEGMENT" in codes1

            # Take a Ripple Shift preview under threshold=30
            r_rp = await client.post(
                f"/api/v1/trips/{trip_id}/schedule/ripple-shift/preview",
                json={
                    "request": {
                        "scope_leg_id": leg_key,
                        "scope_day_index": 1,
                        "anchor_item_id": "item-1",
                        "delta_minutes": 15,
                    }
                },
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_rp.status_code == 200, r_rp.text
            rp_data = r_rp.json()

            # Reset settings to defaults (long_travel_minutes=90) -> old Ripple Shift Apply is 409!
            r_reset = await _post_cmd(
                client,
                tok,
                op_id="op-set-reset",
                command_type="trip.settings.update",
                entity_id=trip_id,
                base_version=v_trip,
                now=now,
                payload={"reset_to_defaults": True},
            )
            assert r_reset.status_code == 200, r_reset.text
            assert store.trips[trip_id].alert_settings == DEFAULT_ALERT_SETTINGS

            r_rp_apply = await _post_cmd(
                client,
                tok,
                op_id="op-rp-stale-settings",
                command_type="schedule.ripple_shift.apply",
                entity_id=plan_id,
                base_version=v_plan,
                now=now,
                payload={
                    "request": {
                        "scope_leg_id": leg_key,
                        "scope_day_index": 1,
                        "anchor_item_id": "item-1",
                        "delta_minutes": 15,
                    },
                    "rule_set_version": rp_data["rule_set_version"],
                    "preview_input_hash": rp_data["preview_input_hash"],
                    "preview_token": rp_data["preview_token"],
                },
            )
            assert r_rp_apply.status_code == 409
            assert r_rp_apply.json()["code"] == "REPREVIEW_REQUIRED"


@pytest.mark.asyncio
async def test_b3_cancel_preview_stale_and_failure_rollback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 8, 1, 12, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)

    with _running_ec_jwks() as (jwks, priv):
        store, app = _build_full_app(clock, jwks)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            tok, _ = await _bootstrap_user(client, priv, jwks.issuer, sub="solo-cancel", now=now)
            trip_id, _, v_trip, _, _ = await _create_planning_trip_with_plan(
                client,
                tok,
                now=now,
                start_at_utc=datetime(2026, 8, 10, 0, 0, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 8, 15, 0, 0, 0, tzinfo=UTC),
            )

            r_prev = await client.post(
                f"/api/v1/trips/{trip_id}/cancel/preview",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_prev.status_code == 200, r_prev.text
            cp = r_prev.json()
            assert cp["can_apply"] is True

            # Inject outbox write failure -> full UoW rollback, zero partial state!
            from tests.api.test_trips_and_sync_api import _InMemorySyncUoW

            orig_enqueue = _InMemorySyncUoW.enqueue_outbox

            async def _boom(self: Any, msg: Any) -> None:
                raise RuntimeError("injected-outbox-failure")

            monkeypatch.setattr(_InMemorySyncUoW, "enqueue_outbox", _boom)
            changes_before = len(store.sync_changes)
            audits_before = len(store.accounts_store.audit_events)
            r_boom = await _post_cmd(
                client,
                tok,
                op_id="op-cancel-boom",
                command_type="trip.cancel",
                entity_id=trip_id,
                base_version=v_trip,
                now=now,
                payload={
                    "confirm_cancel": True,
                    "rule_set_version": LIFECYCLE_RULE_SET_VERSION,
                    "preview_input_hash": cp["preview_input_hash"],
                    "preview_token": cp["preview_token"],
                },
            )
            assert r_boom.status_code == 500
            assert store.trips[trip_id].status == TripStatus.PLANNING
            assert store.trips[trip_id].version == v_trip
            assert len(store.sync_changes) == changes_before
            assert len(store.accounts_store.audit_events) == audits_before

            # Restore normal enqueue -> confirmed Apply succeeds atomically!
            monkeypatch.setattr(_InMemorySyncUoW, "enqueue_outbox", orig_enqueue)
            r_ok = await _post_cmd(
                client,
                tok,
                op_id="op-cancel-boom",
                command_type="trip.cancel",
                entity_id=trip_id,
                base_version=v_trip,
                now=now,
                payload={
                    "confirm_cancel": True,
                    "rule_set_version": LIFECYCLE_RULE_SET_VERSION,
                    "preview_input_hash": cp["preview_input_hash"],
                    "preview_token": cp["preview_token"],
                },
            )
            assert r_ok.status_code == 200, r_ok.text
            assert store.trips[trip_id].status == TripStatus.CANCELLED
            assert any(
                m["event_type"] == "reminder.trip.lifecycle.cancelled" and m["status"] == "PENDING"
                for m in store.r1_1.outbox_messages
            )
            assert isinstance(store, _InMemorySyncStore)


@pytest.mark.asyncio
async def test_b3_f1_trash_restore_reminder_namespace_never_collides_with_child_updates() -> None:
    """B3-F1 regression: TRASH restore + child due-date round-trip + repeat restore."""
    t0 = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
    clock = _MutableClock(t0)

    with _running_ec_jwks() as (jwks, priv):
        store, app = _build_full_app(clock, jwks)  # type: ignore[arg-type]
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            tok, _ = await _bootstrap_user(client, priv, jwks.issuer, sub="solo-b3-f1", now=t0)
            trip_id, _plan_id, v_trip, _, leg_key = await _create_planning_trip_with_plan(
                client,
                tok,
                now=t0,
                start_at_utc=datetime(2026, 12, 18, 0, 0, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 12, 23, 0, 0, 0, tzinfo=UTC),
            )
            assert v_trip == 2

            # Create checklist v1 (due 2026-12-19) & booking v1 (future deadline + start)
            cl_id = uuid4()
            r_cl = await _post_cmd(
                client,
                tok,
                op_id="op-f1-cl-create",
                command_type="checklist.item.create",
                entity_id=cl_id,
                now=t0,
                payload={
                    "trip_id": str(trip_id),
                    "title": "Pack Passport",
                    "phase": "DOCUMENTS",
                    "due_date": "2026-12-19",
                },
            )
            assert r_cl.status_code == 201, r_cl.text
            v_cl = int(r_cl.json()["version"])
            assert v_cl == 1

            bk_id = uuid4()
            r_bk = await _post_cmd(
                client,
                tok,
                op_id="op-f1-bk-create",
                command_type="booking.upsert",
                entity_id=bk_id,
                now=t0,
                payload={
                    "trip_id": str(trip_id),
                    "booking_key": "bk-f1-rail",
                    "title": "Shinkansen Reserved",
                    "target_kind": "LEG",
                    "target_id": leg_key,
                    "is_hard_booking": True,
                    "scheduled_day": 2,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-12-20T01:00:00Z",
                    "end_utc": "2026-12-20T03:00:00Z",
                    "iana_timezone": "Asia/Tokyo",
                    "free_cancellation_deadline_utc": "2026-12-19T01:00:00Z",
                },
            )
            assert r_bk.status_code == 201, r_bk.text
            v_bk = int(r_bk.json()["version"])
            assert v_bk == 1

            # Soft-delete (trip v3) -> TRASH restore (trip v4)
            r_del = await _post_cmd(
                client,
                tok,
                op_id="op-f1-del-1",
                command_type="trip.delete",
                entity_id=trip_id,
                base_version=v_trip,
                now=t0,
                payload={},
            )
            assert r_del.status_code == 200, r_del.text
            v_trip = int(r_del.json()["version"])
            assert v_trip == 3

            r_res = await _post_cmd(
                client,
                tok,
                op_id="op-f1-res-1",
                command_type="trip.restore",
                entity_id=trip_id,
                base_version=v_trip,
                now=t0,
                payload={"restore_kind": "TRASH"},
            )
            assert r_res.status_code == 200, r_res.text
            v_trip = int(r_res.json()["version"])
            assert v_trip == 4

            # Restored reminders live in disjoint local_hook_restore channel keyed by trip.version!
            cl_pending_after_restore = [
                m
                for m in store.r1_1.outbox_messages
                if m["aggregate_id"] == str(cl_id)
                and m["event_type"] == "reminder.checklist.scheduled"
                and m["status"] == "PENDING"
            ]
            assert len(cl_pending_after_restore) == 1
            assert "local_hook_restore:" in cl_pending_after_restore[0]["dedup_key"]
            assert ":gen4" in cl_pending_after_restore[0]["dedup_key"]

            # Exact reviewer repro: update due_date Dec 20 (v2), title edits (v3, v4),
            # then return to original Dec 19 at checklist v5 (equals old cl.v1 + trip.v4 = 5)!
            for op_suffix, patch in (
                ("v2", {"due_date": "2026-12-20"}),
                ("v3", {"title": "Pack Passport & Visa"}),
                ("v4", {"title": "Pack Passport + Visa + Copies"}),
                ("v5", {"due_date": "2026-12-19"}),
            ):
                r_upd = await _post_cmd(
                    client,
                    tok,
                    op_id=f"op-f1-cl-{op_suffix}",
                    command_type="checklist.item.update",
                    entity_id=cl_id,
                    base_version=v_cl,
                    now=t0,
                    payload=patch,
                )
                assert r_upd.status_code == 200, r_upd.text
                v_cl = int(r_upd.json()["version"])
            assert v_cl == 5

            cl_pending_final = [
                m
                for m in store.r1_1.outbox_messages
                if m["aggregate_id"] == str(cl_id)
                and m["event_type"] == "reminder.checklist.scheduled"
                and m["status"] == "PENDING"
            ]
            assert len(cl_pending_final) == 1
            assert ":local_hook:" in cl_pending_final[0]["dedup_key"]
            assert "2026-12-19T09:00:00Z:gen5" in cl_pending_final[0]["dedup_key"]

            # Same round-trip proof for booking (v2 -> v3 -> v4 -> v5 returning to original times!)
            for op_suffix, start_iso, dl_iso in (
                ("v2", "2026-12-21T01:00:00Z", "2026-12-20T01:00:00Z"),
                ("v3", "2026-12-21T02:00:00Z", "2026-12-20T02:00:00Z"),
                ("v4", "2026-12-21T03:00:00Z", "2026-12-20T03:00:00Z"),
                ("v5", "2026-12-20T01:00:00Z", "2026-12-19T01:00:00Z"),
            ):
                r_bku = await _post_cmd(
                    client,
                    tok,
                    op_id=f"op-f1-bk-{op_suffix}",
                    command_type="booking.upsert",
                    entity_id=bk_id,
                    base_version=v_bk,
                    now=t0,
                    payload={
                        "trip_id": str(trip_id),
                        "booking_key": "bk-f1-rail",
                        "title": "Shinkansen Reserved",
                        "target_kind": "LEG",
                        "target_id": leg_key,
                        "is_hard_booking": True,
                        "scheduled_day": 2,
                        "time_basis": "FIXED_INSTANT",
                        "start_utc": start_iso,
                        "end_utc": "2026-12-22T04:00:00Z",
                        "iana_timezone": "Asia/Tokyo",
                        "free_cancellation_deadline_utc": dl_iso,
                    },
                )
                assert r_bku.status_code == 200, r_bku.text
                v_bk = int(r_bku.json()["version"])
            assert v_bk == 5

            bk_pending_final = [
                m
                for m in store.r1_1.outbox_messages
                if m["aggregate_id"] == str(bk_id)
                and m["event_type"] == "reminder.booking.changed"
                and m["status"] == "PENDING"
            ]
            assert len(bk_pending_final) == 2
            assert all(":local_hook:" in m["dedup_key"] for m in bk_pending_final)
            assert all(m["dedup_key"].endswith(":gen5") for m in bk_pending_final)

            # Repeat delete -> restore without editing child: uses strictly monotonic trip.version=6
            r_del2 = await _post_cmd(
                client,
                tok,
                op_id="op-f1-del-2",
                command_type="trip.delete",
                entity_id=trip_id,
                base_version=v_trip,
                now=t0,
                payload={},
            )
            assert r_del2.status_code == 200
            v_trip = int(r_del2.json()["version"])
            r_res2 = await _post_cmd(
                client,
                tok,
                op_id="op-f1-res-2",
                command_type="trip.restore",
                entity_id=trip_id,
                base_version=v_trip,
                now=t0,
                payload={"restore_kind": "TRASH"},
            )
            assert r_res2.status_code == 200
            v_trip = int(r_res2.json()["version"])
            assert v_trip == 6

            cl_pending_repeat = [
                m
                for m in store.r1_1.outbox_messages
                if m["aggregate_id"] == str(cl_id)
                and m["event_type"] == "reminder.checklist.scheduled"
                and m["status"] == "PENDING"
            ]
            assert len(cl_pending_repeat) == 1
            assert "local_hook_restore:" in cl_pending_repeat[0]["dedup_key"]
            assert cl_pending_repeat[0]["dedup_key"].endswith(":gen6")
            assert leg_key


@pytest.mark.asyncio
async def test_b3_f2_skipping_hard_booking_item_does_not_bypass_active_shortening_guard() -> None:
    """B3-F2 API regression: SKIPPED linked item keeps future ACTIVE HardBooking protected."""
    t0 = datetime(2026, 12, 16, 10, 0, 0, tzinfo=UTC)
    clock = _MutableClock(t0)

    with _running_ec_jwks() as (jwks, priv):
        store, app = _build_full_app(clock, jwks)  # type: ignore[arg-type]
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            tok, _ = await _bootstrap_user(client, priv, jwks.issuer, sub="solo-b3-f2", now=t0)
            trip_id, _plan_id, v_trip, _, leg_key = await _create_planning_trip_with_plan(
                client,
                tok,
                now=t0,
                start_at_utc=datetime(2026, 12, 15, 0, 0, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC),
            )
            r_act = await _post_cmd(
                client,
                tok,
                op_id="op-f2-activate",
                command_type="trip.activate",
                entity_id=trip_id,
                base_version=v_trip,
                now=t0,
                payload={},
            )
            assert r_act.status_code == 200, r_act.text
            v_trip = int(r_act.json()["version"])

            bk_id = uuid4()
            r_bk = await _post_cmd(
                client,
                tok,
                op_id="op-f2-bk",
                command_type="booking.upsert",
                entity_id=bk_id,
                now=t0,
                payload={
                    "trip_id": str(trip_id),
                    "booking_key": "bk-future-18",
                    "title": "TeamLab Borderless",
                    "target_kind": "LEG",
                    "target_id": leg_key,
                    "is_hard_booking": True,
                    "scheduled_day": 4,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-12-18T01:00:00Z",
                    "end_utc": "2026-12-18T02:00:00Z",
                    "iana_timezone": "Asia/Tokyo",
                },
            )
            assert r_bk.status_code == 201, r_bk.text
            v_bk = int(r_bk.json()["version"])
            linked_si_ack = next(
                a for a in r_bk.json()["affected_entities"] if a["entity_type"] == "schedule_item"
            )
            si_id = UUID(str(linked_si_ack["entity_id"]))
            v_si = int(linked_si_ack["committed_version"])

            # Mark linked HARD_BOOKING schedule item as SKIPPED (execution-only!)
            r_skip = await _post_cmd(
                client,
                tok,
                op_id="op-f2-skip",
                command_type="schedule.item.set_status",
                entity_id=si_id,
                base_version=v_si,
                now=t0,
                payload={"execution_status": "SKIPPED"},
            )
            assert r_skip.status_code == 200, r_skip.text

            # Shortening ACTIVE trip end to Dec 17 MUST STILL BE BLOCKED!
            r_prev = await client.post(
                f"/api/v1/trips/{trip_id}/boundaries/preview",
                json={"end_at_utc": "2026-12-17T12:00:00Z"},
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_prev.status_code == 200, r_prev.text
            bp = r_prev.json()
            assert bp["can_apply"] is False
            assert "ACTIVE_TRIP_END_SHORTEN_BLOCKED_BY_HARD_BOOKING" in bp["blocking_reasons"]
            assert str(bk_id) in bp["protected_hard_booking_ids"]

            r_apply_blocked = await _post_cmd(
                client,
                tok,
                op_id="op-f2-shorten-blocked",
                command_type="trip.update_boundaries",
                entity_id=trip_id,
                base_version=v_trip,
                now=t0,
                payload={
                    "end_at_utc": "2026-12-17T12:00:00Z",
                    "rule_set_version": bp["rule_set_version"],
                    "preview_input_hash": bp["preview_input_hash"],
                    "preview_token": bp["preview_token"],
                    "confirm_hard_booking_impact": True,
                },
            )
            assert r_apply_blocked.status_code == 422, r_apply_blocked.text
            assert store.trips[trip_id].end_at_utc == datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)

            # Explicit booking.cancel lifts the guard lawfully!
            r_cancel_bk = await _post_cmd(
                client,
                tok,
                op_id="op-f2-bk-cancel",
                command_type="booking.cancel",
                entity_id=bk_id,
                base_version=v_bk,
                now=t0,
                payload={"reason": "Plan shortened"},
            )
            assert r_cancel_bk.status_code == 200, r_cancel_bk.text
            r_prev2 = await client.post(
                f"/api/v1/trips/{trip_id}/boundaries/preview",
                json={"end_at_utc": "2026-12-17T12:00:00Z"},
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_prev2.status_code == 200, r_prev2.text
            bp2 = r_prev2.json()
            assert bp2["can_apply"] is True
            assert bp2["protected_hard_booking_ids"] == []


@pytest.mark.asyncio
async def test_b3_f3_boundary_shift_reconciles_schedule_and_materialized() -> None:
    """B3-F3 API regression: explicit decision + atomic parking + stale materialized cleanup."""
    t0 = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC)
    clock = _MutableClock(t0)

    with _running_ec_jwks() as (jwks, priv):
        store, app = _build_full_app(clock, jwks)  # type: ignore[arg-type]
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            tok, _ = await _bootstrap_user(client, priv, jwks.issuer, sub="solo-b3-f3", now=t0)
            trip_id, plan_id, v_trip, v_plan, leg_key = await _create_planning_trip_with_plan(
                client,
                tok,
                now=t0,
                start_at_utc=datetime(2026, 12, 15, 0, 0, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC),
            )

            # Create Day-1 ordinary FIXED_LOCAL item (out of range once start -> Dec 16 07:00Z)
            flex_id = uuid4()
            r_flex = await _post_cmd(
                client,
                tok,
                op_id="op-f3-flex",
                command_type="schedule.item.create",
                entity_id=flex_id,
                now=t0,
                payload={
                    "trip_id": str(trip_id),
                    "item_key": "dated-flex",
                    "title": "Day 1 Arrival Rest",
                    "kind": "FREE_REST",
                    "fixity": "FLEXIBLE",
                    "leg_key": leg_key,
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-15",
                    "local_time": "16:30:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 60,
                },
            )
            assert r_flex.status_code == 201, r_flex.text

            # Create Day-3 ordinary item (stays IN RANGE!)
            stay_id = uuid4()
            r_stay = await _post_cmd(
                client,
                tok,
                op_id="op-f3-stay",
                command_type="schedule.item.create",
                entity_id=stay_id,
                now=t0,
                payload={
                    "trip_id": str(trip_id),
                    "item_key": "dated-stay",
                    "title": "Day 3 Museum",
                    "kind": "FREE_REST",
                    "fixity": "FLEXIBLE",
                    "leg_key": leg_key,
                    "day_index": 3,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-17",
                    "local_time": "11:00:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 90,
                },
            )
            assert r_stay.status_code == 201, r_stay.text
            stay_ver_before = int(r_stay.json()["version"])

            # Materialize dates from 2026-12-15 so trip_plans.materialized_events is populated!
            r_mat_prev = await client.post(
                f"/api/v1/trips/{trip_id}/dates/materialize/preview",
                json={"trip_start_date": "2026-12-15"},
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_mat_prev.status_code == 200, r_mat_prev.text
            mp = r_mat_prev.json()
            cur_plan_rev = store.r1_1.plans[plan_id].plan_revision
            r_mat_apply = await _post_cmd(
                client,
                tok,
                op_id="op-f3-materialize",
                command_type="plan.dates.materialize",
                entity_id=plan_id,
                base_version=cur_plan_rev,
                now=t0,
                payload={
                    "trip_start_date": "2026-12-15",
                    "rule_set_version": mp["rule_set_version"],
                    "preview_input_hash": mp["preview_input_hash"],
                    "preview_token": mp["preview_token"],
                    "resolutions": {},
                },
            )
            assert r_mat_apply.status_code == 200, r_mat_apply.text
            v_trip = store.trips[trip_id].version
            assert any(
                ev.item_id == "dated-flex" for ev in store.r1_1.plans[plan_id].materialized_events
            )
            assert any(
                ev.item_id == "dated-stay" for ev in store.r1_1.plans[plan_id].materialized_events
            )

            # Preview moving start_at_utc forward to 2026-12-16T07:00:00Z
            r_prev = await client.post(
                f"/api/v1/trips/{trip_id}/boundaries/preview",
                json={"start_at_utc": "2026-12-16T07:00:00Z"},
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_prev.status_code == 200, r_prev.text
            bp = r_prev.json()
            assert bp["can_apply"] is True
            assert bp["requires_schedule_item_decision"] is True
            assert str(flex_id) in bp["out_of_range_schedule_item_ids"]
            assert str(stay_id) not in bp["out_of_range_schedule_item_ids"]
            assert "dated-flex" in bp["affected_materialized_event_ids"]
            assert "dated-stay" not in bp["affected_materialized_event_ids"]

            # 1. Apply WITHOUT out_of_range_schedule_decision -> 422 with ZERO DB writes!
            r_no_dec = await _post_cmd(
                client,
                tok,
                op_id="op-f3-no-dec",
                command_type="trip.update_boundaries",
                entity_id=trip_id,
                base_version=v_trip,
                now=t0,
                payload={
                    "start_at_utc": "2026-12-16T07:00:00Z",
                    "rule_set_version": bp["rule_set_version"],
                    "preview_input_hash": bp["preview_input_hash"],
                    "preview_token": bp["preview_token"],
                },
            )
            assert r_no_dec.status_code == 422, r_no_dec.text
            assert "SCHEDULE_IMPACT_DECISION_REQUIRED" in r_no_dec.json()["blocking_reasons"]
            assert store.trips[trip_id].version == v_trip
            assert store.r1_1.schedule_items[flex_id].plan_status == "SCHEDULED"

            # 2. Apply WITH PARK_NEEDS_REVIEW -> atomic reconcile across items & plan
            r_ok = await _post_cmd(
                client,
                tok,
                op_id="op-f3-apply-park",
                command_type="trip.update_boundaries",
                entity_id=trip_id,
                base_version=v_trip,
                now=t0,
                payload={
                    "start_at_utc": "2026-12-16T07:00:00Z",
                    "rule_set_version": bp["rule_set_version"],
                    "preview_input_hash": bp["preview_input_hash"],
                    "preview_token": bp["preview_token"],
                    "out_of_range_schedule_decision": "PARK_NEEDS_REVIEW",
                },
            )
            assert r_ok.status_code == 200, r_ok.text
            affected_types = {a["entity_type"] for a in r_ok.json()["affected_entities"]}
            assert {"trip", "schedule_item", "trip_plan"}.issubset(affected_types)

            parked_flex = store.r1_1.schedule_items[flex_id]
            assert parked_flex.plan_status == "NEEDS_REVIEW"
            assert parked_flex.day_index is None
            assert parked_flex.time_basis == "FIXED_LOCAL"
            assert str(parked_flex.local_date) == "2026-12-15"
            assert parked_flex.start_utc == datetime(2026, 12, 15, 7, 30, 0, tzinfo=UTC)

            # Unaffected Day-3 item stays SCHEDULED and untouched!
            kept_stay = store.r1_1.schedule_items[stay_id]
            assert kept_stay.plan_status == "SCHEDULED"
            assert kept_stay.day_index == 3
            assert kept_stay.version == stay_ver_before

            # Plan projections updated: stale dated-flex removed from materialized_events,
            # dated-stay retained, and open SCHEDULE_ITEM NeedsReviewEntry created!
            updated_plan = store.r1_1.plans[plan_id]
            mat_ids_after = {ev.item_id for ev in updated_plan.materialized_events}
            assert "dated-flex" not in mat_ids_after
            assert "dated-stay" in mat_ids_after
            assert any(
                nr.source_kind == "SCHEDULE_ITEM"
                and nr.source_id == "dated-flex"
                and nr.resolution_status == "OPEN"
                for nr in updated_plan.needs_review
            )
            assert v_plan >= 1


@pytest.mark.asyncio
async def test_b3_f5_materialized_done_history_preserved_across_boundary_apply() -> None:
    """B3-F5 API regression: materialized past-DONE history stays immutable alongside controls."""
    now = datetime(2026, 12, 15, 9, 0, 0, tzinfo=UTC)
    clock = _MutableClock(now)

    with _running_ec_jwks() as (jwks, priv):
        store, app = _build_full_app(clock, jwks)  # type: ignore[arg-type]
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            tok, _ = await _bootstrap_user(client, priv, jwks.issuer, sub="solo-b3-f5", now=now)

            # --- 1. Exact reviewer repro: materialized past-DONE item alone ---
            t1_id, p1_id, _v1, _, leg1 = await _create_planning_trip_with_plan(
                client,
                tok,
                now=now,
                start_at_utc=datetime(2026, 12, 15, 0, 0, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC),
            )
            done_id = uuid4()
            r_done_create = await _post_cmd(
                client,
                tok,
                op_id="op-f5-done-create",
                command_type="schedule.item.create",
                entity_id=done_id,
                now=now,
                payload={
                    "trip_id": str(t1_id),
                    "item_key": "dated-flex",
                    "title": "Completed Day 1 Visit",
                    "kind": "FREE_REST",
                    "fixity": "FLEXIBLE",
                    "leg_key": leg1,
                    "day_index": 1,
                    "time_basis": "FIXED_LOCAL",
                    "local_date": "2026-12-15",
                    "local_time": "16:30:00",
                    "iana_timezone": "Asia/Tokyo",
                    "duration_minutes": 30,
                },
            )
            assert r_done_create.status_code == 201, r_done_create.text
            r_mp1 = await client.post(
                f"/api/v1/trips/{t1_id}/dates/materialize/preview",
                json={"trip_start_date": "2026-12-15"},
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_mp1.status_code == 200, r_mp1.text
            mp1 = r_mp1.json()
            r_ma1 = await _post_cmd(
                client,
                tok,
                op_id="op-f5-mat-1",
                command_type="plan.dates.materialize",
                entity_id=p1_id,
                base_version=store.r1_1.plans[p1_id].plan_revision,
                now=now,
                payload={
                    "trip_start_date": "2026-12-15",
                    "rule_set_version": mp1["rule_set_version"],
                    "preview_input_hash": mp1["preview_input_hash"],
                    "preview_token": mp1["preview_token"],
                    "resolutions": {},
                },
            )
            assert r_ma1.status_code == 200, r_ma1.text
            v_done_before_status = store.r1_1.schedule_items[done_id].version
            r_mark_done = await _post_cmd(
                client,
                tok,
                op_id="op-f5-mark-done",
                command_type="schedule.item.set_status",
                entity_id=done_id,
                base_version=v_done_before_status,
                now=now,
                payload={"execution_status": "DONE"},
            )
            assert r_mark_done.status_code == 200, r_mark_done.text
            v_done_after_mark = store.r1_1.schedule_items[done_id].version
            p1_rev_before = store.r1_1.plans[p1_id].plan_revision
            v_t1 = store.trips[t1_id].version

            r_bp1 = await client.post(
                f"/api/v1/trips/{t1_id}/boundaries/preview",
                json={"start_at_utc": "2026-12-16T07:00:00Z"},
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_bp1.status_code == 200, r_bp1.text
            bp1 = r_bp1.json()
            assert bp1["can_apply"] is True
            assert bp1["requires_schedule_item_decision"] is False
            assert bp1["out_of_range_schedule_item_ids"] == []
            assert bp1["affected_materialized_event_ids"] == []

            # Apply succeeds WITHOUT parking decision and leaves DONE history 100% untouched!
            r_ap1 = await _post_cmd(
                client,
                tok,
                op_id="op-f5-apply-1",
                command_type="trip.update_boundaries",
                entity_id=t1_id,
                base_version=v_t1,
                now=now,
                payload={
                    "start_at_utc": "2026-12-16T07:00:00Z",
                    "rule_set_version": bp1["rule_set_version"],
                    "preview_input_hash": bp1["preview_input_hash"],
                    "preview_token": bp1["preview_token"],
                },
            )
            assert r_ap1.status_code == 200, r_ap1.text
            assert [a["entity_type"] for a in r_ap1.json()["affected_entities"]] == ["trip"]
            done_after = store.r1_1.schedule_items[done_id]
            assert done_after.plan_status == "SCHEDULED"
            assert done_after.execution_status == "DONE"
            assert done_after.day_index == 1
            assert done_after.version == v_done_after_mark
            assert done_after.start_utc == datetime(2026, 12, 15, 7, 30, 0, tzinfo=UTC)
            assert store.r1_1.plans[p1_id].plan_revision == p1_rev_before
            assert any(
                ev.item_id == "dated-flex" for ev in store.r1_1.plans[p1_id].materialized_events
            )
            assert store.r1_1.plans[p1_id].needs_review == ()

            # --- 2. Mixed trip: materialized past-DONE + future-PLANNED + Day-3 + future HB ---
            t2_id, p2_id, _v2, _, leg2 = await _create_planning_trip_with_plan(
                client,
                tok,
                now=now,
                start_at_utc=datetime(2026, 12, 15, 0, 0, 0, tzinfo=UTC),
                end_at_utc=datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC),
            )
            m_done_id = uuid4()
            m_future_id = uuid4()
            m_stay_id = uuid4()
            for op_s, eid, ikey, ldate, ltime, d_idx, dur in (
                ("done", m_done_id, "mix-done", "2026-12-15", "16:30:00", 1, 30),
                ("fut", m_future_id, "mix-future", "2026-12-15", "20:00:00", 1, 30),
                ("stay", m_stay_id, "mix-stay", "2026-12-17", "11:00:00", 3, 60),
            ):
                r_c = await _post_cmd(
                    client,
                    tok,
                    op_id=f"op-f5-mix-{op_s}",
                    command_type="schedule.item.create",
                    entity_id=eid,
                    now=now,
                    payload={
                        "trip_id": str(t2_id),
                        "item_key": ikey,
                        "title": f"Item {op_s}",
                        "kind": "FREE_REST",
                        "fixity": "FLEXIBLE",
                        "leg_key": leg2,
                        "day_index": d_idx,
                        "time_basis": "FIXED_LOCAL",
                        "local_date": ldate,
                        "local_time": ltime,
                        "iana_timezone": "Asia/Tokyo",
                        "duration_minutes": dur,
                    },
                )
                assert r_c.status_code == 201, r_c.text

            hb_id = uuid4()
            r_hb = await _post_cmd(
                client,
                tok,
                op_id="op-f5-mix-hb",
                command_type="booking.upsert",
                entity_id=hb_id,
                now=now,
                payload={
                    "trip_id": str(t2_id),
                    "booking_key": "mix-hb-day4",
                    "title": "Protected Day 4 Flight",
                    "target_kind": "LEG",
                    "target_id": leg2,
                    "is_hard_booking": True,
                    "scheduled_day": 4,
                    "time_basis": "FIXED_INSTANT",
                    "start_utc": "2026-12-18T01:00:00Z",
                    "end_utc": "2026-12-18T02:00:00Z",
                    "iana_timezone": "Asia/Tokyo",
                },
            )
            assert r_hb.status_code == 201, r_hb.text

            r_mp2 = await client.post(
                f"/api/v1/trips/{t2_id}/dates/materialize/preview",
                json={"trip_start_date": "2026-12-15"},
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_mp2.status_code == 200, r_mp2.text
            mp2 = r_mp2.json()
            r_ma2 = await _post_cmd(
                client,
                tok,
                op_id="op-f5-mat-2",
                command_type="plan.dates.materialize",
                entity_id=p2_id,
                base_version=store.r1_1.plans[p2_id].plan_revision,
                now=now,
                payload={
                    "trip_start_date": "2026-12-15",
                    "rule_set_version": mp2["rule_set_version"],
                    "preview_input_hash": mp2["preview_input_hash"],
                    "preview_token": mp2["preview_token"],
                    "resolutions": {},
                },
            )
            assert r_ma2.status_code == 200, r_ma2.text

            r_md = await _post_cmd(
                client,
                tok,
                op_id="op-f5-mix-mark-done",
                command_type="schedule.item.set_status",
                entity_id=m_done_id,
                base_version=store.r1_1.schedule_items[m_done_id].version,
                now=now,
                payload={"execution_status": "DONE"},
            )
            assert r_md.status_code == 200, r_md.text
            m_done_ver = store.r1_1.schedule_items[m_done_id].version
            m_stay_ver = store.r1_1.schedule_items[m_stay_id].version
            v_t2 = store.trips[t2_id].version

            r_bp2 = await client.post(
                f"/api/v1/trips/{t2_id}/boundaries/preview",
                json={"start_at_utc": "2026-12-16T07:00:00Z"},
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_bp2.status_code == 200, r_bp2.text
            bp2 = r_bp2.json()
            assert bp2["requires_schedule_item_decision"] is True
            assert bp2["out_of_range_schedule_item_ids"] == [str(m_future_id)]
            assert bp2["affected_materialized_event_ids"] == ["mix-future"]

            # Confirming PARK_NEEDS_REVIEW parks ONLY mix-future and preserves mix-done immutably!
            r_ap2 = await _post_cmd(
                client,
                tok,
                op_id="op-f5-apply-2",
                command_type="trip.update_boundaries",
                entity_id=t2_id,
                base_version=v_t2,
                now=now,
                payload={
                    "start_at_utc": "2026-12-16T07:00:00Z",
                    "rule_set_version": bp2["rule_set_version"],
                    "preview_input_hash": bp2["preview_input_hash"],
                    "preview_token": bp2["preview_token"],
                    "out_of_range_schedule_decision": "PARK_NEEDS_REVIEW",
                },
            )
            assert r_ap2.status_code == 200, r_ap2.text
            affected_ids = {a["entity_id"] for a in r_ap2.json()["affected_entities"]}
            assert str(m_future_id) in affected_ids
            assert str(m_done_id) not in affected_ids
            assert str(m_stay_id) not in affected_ids

            assert store.r1_1.schedule_items[m_future_id].plan_status == "NEEDS_REVIEW"
            assert store.r1_1.schedule_items[m_future_id].day_index is None

            assert store.r1_1.schedule_items[m_done_id].plan_status == "SCHEDULED"
            assert store.r1_1.schedule_items[m_done_id].execution_status == "DONE"
            assert store.r1_1.schedule_items[m_done_id].day_index == 1
            assert store.r1_1.schedule_items[m_done_id].version == m_done_ver

            assert store.r1_1.schedule_items[m_stay_id].plan_status == "SCHEDULED"
            assert store.r1_1.schedule_items[m_stay_id].day_index == 3
            assert store.r1_1.schedule_items[m_stay_id].version == m_stay_ver

            mat_ids2 = {ev.item_id for ev in store.r1_1.plans[p2_id].materialized_events}
            assert "mix-future" not in mat_ids2
            assert "mix-done" in mat_ids2
            assert "mix-stay" in mat_ids2
            nr_sources = [nr.source_id for nr in store.r1_1.plans[p2_id].needs_review]
            assert nr_sources == ["mix-future"]
