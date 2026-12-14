from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from travel_partner.core.auth import AuthorizationRequest, Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.accounts.domain.policies import R1PolicyAuthorizer
from travel_partner.modules.sync.domain.entities import (
    V1_SYNC_COMMAND_TYPES,
    V3_SYNC_COMMAND_TYPES,
    ZERO_CURSOR,
    SyncCommandType,
    SyncCursor,
    compute_snapshot_checksum,
    compute_snapshot_checksum_v2,
    ensure_command_protocol_version,
    ensure_supported_protocol_version,
)
from travel_partner.modules.trips.domain.entities import (
    Trip,
    TripListCursor,
    TripMode,
    TripStatus,
    trip_scope_id,
)
from travel_partner.modules.trips.domain.validators import (
    validate_base_currency,
    validate_destination_summary,
    validate_expected_travelers,
    validate_optional_trip_timezone,
    validate_trip_notes,
    validate_trip_time_boundaries,
    validate_trip_title,
)

ISSUER = "https://project.supabase.co/auth/v1"


def test_trip_domain_validators_preserve_unicode_and_enforce_bounds() -> None:
    assert validate_trip_title("  Đà Lạt Solo Escape 🌲  ") == "Đà Lạt Solo Escape 🌲"
    assert validate_destination_summary("  Kyoto · 東京  ") == "Kyoto · 東京"
    assert validate_trip_notes("Line 1\n\tLine 2 ✈️") == "Line 1\n\tLine 2 ✈️"
    assert validate_base_currency("VND") == "VND"
    assert validate_base_currency("KWD") == "KWD"
    assert validate_expected_travelers(1) == 1
    assert validate_expected_travelers(20) == 20
    assert validate_optional_trip_timezone(None, field="body.payload.start_timezone") is None
    assert (
        validate_optional_trip_timezone("Asia/Ho_Chi_Minh", field="body.payload.start_timezone")
        == "Asia/Ho_Chi_Minh"
    )

    t0 = datetime(2026, 12, 10, 8, 0, tzinfo=UTC)
    t1 = datetime(2026, 12, 15, 18, 0, tzinfo=UTC)
    assert validate_trip_time_boundaries(t0, t1) == (t0, t1)
    assert validate_trip_time_boundaries(t0, t0) == (t0, t0)

    for bad_title in ("", "   ", "x" * 161, "bad\nline"):
        with pytest.raises(AppError) as exc:
            validate_trip_title(bad_title)
        assert exc.value.code == ErrorCode.VALIDATION_ERROR

    for bad_dest in ("", "   ", "y" * 161, "bad\x00dest"):
        with pytest.raises(AppError) as exc:
            validate_destination_summary(bad_dest)
        assert exc.value.code == ErrorCode.VALIDATION_ERROR

    for bad_notes in ("z" * 2001, "bad\x00note", "bad\x07bell"):
        with pytest.raises(AppError) as exc:
            validate_trip_notes(bad_notes)
        assert exc.value.code == ErrorCode.VALIDATION_ERROR

    for bad_ccy in ("usd", "ZZZ", "BTC"):
        with pytest.raises(AppError) as exc:
            validate_base_currency(bad_ccy)
        assert exc.value.code == ErrorCode.VALIDATION_ERROR

    for bad_travelers in (0, -1, 21, True):
        with pytest.raises(AppError) as exc:
            validate_expected_travelers(bad_travelers)
        assert exc.value.code == ErrorCode.VALIDATION_ERROR

    for bad_tz in ("UTC+7", "EST", "Etc/GMT+7"):
        with pytest.raises(AppError) as exc:
            validate_optional_trip_timezone(bad_tz, field="body.payload.start_timezone")
        assert exc.value.code == ErrorCode.VALIDATION_ERROR

    # Naive timestamps and inverted boundaries must fail closed.
    with pytest.raises(AppError) as exc_naive:
        validate_trip_time_boundaries(datetime(2026, 12, 10, 8, 0), None)
    assert exc_naive.value.code == ErrorCode.VALIDATION_ERROR

    with pytest.raises(AppError) as exc_order:
        validate_trip_time_boundaries(t1, t0)
    assert exc_order.value.code == ErrorCode.VALIDATION_ERROR


def test_trip_list_cursor_and_sync_cursor_edge_bounds() -> None:
    tid = uuid4()
    ts = datetime(2026, 12, 4, 11, 0, 12, 123456, tzinfo=UTC)
    encoded = TripListCursor(updated_at=ts, trip_id=tid).encode()
    decoded = TripListCursor.decode(encoded)
    assert decoded == TripListCursor(updated_at=ts, trip_id=tid)

    for bad_list_cursor in ("", "not-base64!!!", "e30", "eyJpZCI6Im5vdC11dWlkIn0"):
        with pytest.raises(AppError) as exc:
            TripListCursor.decode(bad_list_cursor)
        assert exc.value.code == ErrorCode.VALIDATION_ERROR

    assert SyncCursor.parse("0:0") == ZERO_CURSOR
    max_xid = (2**64) - 1
    max_seq = (2**63) - 1
    max_cur = SyncCursor.parse(f"{max_xid}:{max_seq}")
    assert max_cur == SyncCursor(xid=max_xid, seq=max_seq)
    assert max_cur.format() == f"{max_xid}:{max_seq}"
    assert SyncCursor(10, 1) < SyncCursor(10, 2) < SyncCursor(11, 0)

    for bad_sync_cursor in (
        "",
        "01:0",
        "0:01",
        "-1:0",
        "10:-1",
        "10",
        "10:20:30",
        f"{max_xid + 1}:0",
        f"0:{max_seq + 1}",
        "abc:def",
    ):
        with pytest.raises(AppError) as exc:
            SyncCursor.parse(bad_sync_cursor)
        assert exc.value.code == ErrorCode.VALIDATION_ERROR


def test_protocol_version_and_jcs_snapshot_checksum_parity() -> None:
    ensure_supported_protocol_version(1)
    ensure_supported_protocol_version(2)
    ensure_supported_protocol_version(3)

    for unsupported in (0, 4, 99, True):
        with pytest.raises(AppError) as exc:
            ensure_supported_protocol_version(unsupported)
        assert exc.value.code == ErrorCode.SYNC_PROTOCOL_UNSUPPORTED
        assert exc.value.extensions == {"supported_versions": [1, 2, 3]}

    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    trip_id = uuid4()
    trip = Trip(
        id=trip_id,
        owner_account_id=uuid4(),
        scope_id=trip_scope_id(trip_id),
        mode=TripMode.SOLO,
        status=TripStatus.EXPLORING,
        title="Hội An Solo",
        destination_summary="Đà Nẵng & Hội An",
        notes="Book sleeper train",
        base_currency="VND",
        currency_registry_version="iso4217-subset/v1",
        expected_travelers=1,
        start_timezone="Asia/Ho_Chi_Minh",
        end_timezone="Asia/Ho_Chi_Minh",
        start_at_utc=now,
        end_at_utc=now + timedelta(days=5),
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    dto_a = trip.to_sync_dto()
    # Reverse key insertion order to prove RFC 8785 JCS canonicalization invariance.
    dto_b = dict(reversed(list(dto_a.items())))
    scopes = [{"scope_id": trip.scope_id, "scope_version": 1, "key_epoch": 1}]
    scopes_reordered = [{"key_epoch": 1, "scope_version": 1, "scope_id": trip.scope_id}]

    digest_a = compute_snapshot_checksum(
        snapshot_cursor="100:5",
        authorized_scopes=scopes,
        items=[dto_a],
        tombstones=[],
    )
    digest_b = compute_snapshot_checksum(
        snapshot_cursor="100:5",
        authorized_scopes=scopes_reordered,
        items=[dto_b],
        tombstones=[],
    )
    assert len(digest_a) == 64
    assert digest_a == digest_b

    digest_mutated = compute_snapshot_checksum(
        snapshot_cursor="100:6",
        authorized_scopes=scopes,
        items=[dto_a],
        tombstones=[],
    )
    assert digest_mutated != digest_a


async def test_r1_policy_authorizer_matrix_for_trips_and_sync_actions() -> None:
    authorizer = R1PolicyAuthorizer()
    acct_a = str(uuid4())
    acct_b = str(uuid4())

    full_user = Principal(
        issuer=ISSUER,
        subject="sub-full",
        token_role="authenticated",
        internal_account_id=acct_a,
    )
    trips_ro = Principal(
        issuer=ISSUER,
        subject="sub-ro",
        scopes=frozenset({"trips:read", "openid"}),
        token_role="authenticated",
        internal_account_id=acct_a,
    )
    acct_only = Principal(
        issuer=ISSUER,
        subject="sub-acct-only",
        scopes=frozenset({"account:read", "account:write"}),
        token_role="authenticated",
        internal_account_id=acct_a,
    )
    anon_user = Principal(
        issuer=ISSUER,
        subject="sub-anon",
        token_role="anon",
        internal_account_id=acct_a,
    )

    for action, resource_type in (
        ("trip.list", "trip"),
        ("trip.read", "trip"),
        ("sync.command.trip.create", "trip"),
        ("sync.command.trip.update", "trip"),
        ("sync.command.trip.delete", "trip"),
        ("sync.changes.read", "sync_feed"),
        ("sync.snapshot.read", "sync_feed"),
    ):
        assert (
            await authorizer.authorize(
                AuthorizationRequest(
                    principal=full_user,
                    action=action,
                    resource_type=resource_type,
                    owner_account_id=acct_a,
                )
            )
        ).allowed is True
        # Cross-account owner mismatch MUST always deny.
        assert (
            await authorizer.authorize(
                AuthorizationRequest(
                    principal=full_user,
                    action=action,
                    resource_type=resource_type,
                    owner_account_id=acct_b,
                )
            )
        ).allowed is False
        # Account-only and anon tokens MUST always deny.
        assert (
            await authorizer.authorize(
                AuthorizationRequest(
                    principal=acct_only,
                    action=action,
                    resource_type=resource_type,
                    owner_account_id=acct_a,
                )
            )
        ).allowed is False
        assert (
            await authorizer.authorize(
                AuthorizationRequest(
                    principal=anon_user,
                    action=action,
                    resource_type=resource_type,
                    owner_account_id=acct_a,
                )
            )
        ).allowed is False

    # Narrowed trips:read token: permitted on reads, strictly denied on all sync write commands.
    for read_action, res_type in (
        ("trip.list", "trip"),
        ("trip.read", "trip"),
        ("sync.changes.read", "sync_feed"),
        ("sync.snapshot.read", "sync_feed"),
    ):
        assert (
            await authorizer.authorize(
                AuthorizationRequest(
                    principal=trips_ro,
                    action=read_action,
                    resource_type=res_type,
                    owner_account_id=acct_a,
                )
            )
        ).allowed is True

    for write_action in (
        "sync.command.trip.create",
        "sync.command.trip.update",
        "sync.command.trip.delete",
    ):
        assert (
            await authorizer.authorize(
                AuthorizationRequest(
                    principal=trips_ro,
                    action=write_action,
                    resource_type="trip",
                    owner_account_id=acct_a,
                )
            )
        ).allowed is False


async def test_sync_v2_cursors_protocol_gating_checksum_and_r1_1_policies() -> None:
    # 1. Cursor protocol parsing & silent-skip guard for bare v1 cursors on v2.
    c1, bare_v1 = SyncCursor.parse_for_protocol("105:12", protocol_version=1)
    assert c1 == SyncCursor(105, 12)
    assert bare_v1 is False
    assert c1.format_for_protocol(1) == "105:12"
    assert c1.format_for_protocol(2) == "v2:105:12"

    c2_zero_bare, bare_zero = SyncCursor.parse_for_protocol("0:0", protocol_version=2)
    assert c2_zero_bare == ZERO_CURSOR
    assert bare_zero is False

    c2_zero_pref, bare_zero_pref = SyncCursor.parse_for_protocol("v2:0:0", protocol_version=2)
    assert c2_zero_pref == ZERO_CURSOR
    assert bare_zero_pref is False

    c2_pref, bare_pref = SyncCursor.parse_for_protocol("v2:500:7", protocol_version=2)
    assert c2_pref == SyncCursor(500, 7)
    assert bare_pref is False

    # Non-zero bare v1 cursor on v2 MUST flag is_bare_v1_on_v2=True so server forces 410 resync.
    c2_bare_nonzero, is_bare_v1_on_v2 = SyncCursor.parse_for_protocol("500:7", protocol_version=2)
    assert c2_bare_nonzero == SyncCursor(500, 7)
    assert is_bare_v1_on_v2 is True

    # v1 MUST reject v2-prefixed cursors cleanly with 422 VALIDATION_ERROR.
    with pytest.raises(AppError) as exc_v1_pref:
        SyncCursor.parse_for_protocol("v2:10:1", protocol_version=1)
    assert exc_v1_pref.value.code == ErrorCode.VALIDATION_ERROR

    # 2. Per-command protocol gating: v1 accepts trip.* only; R1.1 requires v2; B2 requires v3.
    for cmd in SyncCommandType:
        if cmd in V3_SYNC_COMMAND_TYPES:
            for rejected_ver in (1, 2):
                with pytest.raises(AppError) as exc_v3:
                    ensure_command_protocol_version(cmd, rejected_ver)
                assert exc_v3.value.code == ErrorCode.SYNC_PROTOCOL_UNSUPPORTED
                assert exc_v3.value.extensions == {"supported_versions": [3]}
            continue
        ensure_command_protocol_version(cmd, 2)
        if cmd in V1_SYNC_COMMAND_TYPES:
            ensure_command_protocol_version(cmd, 1)
        else:
            with pytest.raises(AppError) as exc_cmd:
                ensure_command_protocol_version(cmd, 1)
            assert exc_cmd.value.code == ErrorCode.SYNC_PROTOCOL_UNSUPPORTED
            assert exc_cmd.value.extensions == {"supported_versions": [2, 3]}

    # 3. v2 snapshot checksum JCS key-order invariance and entity sensitivity.
    scopes = [{"scope_id": "trip:1", "scope_version": 1, "key_epoch": 1}]
    route_a = {"id": "r1", "title": "North Loop", "version": 1}
    route_b = {"version": 1, "title": "North Loop", "id": "r1"}
    plan_a = {"id": "p1", "plan_revision": 1, "total_days": 5}
    budget_a = {"id": "b1", "baseline_status": "UNSET", "version": 1}

    digest_1 = compute_snapshot_checksum_v2(
        snapshot_cursor="v2:100:5",
        authorized_scopes=scopes,
        items=[],
        tombstones=[],
        candidate_routes=[route_a],
        candidate_route_tombstones=[],
        trip_plans=[plan_a],
        trip_budgets=[budget_a],
    )
    digest_2 = compute_snapshot_checksum_v2(
        snapshot_cursor="v2:100:5",
        authorized_scopes=scopes,
        items=[],
        tombstones=[],
        candidate_routes=[route_b],
        candidate_route_tombstones=[],
        trip_plans=[dict(reversed(list(plan_a.items())))],
        trip_budgets=[dict(reversed(list(budget_a.items())))],
    )
    digest_diff = compute_snapshot_checksum_v2(
        snapshot_cursor="v2:100:5",
        authorized_scopes=scopes,
        items=[],
        tombstones=[],
        candidate_routes=[route_a],
        candidate_route_tombstones=[],
        trip_plans=[plan_a],
        trip_budgets=[{**budget_a, "baseline_status": "SET"}],
    )
    assert len(digest_1) == 64
    assert digest_1 == digest_2
    assert digest_1 != digest_diff

    # 4. R1.1-B2 policy authorizer coverage (4 read actions + 14 write actions).
    authorizer = R1PolicyAuthorizer()
    acct_a = str(uuid4())
    acct_b = str(uuid4())
    full_user = Principal(
        issuer=ISSUER,
        subject="user-r1-1",
        token_role="authenticated",
        session_id="sess-r1-1",
        internal_account_id=acct_a,
    )
    read_only_user = Principal(
        issuer=ISSUER,
        subject="user-r1-1-ro",
        scopes=frozenset({"trips:read"}),
        token_role="authenticated",
        session_id="sess-r1-1-ro",
        internal_account_id=acct_a,
    )
    for read_action, res_type in (
        ("route.list", "trip"),
        ("route.compare", "trip"),
        ("plan.read", "trip"),
        ("budget.read", "trip"),
    ):
        assert (
            await authorizer.authorize(
                AuthorizationRequest(
                    principal=read_only_user,
                    action=read_action,
                    resource_type=res_type,
                    owner_account_id=acct_a,
                )
            )
        ).allowed is True
        assert (
            await authorizer.authorize(
                AuthorizationRequest(
                    principal=full_user,
                    action=read_action,
                    resource_type=res_type,
                    owner_account_id=acct_b,
                )
            )
        ).allowed is False

    for cmd in SyncCommandType:
        if cmd in V1_SYNC_COMMAND_TYPES:
            continue
        action = f"sync.command.{cmd.value}"
        assert (
            await authorizer.authorize(
                AuthorizationRequest(
                    principal=full_user,
                    action=action,
                    resource_type="trip",
                    owner_account_id=acct_a,
                )
            )
        ).allowed is True
        assert (
            await authorizer.authorize(
                AuthorizationRequest(
                    principal=read_only_user,
                    action=action,
                    resource_type="trip",
                    owner_account_id=acct_a,
                )
            )
        ).allowed is False
