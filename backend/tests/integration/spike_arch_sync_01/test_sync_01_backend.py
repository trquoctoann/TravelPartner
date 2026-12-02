from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from tests.integration.spike_arch_sync_01.prototype import (
    SpikeEntitlementEventModel,
    SpikeSyncAccountModel,
    SpikeSyncChangeModel,
    SpikeSyncMembershipModel,
    SpikeSyncTripModel,
    SpikeSyncWatermarkModel,
    SyncCommandAuthorizer,
    SyncCursor,
    compute_snapshot_checksum,
    create_spike_sync_router,
    serialize_trip_dto,
    trip_scope_id,
)
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AppSettings, Environment
from travel_partner.core.auth import Principal, derive_external_identity_hash
from travel_partner.core.clock import FixedClock
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.models import AuditEventModel, IdempotencyRecordModel
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration

SPIKE_DIR = Path(__file__).resolve().parent
BACKEND_ROOT = SPIKE_DIR.parents[2]
ALEMBIC_SPIKE_INI = SPIKE_DIR / "alembic_spike.ini"
SPIKE_ISSUER = "https://auth.sync-spike.travelpartner.test"
SPIKE_AUDIENCE = "travel-partner-api"
SPIKE_JWKS_URL = "https://auth.sync-spike.travelpartner.test/.well-known/jwks.json"


def _run_spike_alembic(migrator_db_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("TP_") and not k.upper().startswith("PG")
    }
    clean_env["TP_DB_MIGRATOR_URL"] = migrator_db_url
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_SPIKE_INI), *args],
        cwd=BACKEND_ROOT,
        env=clean_env,
        check=False,
        capture_output=True,
        text=True,
    )


def _drop_spike_version_table(migrator_db_url: str) -> None:
    sync_dsn = migrator_db_url.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(sync_dsn, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS public.alembic_version_spike_arch_sync_01")


@pytest.fixture(scope="module")
def spike_sync_schema(migrator_db_url: str) -> Iterator[None]:
    """Apply isolated SYNC-01 Alembic schema under tp_migrator and clean up afterward."""
    up = _run_spike_alembic(migrator_db_url, "upgrade", "head")
    assert up.returncode == 0, f"Spike sync Alembic upgrade failed:\n{up.stdout}\n{up.stderr}"
    try:
        yield
    finally:
        down = _run_spike_alembic(migrator_db_url, "downgrade", "base")
        _drop_spike_version_table(migrator_db_url)
        assert down.returncode == 0, (
            f"Spike sync Alembic downgrade failed:\n{down.stdout}\n{down.stderr}"
        )


@pytest.fixture
async def spike_sync_engines(
    spike_sync_schema: None,
    app_db_url: str,
    migrator_db_url: str,
) -> AsyncIterator[tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]]]:
    _ = spike_sync_schema
    migrator_engine = create_async_db_engine(
        migrator_db_url,
        pool_size=2,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    app_engine = create_async_db_engine(
        app_db_url,
        pool_size=4,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    session_factory = create_session_factory(app_engine)

    async def _reset_tables() -> None:
        async with migrator_engine.begin() as conn:
            await conn.execute(
                text(
                    "TRUNCATE TABLE "
                    "public.spike_entitlement_events, "
                    "public.spike_sync_changes, "
                    "public.spike_sync_trips, "
                    "public.spike_sync_memberships, "
                    "public.spike_sync_accounts "
                    "RESTART IDENTITY"
                )
            )
            await conn.execute(
                update(SpikeSyncWatermarkModel)
                .where(SpikeSyncWatermarkModel.id == 1)
                .values(min_retained_xid=0, min_retained_seq=0, updated_at=datetime.now(UTC))
            )
            await conn.execute(
                delete(IdempotencyRecordModel).where(
                    IdempotencyRecordModel.operation_id.like("spike-sync-%")
                )
            )
            await conn.execute(
                delete(AuditEventModel).where(AuditEventModel.action.like("spike.sync.%"))
            )

    try:
        await _reset_tables()
        yield app_engine, migrator_engine, session_factory
    finally:
        await _reset_tables()
        await app_engine.dispose()
        await migrator_engine.dispose()


def _make_rsa_keypair() -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict["kid"] = "sync-spike-rs256-1"
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "RS256"
    return private_key, jwk_dict


def _sign_token(
    private_key: rsa.RSAPrivateKey,
    *,
    subject: str,
    now: datetime,
    scopes: str = "trips:read trips:write",
) -> str:
    payload = {
        "iss": SPIKE_ISSUER,
        "sub": subject,
        "aud": SPIKE_AUDIENCE,
        "iat": int(now.timestamp()),
        "nbf": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
        "scope": scopes,
    }
    return str(
        jwt.encode(
            payload,
            private_key,
            algorithm="RS256",
            headers={"kid": "sync-spike-rs256-1"},
        )
    )


async def _seed_two_accounts(
    migrator_engine: AsyncEngine,
    *,
    now: datetime,
) -> tuple[UUID, UUID, str, str]:
    account_a_id = uuid4()
    account_b_id = uuid4()
    sub_a = f"sync-a-{account_a_id.hex[:8]}"
    sub_b = f"sync-b-{account_b_id.hex[:8]}"

    async with migrator_engine.begin() as conn:
        await conn.execute(
            insert(SpikeSyncAccountModel),
            [
                {
                    "id": account_a_id,
                    "issuer": SPIKE_ISSUER,
                    "external_subject": sub_a,
                    "external_identity_hash": derive_external_identity_hash(SPIKE_ISSUER, sub_a),
                    "display_label": "Sync User Alpha",
                    "created_at": now,
                },
                {
                    "id": account_b_id,
                    "issuer": SPIKE_ISSUER,
                    "external_subject": sub_b,
                    "external_identity_hash": derive_external_identity_hash(SPIKE_ISSUER, sub_b),
                    "display_label": "Sync User Beta",
                    "created_at": now,
                },
            ],
        )
    return account_a_id, account_b_id, sub_a, sub_b


def _build_spike_app(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    clock: FixedClock,
    jwk_dict: dict[str, Any],
    sync_clock: FixedClock | None = None,
) -> Any:
    settings = AppSettings(
        environment=Environment.LOCAL,
        auth_enabled=True,
        auth_issuer=SPIKE_ISSUER,
        auth_audience=SPIKE_AUDIENCE,
        auth_jwks_url=SPIKE_JWKS_URL,
        metrics_enabled=True,
    )

    def _jwks_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == SPIKE_JWKS_URL:
            return httpx.Response(200, json={"keys": [jwk_dict]})
        return httpx.Response(404)

    def _http_client_factory(_settings: AppSettings) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(_jwks_handler))

    app = create_app(
        settings=settings,
        clock=clock,
        authorizer=SyncCommandAuthorizer(),
        http_client_factory=_http_client_factory,
    )
    app.include_router(
        create_spike_sync_router(
            session_factory=session_factory,
            clock=sync_clock if sync_clock is not None else clock,
        )
    )
    return app


async def test_spike_sync_migration_offline_sql_autogenerate_and_rollback(
    spike_sync_schema: None,
    migrator_db_url: str,
) -> None:
    _ = spike_sync_schema

    offline_up = _run_spike_alembic(migrator_db_url, "upgrade", "head", "--sql")
    assert offline_up.returncode == 0, offline_up.stderr
    assert "CREATE TABLE spike_sync_trips" in offline_up.stdout
    assert "CREATE TABLE spike_sync_changes" in offline_up.stdout
    assert "CREATE TABLE spike_entitlement_events" in offline_up.stdout
    assert "ALTER TABLE public.spike_sync_trips ENABLE ROW LEVEL SECURITY" in offline_up.stdout
    assert (
        "ALTER TABLE public.spike_entitlement_events ENABLE ROW LEVEL SECURITY" in offline_up.stdout
    )

    offline_down = _run_spike_alembic(
        migrator_db_url, "downgrade", "20261202_spike02:base", "--sql"
    )
    assert offline_down.returncode == 0, offline_down.stderr
    assert "DROP TABLE spike_entitlement_events" in offline_down.stdout
    assert "DROP TABLE spike_sync_trips" in offline_down.stdout

    check = _run_spike_alembic(migrator_db_url, "check")
    assert check.returncode == 0, (
        f"Unexpected spike sync autogenerate diff:\n{check.stdout}\n{check.stderr}"
    )

    down = _run_spike_alembic(migrator_db_url, "downgrade", "base")
    assert down.returncode == 0, down.stderr
    up = _run_spike_alembic(migrator_db_url, "upgrade", "head")
    assert up.returncode == 0, up.stderr


async def test_spike_sync_rls_enabled_and_tp_app_least_privilege(
    spike_sync_engines: tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, migrator_engine, session_factory = spike_sync_engines
    async with migrator_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT relname, relrowsecurity "
                    "FROM pg_class "
                    "WHERE relnamespace = 'public'::regnamespace "
                    "AND relname IN ("
                    "'spike_sync_accounts', 'spike_sync_memberships', "
                    "'spike_sync_trips', 'spike_sync_changes', 'spike_entitlement_events'"
                    ")"
                )
            )
        ).all()
    assert len(rows) == 5
    assert all(bool(row.relrowsecurity) for row in rows)

    # tp_app must NOT have DELETE on spike_sync_trips or UPDATE on spike_sync_watermarks.
    async with SqlAlchemyUnitOfWork(session_factory) as uow:
        with pytest.raises(ProgrammingError):
            await uow.session.execute(text("DELETE FROM public.spike_sync_trips"))

    async with SqlAlchemyUnitOfWork(session_factory) as uow:
        with pytest.raises(ProgrammingError):
            await uow.session.execute(
                text("UPDATE public.spike_sync_watermarks SET min_retained_seq = 999")
            )


async def test_command_upload_idempotency_replay_mismatch_and_audit(
    spike_sync_engines: tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, migrator_engine, session_factory = spike_sync_engines
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    clock = FixedClock(now)
    account_a_id, _, sub_a, _ = await _seed_two_accounts(migrator_engine, now=now)
    private_key, jwk_dict = _make_rsa_keypair()
    token_a = _sign_token(private_key, subject=sub_a, now=now)
    app = _build_spike_app(
        session_factory=session_factory,
        clock=clock,
        jwk_dict=jwk_dict,
    )

    trip_id = uuid4()
    op_id = f"spike-sync-create-{uuid4().hex[:12]}"
    headers = {
        "Authorization": f"Bearer {token_a}",
        "X-Correlation-ID": "corr-sync-idem-01",
    }
    body = {
        "operation_id": op_id,
        "device_id": "android-primary-1",
        "sync_protocol_version": 1,
        "command_type": "trip.create",
        "entity_id": str(trip_id),
        "base_version": None,
        "client_created_at": (now - timedelta(minutes=5)).isoformat(),
        "payload": {
            "title": "Da Lat Coffee Loop",
            "destination": "Da Lat, Vietnam",
            "notes": "Offline first draft",
        },
    }

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        resp1 = await client.post("/_spike/sync/commands", json=body, headers=headers)
        assert resp1.status_code == 201, resp1.text
        data1 = resp1.json()
        assert data1["replayed"] is False
        assert data1["version"] == 1
        assert data1["entity_id"] == str(trip_id)
        assert data1["scope_id"] == trip_scope_id(trip_id)

        # Retry same operation_id from a second device -> exact idempotent replay.
        retry_body = {**body, "device_id": "ios-secondary-2"}
        resp2 = await client.post("/_spike/sync/commands", json=retry_body, headers=headers)
        assert resp2.status_code == 201, resp2.text
        data2 = resp2.json()
        assert data2["replayed"] is True
        assert data2["change_seq"] == data1["change_seq"]
        assert data2["version"] == 1

        # Same operation_id with mutated payload -> 409 IDEMPOTENCY_MISMATCH.
        mutated_body = {
            **body,
            "payload": {
                "title": "Mutated Title",
                "destination": "Da Lat, Vietnam",
                "notes": "Tampered",
            },
        }
        resp3 = await client.post("/_spike/sync/commands", json=mutated_body, headers=headers)
        assert resp3.status_code == 409
        assert resp3.json()["code"] == "IDEMPOTENCY_MISMATCH"

    # Verify exactly 1 trip row, 1 change row, and 1 audit record exist.
    async with migrator_engine.connect() as conn:
        trip_owners = (await conn.scalars(select(SpikeSyncTripModel.owner_account_id))).all()
        change_ops = (await conn.scalars(select(SpikeSyncChangeModel.origin_operation_id))).all()
        audit_corrs = (
            await conn.scalars(
                select(AuditEventModel.correlation_id).where(AuditEventModel.operation_id == op_id)
            )
        ).all()
    assert list(trip_owners) == [account_a_id]
    assert list(change_ops) == [op_id]
    assert list(audit_corrs) == ["corr-sync-idem-01"]


async def test_cross_account_rls_isolation_and_idor_non_enumeration(
    spike_sync_engines: tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, migrator_engine, session_factory = spike_sync_engines
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    clock = FixedClock(now)
    _, account_b_id, sub_a, sub_b = await _seed_two_accounts(migrator_engine, now=now)
    private_key, jwk_dict = _make_rsa_keypair()
    token_a = _sign_token(private_key, subject=sub_a, now=now)
    token_b = _sign_token(private_key, subject=sub_b, now=now)
    app = _build_spike_app(
        session_factory=session_factory,
        clock=clock,
        jwk_dict=jwk_dict,
    )
    trip_id = uuid4()

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        create_resp = await client.post(
            "/_spike/sync/commands",
            headers={"Authorization": f"Bearer {token_a}"},
            json={
                "operation_id": f"spike-sync-a-{uuid4().hex[:10]}",
                "device_id": "dev-a",
                "sync_protocol_version": 1,
                "command_type": "trip.create",
                "entity_id": str(trip_id),
                "base_version": None,
                "client_created_at": now.isoformat(),
                "payload": {
                    "title": "Alpha Secret Trip",
                    "destination": "Hoi An",
                    "notes": "Private passport reminder",
                },
            },
        )
        assert create_resp.status_code == 201

        # Account B sees 0 changes, 0 entitlement events, 0 snapshot items.
        b_changes = await client.get(
            "/_spike/sync/changes",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert b_changes.status_code == 200
        assert b_changes.json()["changes"] == []
        assert b_changes.json()["entitlement_events"] == []

        b_snap = await client.get(
            "/_spike/sync/snapshot",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert b_snap.status_code == 200
        assert b_snap.json()["items"] == []
        assert b_snap.json()["authorized_scopes"] == []

        # IDOR negative test: Account B attempts update & delete on Alpha's trip_id -> 404.
        for cmd_type in ("trip.update", "trip.delete"):
            idor_resp = await client.post(
                "/_spike/sync/commands",
                headers={"Authorization": f"Bearer {token_b}"},
                json={
                    "operation_id": f"spike-sync-idor-{uuid4().hex[:10]}",
                    "device_id": "dev-b",
                    "sync_protocol_version": 1,
                    "command_type": cmd_type,
                    "entity_id": str(trip_id),
                    "base_version": 1,
                    "client_created_at": now.isoformat(),
                    "payload": (
                        {"title": "Hijacked", "destination": "Nowhere", "notes": ""}
                        if cmd_type == "trip.update"
                        else {}
                    ),
                },
            )
            assert idor_resp.status_code == 404
            assert idor_resp.json()["code"] == "NOT_FOUND"

    # Direct tp_app RLS proof under Account B's transaction-local actor context.
    ctx_b = DbActorContext.from_principal(
        Principal(
            issuer=SPIKE_ISSUER,
            subject=sub_b,
            internal_account_id=str(account_b_id),
        )
    )
    async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_b) as uow:
        assert (await uow.session.scalars(select(SpikeSyncTripModel))).all() == []
        assert (await uow.session.scalars(select(SpikeSyncChangeModel))).all() == []
        assert (await uow.session.scalars(select(SpikeEntitlementEventModel))).all() == []


async def test_optimistic_concurrency_conflict_and_tombstone_lifecycle(
    spike_sync_engines: tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, migrator_engine, session_factory = spike_sync_engines
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    clock = FixedClock(now)
    _, _, sub_a, _ = await _seed_two_accounts(migrator_engine, now=now)
    private_key, jwk_dict = _make_rsa_keypair()
    token_a = _sign_token(private_key, subject=sub_a, now=now)
    app = _build_spike_app(
        session_factory=session_factory,
        clock=clock,
        jwk_dict=jwk_dict,
    )
    trip_id = uuid4()

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        h = {"Authorization": f"Bearer {token_a}"}
        r1 = await client.post(
            "/_spike/sync/commands",
            headers=h,
            json={
                "operation_id": f"spike-sync-v1-{uuid4().hex[:8]}",
                "device_id": "dev-1",
                "sync_protocol_version": 1,
                "command_type": "trip.create",
                "entity_id": str(trip_id),
                "base_version": None,
                "client_created_at": now.isoformat(),
                "payload": {"title": "Hue Heritage", "destination": "Hue", "notes": "v1"},
            },
        )
        assert r1.status_code == 201

        r2 = await client.post(
            "/_spike/sync/commands",
            headers=h,
            json={
                "operation_id": f"spike-sync-v2-{uuid4().hex[:8]}",
                "device_id": "dev-2",
                "sync_protocol_version": 1,
                "command_type": "trip.update",
                "entity_id": str(trip_id),
                "base_version": 1,
                "client_created_at": now.isoformat(),
                "payload": {
                    "title": "Hue Imperial Tour",
                    "destination": "Hue",
                    "notes": "server v2",
                },
            },
        )
        assert r2.status_code == 200
        assert r2.json()["version"] == 2

        # Stale update using base_version=1 -> 409 VERSION_CONFLICT with server snapshot.
        conflict_resp = await client.post(
            "/_spike/sync/commands",
            headers=h,
            json={
                "operation_id": f"spike-sync-stale-{uuid4().hex[:8]}",
                "device_id": "dev-1",
                "sync_protocol_version": 1,
                "command_type": "trip.update",
                "entity_id": str(trip_id),
                "base_version": 1,
                "client_created_at": now.isoformat(),
                "payload": {
                    "title": "Offline Conflicting Draft",
                    "destination": "Hue",
                    "notes": "local draft",
                },
            },
        )
        assert conflict_resp.status_code == 409
        conflict_body = conflict_resp.json()
        assert conflict_body["code"] == "VERSION_CONFLICT"
        assert conflict_body["server_version"] == 2
        assert conflict_body["server_snapshot"]["title"] == "Hue Imperial Tour"

        # Explicit tombstone delete at base_version=2.
        del_op = f"spike-sync-del-{uuid4().hex[:8]}"
        del_resp = await client.post(
            "/_spike/sync/commands",
            headers=h,
            json={
                "operation_id": del_op,
                "device_id": "dev-2",
                "sync_protocol_version": 1,
                "command_type": "trip.delete",
                "entity_id": str(trip_id),
                "base_version": 2,
                "client_created_at": now.isoformat(),
                "payload": {},
            },
        )
        assert del_resp.status_code == 200
        assert del_resp.json()["version"] == 3
        assert del_resp.json()["deleted_at"] is not None

        # Update after tombstone -> 409 VERSION_CONFLICT carrying tombstone snapshot.
        post_del = await client.post(
            "/_spike/sync/commands",
            headers=h,
            json={
                "operation_id": f"spike-sync-postdel-{uuid4().hex[:8]}",
                "device_id": "dev-1",
                "sync_protocol_version": 1,
                "command_type": "trip.update",
                "entity_id": str(trip_id),
                "base_version": 3,
                "client_created_at": now.isoformat(),
                "payload": {"title": "Zombie Edit", "destination": "Hue", "notes": ""},
            },
        )
        assert post_del.status_code == 409
        assert post_del.json()["server_snapshot"]["deleted_at"] is not None

        # Change feed includes explicit TOMBSTONE; snapshot omits active item but preserves
        # non-sensitive deletion version in tombstones to prevent resurrection on stale replay.
        feed = (await client.get("/_spike/sync/changes", headers=h)).json()
        assert feed["changes"][-1]["change_type"] == "TOMBSTONE"
        assert feed["changes"][-1]["origin_operation_id"] == del_op

        snap = (await client.get("/_spike/sync/snapshot", headers=h)).json()
        assert snap["items"] == []
        assert len(snap["tombstones"]) == 1
        tombstone = snap["tombstones"][0]
        assert tombstone["id"] == str(trip_id)
        assert tombstone["version"] == 3
        assert tombstone["deleted_at"] is not None
        assert set(tombstone.keys()) == {"id", "scope_id", "version", "deleted_at", "updated_at"}


async def test_120_day_offline_cutoff_protocol_version_and_180_day_replay(
    spike_sync_engines: tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, migrator_engine, session_factory = spike_sync_engines
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    auth_clock = FixedClock(now)
    sync_clock = FixedClock(now)
    _, _, sub_a, _ = await _seed_two_accounts(migrator_engine, now=now)
    private_key, jwk_dict = _make_rsa_keypair()
    token_a = _sign_token(private_key, subject=sub_a, now=now)
    app = _build_spike_app(
        session_factory=session_factory,
        clock=auth_clock,
        sync_clock=sync_clock,
        jwk_dict=jwk_dict,
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        h = {"Authorization": f"Bearer {token_a}"}

        # Unsupported protocol version -> 426 SYNC_PROTOCOL_UNSUPPORTED on all 3 endpoints.
        bad_cmd = await client.post(
            "/_spike/sync/commands",
            headers=h,
            json={
                "operation_id": f"spike-sync-proto-{uuid4().hex[:8]}",
                "device_id": "dev-1",
                "sync_protocol_version": 99,
                "command_type": "trip.create",
                "entity_id": str(uuid4()),
                "base_version": None,
                "client_created_at": now.isoformat(),
                "payload": {"title": "Test", "destination": "Hanoi", "notes": ""},
            },
        )
        assert bad_cmd.status_code == 426
        assert bad_cmd.json()["code"] == "SYNC_PROTOCOL_UNSUPPORTED"
        assert (
            await client.get("/_spike/sync/changes?protocol_version=99", headers=h)
        ).status_code == 426
        assert (
            await client.get("/_spike/sync/snapshot?protocol_version=0", headers=h)
        ).status_code == 426

        # New command older than 120 days -> 409 SYNC_OPERATION_EXPIRED.
        expired_resp = await client.post(
            "/_spike/sync/commands",
            headers=h,
            json={
                "operation_id": f"spike-sync-old-{uuid4().hex[:8]}",
                "device_id": "dev-1",
                "sync_protocol_version": 1,
                "command_type": "trip.create",
                "entity_id": str(uuid4()),
                "base_version": None,
                "client_created_at": (now - timedelta(days=121)).isoformat(),
                "payload": {"title": "Ancient Draft", "destination": "Sapa", "notes": ""},
            },
        )
        assert expired_resp.status_code == 409
        assert expired_resp.json()["code"] == "SYNC_OPERATION_EXPIRED"

        # Valid command committed now, then replayed 130 days later (within 180-day ledger).
        op_id = f"spike-sync-130d-{uuid4().hex[:8]}"
        valid_body = {
            "operation_id": op_id,
            "device_id": "dev-1",
            "sync_protocol_version": 1,
            "command_type": "trip.create",
            "entity_id": str(uuid4()),
            "base_version": None,
            "client_created_at": now.isoformat(),
            "payload": {"title": "Phu Quoc Escape", "destination": "Phu Quoc", "notes": ""},
        }
        created = await client.post("/_spike/sync/commands", headers=h, json=valid_body)
        assert created.status_code == 201

        sync_clock.advance(timedelta(days=130))
        replayed = await client.post("/_spike/sync/commands", headers=h, json=valid_body)
        assert replayed.status_code == 201
        assert replayed.json()["replayed"] is True


async def test_cursor_pagination_compaction_410_and_snapshot_checksum(
    spike_sync_engines: tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, migrator_engine, session_factory = spike_sync_engines
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    clock = FixedClock(now)
    _, _, sub_a, _ = await _seed_two_accounts(migrator_engine, now=now)
    private_key, jwk_dict = _make_rsa_keypair()
    token_a = _sign_token(private_key, subject=sub_a, now=now)
    app = _build_spike_app(
        session_factory=session_factory,
        clock=clock,
        jwk_dict=jwk_dict,
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        h = {"Authorization": f"Bearer {token_a}"}
        for idx in range(3):
            resp = await client.post(
                "/_spike/sync/commands",
                headers=h,
                json={
                    "operation_id": f"spike-sync-page-{idx}-{uuid4().hex[:8]}",
                    "device_id": "dev-1",
                    "sync_protocol_version": 1,
                    "command_type": "trip.create",
                    "entity_id": str(uuid4()),
                    "base_version": None,
                    "client_created_at": now.isoformat(),
                    "payload": {
                        "title": f"Trip {idx + 1}",
                        "destination": f"City {idx + 1}",
                        "notes": "",
                    },
                },
            )
            assert resp.status_code == 201

        # Paginate 2 at a time.
        page1 = (await client.get("/_spike/sync/changes?cursor=0:0&limit=2", headers=h)).json()
        assert len(page1["changes"]) == 2
        assert page1["has_more"] is True
        page2 = (
            await client.get(
                f"/_spike/sync/changes?cursor={page1['next_cursor']}&limit=2",
                headers=h,
            )
        ).json()
        assert len(page2["changes"]) == 1
        assert page2["has_more"] is False

        # Simulate retention compaction advancing min_retained_cursor past client cursor 0:0.
        compacted_cursor = SyncCursor.parse(page2["next_cursor"])
        async with migrator_engine.begin() as conn:
            await conn.execute(
                update(SpikeSyncWatermarkModel)
                .where(SpikeSyncWatermarkModel.id == 1)
                .values(
                    min_retained_xid=compacted_cursor.xid,
                    min_retained_seq=compacted_cursor.seq,
                    updated_at=now,
                )
            )

        expired = await client.get("/_spike/sync/changes?cursor=0:0", headers=h)
        assert expired.status_code == 410
        expired_body = expired.json()
        assert expired_body["code"] == "SYNC_CURSOR_EXPIRED"
        assert expired_body["resync_required"] is True
        assert expired_body["min_retained_cursor"] == page2["next_cursor"]

        # Fetch REPEATABLE READ snapshot and verify SHA-256 checksum & incremental catch-up.
        snap_resp = await client.get("/_spike/sync/snapshot", headers=h)
        assert snap_resp.status_code == 200
        snap = snap_resp.json()
        assert len(snap["items"]) == 3
        assert SyncCursor.parse(snap["snapshot_cursor"]) >= compacted_cursor
        assert snap["checksum_sha256"] == compute_snapshot_checksum(
            snapshot_cursor=snap["snapshot_cursor"],
            authorized_scopes=snap["authorized_scopes"],
            items=snap["items"],
            tombstones=snap["tombstones"],
        )

        catchup = await client.get(
            f"/_spike/sync/changes?cursor={snap['snapshot_cursor']}",
            headers=h,
        )
        assert catchup.status_code == 200
        assert catchup.json()["changes"] == []


async def test_revoke_while_offline_delivers_control_stream_and_hides_domain_data(
    spike_sync_engines: tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, migrator_engine, session_factory = spike_sync_engines
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    clock = FixedClock(now)
    _, account_b_id, sub_a, sub_b = await _seed_two_accounts(migrator_engine, now=now)
    private_key, jwk_dict = _make_rsa_keypair()
    token_a = _sign_token(private_key, subject=sub_a, now=now)
    token_b = _sign_token(private_key, subject=sub_b, now=now)
    app = _build_spike_app(
        session_factory=session_factory,
        clock=clock,
        jwk_dict=jwk_dict,
    )
    trip_id = uuid4()
    scope_id = trip_scope_id(trip_id)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        h_a = {"Authorization": f"Bearer {token_a}"}
        h_b = {"Authorization": f"Bearer {token_b}"}

        # Account A creates trip; grant Account B active EDITOR membership.
        assert (
            await client.post(
                "/_spike/sync/commands",
                headers=h_a,
                json={
                    "operation_id": f"spike-sync-shared-{uuid4().hex[:8]}",
                    "device_id": "dev-a",
                    "sync_protocol_version": 1,
                    "command_type": "trip.create",
                    "entity_id": str(trip_id),
                    "base_version": None,
                    "client_created_at": now.isoformat(),
                    "payload": {
                        "title": "Shared Coastal Roadtrip",
                        "destination": "Nha Trang",
                        "notes": "Initial shared plan",
                    },
                },
            )
        ).status_code == 201

        async with migrator_engine.begin() as conn:
            await conn.execute(
                insert(SpikeSyncMembershipModel).values(
                    scope_id=scope_id,
                    account_id=account_b_id,
                    role="EDITOR",
                    status="ACTIVE",
                    scope_version=1,
                    key_epoch=1,
                    updated_at=now,
                )
            )
            await conn.execute(
                insert(SpikeEntitlementEventModel).values(
                    target_account_id=account_b_id,
                    scope_id=scope_id,
                    scope_version=1,
                    key_epoch=1,
                    status="ACTIVE",
                    occurred_at=now,
                )
            )

        # Account B syncs while authorized.
        b_initial = (await client.get("/_spike/sync/changes", headers=h_b)).json()
        assert len(b_initial["entitlement_events"]) == 1
        assert b_initial["entitlement_events"][0]["status"] == "ACTIVE"
        assert len(b_initial["changes"]) == 1
        b_cursor = b_initial["next_cursor"]
        b_ctrl_cursor = b_initial["next_control_cursor"]

        # While Account B is offline: revoke B's membership and append REVOKED control event,
        # then Account A writes sensitive data to the trip.
        async with migrator_engine.begin() as conn:
            await conn.execute(
                update(SpikeSyncMembershipModel)
                .where(
                    SpikeSyncMembershipModel.scope_id == scope_id,
                    SpikeSyncMembershipModel.account_id == account_b_id,
                )
                .values(status="REVOKED", scope_version=2, key_epoch=2, updated_at=now)
            )
            await conn.execute(
                insert(SpikeEntitlementEventModel).values(
                    target_account_id=account_b_id,
                    scope_id=scope_id,
                    scope_version=2,
                    key_epoch=2,
                    status="REVOKED",
                    occurred_at=now,
                )
            )

        assert (
            await client.post(
                "/_spike/sync/commands",
                headers=h_a,
                json={
                    "operation_id": f"spike-sync-postrev-{uuid4().hex[:8]}",
                    "device_id": "dev-a",
                    "sync_protocol_version": 1,
                    "command_type": "trip.update",
                    "entity_id": str(trip_id),
                    "base_version": 1,
                    "client_created_at": now.isoformat(),
                    "payload": {
                        "title": "Private After Revoke",
                        "destination": "Nha Trang",
                        "notes": "SECRET_POST_REVOKE_NOTE",
                    },
                },
            )
        ).status_code == 200

        # Account B's mutation attempt fails closed with 403 FORBIDDEN.
        b_write = await client.post(
            "/_spike/sync/commands",
            headers=h_b,
            json={
                "operation_id": f"spike-sync-bwrite-{uuid4().hex[:8]}",
                "device_id": "dev-b",
                "sync_protocol_version": 1,
                "command_type": "trip.update",
                "entity_id": str(trip_id),
                "base_version": 1,
                "client_created_at": now.isoformat(),
                "payload": {"title": "Stale B Edit", "destination": "Nha Trang", "notes": ""},
            },
        )
        assert b_write.status_code == 403
        assert b_write.json()["code"] == "FORBIDDEN"

        # Account B pulls changes: receives REVOKED control event with zero domain leakage.
        b_after_resp = await client.get(
            f"/_spike/sync/changes?cursor={b_cursor}&control_cursor={b_ctrl_cursor}",
            headers=h_b,
        )
        assert b_after_resp.status_code == 200
        assert "SECRET_POST_REVOKE_NOTE" not in b_after_resp.text
        b_after = b_after_resp.json()
        assert b_after["changes"] == []
        assert len(b_after["entitlement_events"]) == 1
        rev_ev = b_after["entitlement_events"][0]
        assert rev_ev["scope_id"] == scope_id
        assert rev_ev["status"] == "REVOKED"
        assert rev_ev["scope_version"] == 2
        assert rev_ev["key_epoch"] == 2
        assert set(rev_ev.keys()) == {
            "control_seq",
            "control_cursor",
            "scope_id",
            "scope_version",
            "key_epoch",
            "status",
            "occurred_at",
        }

        # Even if cursor is ALSO expired (410), REVOKED control event is still delivered.
        parsed_b_cursor = SyncCursor.parse(b_cursor)
        async with migrator_engine.begin() as conn:
            await conn.execute(
                update(SpikeSyncWatermarkModel)
                .where(SpikeSyncWatermarkModel.id == 1)
                .values(
                    min_retained_xid=parsed_b_cursor.xid,
                    min_retained_seq=parsed_b_cursor.seq + 100,
                    updated_at=now,
                )
            )
        b_410 = await client.get(
            f"/_spike/sync/changes?cursor={b_cursor}&control_cursor={b_ctrl_cursor}",
            headers=h_b,
        )
        assert b_410.status_code == 410
        assert b_410.json()["entitlement_events"][0]["status"] == "REVOKED"
        assert "SECRET_POST_REVOKE_NOTE" not in b_410.text

        # Snapshot returns zero authorized scopes and zero items for revoked Account B.
        b_snap = (await client.get("/_spike/sync/snapshot", headers=h_b)).json()
        assert b_snap["authorized_scopes"] == []
        assert b_snap["items"] == []


async def test_reversed_concurrent_commits_never_skip_domain_changes(
    spike_sync_engines: tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    """Tx A allocates earlier xid/seq and commits after Tx B; pull must not skip Tx A."""
    _, migrator_engine, session_factory = spike_sync_engines
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    clock = FixedClock(now)
    account_a_id, _, sub_a, _ = await _seed_two_accounts(migrator_engine, now=now)
    private_key, jwk_dict = _make_rsa_keypair()
    token_a = _sign_token(private_key, subject=sub_a, now=now)
    app = _build_spike_app(
        session_factory=session_factory,
        clock=clock,
        jwk_dict=jwk_dict,
    )

    principal_a = Principal(
        issuer=SPIKE_ISSUER,
        subject=sub_a,
        scopes=frozenset({"trips:read", "trips:write"}),
        internal_account_id=str(account_a_id),
    )
    ctx_a = DbActorContext.from_principal(principal_a)
    trip_1_id = uuid4()
    trip_2_id = uuid4()
    scope_1 = trip_scope_id(trip_1_id)
    scope_2 = trip_scope_id(trip_2_id)

    async def _stage_trip_in_uow(
        uow: SqlAlchemyUnitOfWork,
        *,
        trip_id: UUID,
        scope_id: str,
        title: str,
        op_id: str,
    ) -> tuple[int, int]:
        uow.session.add(
            SpikeSyncMembershipModel(
                scope_id=scope_id,
                account_id=account_a_id,
                role="OWNER",
                status="ACTIVE",
                scope_version=1,
                key_epoch=1,
                updated_at=now,
            )
        )
        uow.session.add(
            SpikeEntitlementEventModel(
                target_account_id=account_a_id,
                scope_id=scope_id,
                scope_version=1,
                key_epoch=1,
                status="ACTIVE",
                occurred_at=now,
            )
        )
        await uow.session.flush()
        trip = SpikeSyncTripModel(
            id=trip_id,
            owner_account_id=account_a_id,
            scope_id=scope_id,
            title=title,
            destination="Da Lat",
            notes="",
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )
        uow.session.add(trip)
        await uow.session.flush()
        change = SpikeSyncChangeModel(
            scope_id=scope_id,
            entity_type="trip",
            entity_id=trip_id,
            change_type="UPSERT",
            entity_version=1,
            origin_operation_id=op_id,
            payload_json=serialize_trip_dto(trip),
            occurred_at=now,
        )
        uow.session.add(change)
        await uow.session.flush()
        return int(change.commit_xid), int(change.change_seq)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        h_a = {"Authorization": f"Bearer {token_a}"}

        # Tx A allocates earlier xid/seq under tp_app RLS and stays UNCOMMITTED.
        async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_a) as uow_a:
            xid_a, seq_a = await _stage_trip_in_uow(
                uow_a,
                trip_id=trip_1_id,
                scope_id=scope_1,
                title="Tx A Earlier Allocated Trip",
                op_id="spike-sync-rev-dom-a",
            )

            # Tx B allocates later xid/seq under tp_app RLS and COMMITS FIRST.
            async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_a) as uow_b:
                xid_b, seq_b = await _stage_trip_in_uow(
                    uow_b,
                    trip_id=trip_2_id,
                    scope_id=scope_2,
                    title="Tx B Faster Committed Trip",
                    op_id="spike-sync-rev-dom-b",
                )
                await uow_b.commit()

            assert xid_a < xid_b
            assert seq_a < seq_b

            # Pull while Tx A is still open: must hold back Tx B so cursor never skips Tx A.
            mid_pull = (await client.get("/_spike/sync/changes?cursor=0:0", headers=h_a)).json()
            assert mid_pull["changes"] == []
            assert mid_pull["next_cursor"] == "0:0"

            # Now commit Tx A (reversed commit order: B committed before A).
            await uow_a.commit()

        # Follow-up pull from saved cursor "0:0" must receive BOTH Tx A and Tx B in order.
        after_pull = (await client.get("/_spike/sync/changes?cursor=0:0", headers=h_a)).json()
        entity_ids = [item["entity_id"] for item in after_pull["changes"]]
        assert entity_ids == [str(trip_1_id), str(trip_2_id)]

        # Next pull from advanced cursor has converged cleanly.
        final_pull = (
            await client.get(
                f"/_spike/sync/changes?cursor={after_pull['next_cursor']}",
                headers=h_a,
            )
        ).json()
        assert final_pull["changes"] == []


async def test_reversed_concurrent_commits_never_skip_revocation_control_events(
    spike_sync_engines: tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    """Uncommitted REVOKED event A must never be skipped when later event B commits first."""
    _, migrator_engine, session_factory = spike_sync_engines
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    clock = FixedClock(now)
    account_a_id, account_b_id, _, sub_b = await _seed_two_accounts(migrator_engine, now=now)
    private_key, jwk_dict = _make_rsa_keypair()
    token_b = _sign_token(private_key, subject=sub_b, now=now)
    app = _build_spike_app(
        session_factory=session_factory,
        clock=clock,
        jwk_dict=jwk_dict,
    )

    trip_1_id = uuid4()
    trip_2_id = uuid4()
    scope_1 = trip_scope_id(trip_1_id)
    scope_2 = trip_scope_id(trip_2_id)

    async with migrator_engine.begin() as conn:
        for tid, sid, title in (
            (trip_1_id, scope_1, "Shared Trip 1"),
            (trip_2_id, scope_2, "Shared Trip 2"),
        ):
            await conn.execute(
                insert(SpikeSyncMembershipModel),
                [
                    {
                        "scope_id": sid,
                        "account_id": account_a_id,
                        "role": "OWNER",
                        "status": "ACTIVE",
                        "scope_version": 1,
                        "key_epoch": 1,
                        "updated_at": now,
                    },
                    {
                        "scope_id": sid,
                        "account_id": account_b_id,
                        "role": "EDITOR",
                        "status": "ACTIVE",
                        "scope_version": 1,
                        "key_epoch": 1,
                        "updated_at": now,
                    },
                ],
            )
            await conn.execute(
                insert(SpikeEntitlementEventModel).values(
                    target_account_id=account_b_id,
                    scope_id=sid,
                    scope_version=1,
                    key_epoch=1,
                    status="ACTIVE",
                    occurred_at=now,
                )
            )
            trip = SpikeSyncTripModel(
                id=tid,
                owner_account_id=account_a_id,
                scope_id=sid,
                title=title,
                destination="Hoi An",
                notes="",
                version=1,
                deleted_at=None,
                created_at=now,
                updated_at=now,
            )
            await conn.execute(
                insert(SpikeSyncTripModel).values(
                    id=tid,
                    owner_account_id=account_a_id,
                    scope_id=sid,
                    title=title,
                    destination="Hoi An",
                    notes="",
                    version=1,
                    deleted_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            await conn.execute(
                insert(SpikeSyncChangeModel).values(
                    scope_id=sid,
                    entity_type="trip",
                    entity_id=tid,
                    change_type="UPSERT",
                    entity_version=1,
                    origin_operation_id=f"spike-sync-seed-{tid.hex[:8]}",
                    payload_json=serialize_trip_dto(trip),
                    occurred_at=now,
                )
            )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        h_b = {"Authorization": f"Bearer {token_b}"}
        initial = (await client.get("/_spike/sync/changes", headers=h_b)).json()
        assert len(initial["entitlement_events"]) == 2
        b_cursor = initial["next_cursor"]
        b_ctrl_cursor = initial["next_control_cursor"]

        # Tx A revokes Account B on Trip 1 (allocates earlier control xid/seq) and stays OPEN.
        async with migrator_engine.connect() as conn_a:
            tx_a = await conn_a.begin()
            await conn_a.execute(
                update(SpikeSyncMembershipModel)
                .where(
                    SpikeSyncMembershipModel.scope_id == scope_1,
                    SpikeSyncMembershipModel.account_id == account_b_id,
                )
                .values(status="REVOKED", scope_version=2, key_epoch=2, updated_at=now)
            )
            await conn_a.execute(
                insert(SpikeEntitlementEventModel).values(
                    target_account_id=account_b_id,
                    scope_id=scope_1,
                    scope_version=2,
                    key_epoch=2,
                    status="REVOKED",
                    occurred_at=now,
                )
            )

            # Tx B emits a later entitlement event on Trip 2 and COMMITS FIRST.
            async with migrator_engine.begin() as conn_b:
                await conn_b.execute(
                    insert(SpikeEntitlementEventModel).values(
                        target_account_id=account_b_id,
                        scope_id=scope_2,
                        scope_version=2,
                        key_epoch=2,
                        status="ACTIVE",
                        occurred_at=now,
                    )
                )

            # Account B pulls while Tx A is still uncommitted: control cursor must NOT skip Tx A.
            mid = (
                await client.get(
                    f"/_spike/sync/changes?cursor={b_cursor}&control_cursor={b_ctrl_cursor}",
                    headers=h_b,
                )
            ).json()
            assert mid["entitlement_events"] == []
            assert mid["next_control_cursor"] == b_ctrl_cursor

            await tx_a.commit()

        # After Tx A commits, Account B MUST receive REVOKED (Trip 1) followed by ACTIVE (Trip 2).
        after = (
            await client.get(
                f"/_spike/sync/changes?cursor={b_cursor}&control_cursor={b_ctrl_cursor}",
                headers=h_b,
            )
        ).json()
        assert [(ev["scope_id"], ev["status"]) for ev in after["entitlement_events"]] == [
            (scope_1, "REVOKED"),
            (scope_2, "ACTIVE"),
        ]


async def test_reversed_concurrent_commits_never_skip_after_snapshot_catchup(
    spike_sync_engines: tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    """Snapshot taken while earlier Tx A is open anchors below xmin so catch-up never skips A."""
    _, migrator_engine, session_factory = spike_sync_engines
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    clock = FixedClock(now)
    account_a_id, account_b_id, _, sub_b = await _seed_two_accounts(migrator_engine, now=now)
    private_key, jwk_dict = _make_rsa_keypair()
    token_b = _sign_token(private_key, subject=sub_b, now=now)
    app = _build_spike_app(
        session_factory=session_factory,
        clock=clock,
        jwk_dict=jwk_dict,
    )

    trip_0_id = uuid4()
    trip_1_id = uuid4()
    trip_2_id = uuid4()
    scope_0 = trip_scope_id(trip_0_id)
    scope_1 = trip_scope_id(trip_1_id)
    scope_2 = trip_scope_id(trip_2_id)

    async def _insert_shared_trip(
        conn: Any,
        *,
        trip_id: UUID,
        scope_id: str,
        title: str,
        op_id: str,
    ) -> None:
        await conn.execute(
            insert(SpikeSyncMembershipModel),
            [
                {
                    "scope_id": scope_id,
                    "account_id": account_a_id,
                    "role": "OWNER",
                    "status": "ACTIVE",
                    "scope_version": 1,
                    "key_epoch": 1,
                    "updated_at": now,
                },
                {
                    "scope_id": scope_id,
                    "account_id": account_b_id,
                    "role": "EDITOR",
                    "status": "ACTIVE",
                    "scope_version": 1,
                    "key_epoch": 1,
                    "updated_at": now,
                },
            ],
        )
        await conn.execute(
            insert(SpikeEntitlementEventModel).values(
                target_account_id=account_b_id,
                scope_id=scope_id,
                scope_version=1,
                key_epoch=1,
                status="ACTIVE",
                occurred_at=now,
            )
        )
        trip = SpikeSyncTripModel(
            id=trip_id,
            owner_account_id=account_a_id,
            scope_id=scope_id,
            title=title,
            destination="Hue",
            notes="",
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )
        await conn.execute(
            insert(SpikeSyncTripModel).values(
                id=trip_id,
                owner_account_id=account_a_id,
                scope_id=scope_id,
                title=title,
                destination="Hue",
                notes="",
                version=1,
                deleted_at=None,
                created_at=now,
                updated_at=now,
            )
        )
        await conn.execute(
            insert(SpikeSyncChangeModel).values(
                scope_id=scope_id,
                entity_type="trip",
                entity_id=trip_id,
                change_type="UPSERT",
                entity_version=1,
                origin_operation_id=op_id,
                payload_json=serialize_trip_dto(trip),
                occurred_at=now,
            )
        )

    # Seed baseline Trip 0 committed before the concurrent race.
    async with migrator_engine.begin() as conn:
        await _insert_shared_trip(
            conn,
            trip_id=trip_0_id,
            scope_id=scope_0,
            title="Baseline Trip 0",
            op_id="spike-sync-snap-seed-0",
        )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        h_b = {"Authorization": f"Bearer {token_b}"}

        # Tx A starts, inserts Trip 1 AND revokes Trip 0 for Account B, and stays UNCOMMITTED.
        async with migrator_engine.connect() as conn_a:
            tx_a = await conn_a.begin()
            await _insert_shared_trip(
                conn_a,
                trip_id=trip_1_id,
                scope_id=scope_1,
                title="Tx A Concurrent Trip 1",
                op_id="spike-sync-snap-tx-a",
            )
            await conn_a.execute(
                update(SpikeSyncMembershipModel)
                .where(
                    SpikeSyncMembershipModel.scope_id == scope_0,
                    SpikeSyncMembershipModel.account_id == account_b_id,
                )
                .values(status="REVOKED", scope_version=2, key_epoch=2, updated_at=now)
            )
            await conn_a.execute(
                insert(SpikeEntitlementEventModel).values(
                    target_account_id=account_b_id,
                    scope_id=scope_0,
                    scope_version=2,
                    key_epoch=2,
                    status="REVOKED",
                    occurred_at=now,
                )
            )

            # Tx B starts later, inserts Trip 2, and COMMITS FIRST.
            async with migrator_engine.begin() as conn_b:
                await _insert_shared_trip(
                    conn_b,
                    trip_id=trip_2_id,
                    scope_id=scope_2,
                    title="Tx B Committed Trip 2",
                    op_id="spike-sync-snap-tx-b",
                )

            # Account B fetches /snapshot while Tx A is STILL uncommitted.
            snap_resp = await client.get("/_spike/sync/snapshot", headers=h_b)
            assert snap_resp.status_code == 200
            snap = snap_resp.json()
            snap_item_ids = {item["id"] for item in snap["items"]}
            # Snapshot sees committed Trip 0 and Trip 2, not yet uncommitted Trip 1.
            assert snap_item_ids == {str(trip_0_id), str(trip_2_id)}

            # Now Tx A commits AFTER the snapshot completed.
            await tx_a.commit()

        # Incremental catch-up from snapshot's safe cursors MUST deliver Tx A's Trip 1 AND Trip 0
        # REVOKED control event without skipping either stream!
        catchup_resp = await client.get(
            f"/_spike/sync/changes?cursor={snap['snapshot_cursor']}"
            f"&control_cursor={snap['latest_control_cursor']}",
            headers=h_b,
        )
        assert catchup_resp.status_code == 200
        catchup = catchup_resp.json()
        caught_up_entity_ids = {ch["entity_id"] for ch in catchup["changes"]}
        assert str(trip_1_id) in caught_up_entity_ids
        revoked_scopes = [
            ev["scope_id"] for ev in catchup["entitlement_events"] if ev["status"] == "REVOKED"
        ]
        assert scope_0 in revoked_scopes


async def test_snapshot_preserves_tombstone_version_across_paginated_catchup(
    spike_sync_engines: tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    """Snapshot taken behind committed history preserves deletion version against older UPSERTs."""
    _, migrator_engine, session_factory = spike_sync_engines
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    clock = FixedClock(now)
    account_a_id, _, sub_a, _ = await _seed_two_accounts(migrator_engine, now=now)
    private_key, jwk_dict = _make_rsa_keypair()
    token_a = _sign_token(private_key, subject=sub_a, now=now)
    app = _build_spike_app(
        session_factory=session_factory,
        clock=clock,
        jwk_dict=jwk_dict,
    )

    principal_a = Principal(
        issuer=SPIKE_ISSUER,
        subject=sub_a,
        scopes=frozenset({"trips:read", "trips:write"}),
        internal_account_id=str(account_a_id),
    )
    ctx_a = DbActorContext.from_principal(principal_a)
    hold_trip_id = uuid4()
    deleted_trip_id = uuid4()
    active_trip_id = uuid4()

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        h_a = {"Authorization": f"Bearer {token_a}"}

        # Hold open an earlier uncommitted Tx A so /snapshot anchors snapshot_cursor BEFORE Tx B/C.
        async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_a) as uow_hold:
            hold_scope = trip_scope_id(hold_trip_id)
            uow_hold.session.add(
                SpikeSyncMembershipModel(
                    scope_id=hold_scope,
                    account_id=account_a_id,
                    role="OWNER",
                    status="ACTIVE",
                    scope_version=1,
                    key_epoch=1,
                    updated_at=now,
                )
            )
            await uow_hold.session.flush()
            uow_hold.session.add(
                SpikeSyncTripModel(
                    id=hold_trip_id,
                    owner_account_id=account_a_id,
                    scope_id=hold_scope,
                    title="Earlier Uncommitted Trip",
                    destination="Dalat",
                    notes="",
                    version=1,
                    deleted_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            await uow_hold.session.flush()

            # Create deleted_trip (v1), active_trip (v1), then delete deleted_trip (v2).
            assert (
                await client.post(
                    "/_spike/sync/commands",
                    headers=h_a,
                    json={
                        "operation_id": f"spike-sync-del-create-{uuid4().hex[:8]}",
                        "device_id": "dev-a",
                        "sync_protocol_version": 1,
                        "command_type": "trip.create",
                        "entity_id": str(deleted_trip_id),
                        "base_version": None,
                        "client_created_at": now.isoformat(),
                        "payload": {
                            "title": "Soon Deleted Trip",
                            "destination": "Can Tho",
                            "notes": "SENSITIVE_DELETED_NOTE",
                        },
                    },
                )
            ).status_code == 201
            assert (
                await client.post(
                    "/_spike/sync/commands",
                    headers=h_a,
                    json={
                        "operation_id": f"spike-sync-act-create-{uuid4().hex[:8]}",
                        "device_id": "dev-a",
                        "sync_protocol_version": 1,
                        "command_type": "trip.create",
                        "entity_id": str(active_trip_id),
                        "base_version": None,
                        "client_created_at": now.isoformat(),
                        "payload": {
                            "title": "Active Trip",
                            "destination": "Hanoi",
                            "notes": "Visible",
                        },
                    },
                )
            ).status_code == 201
            assert (
                await client.post(
                    "/_spike/sync/commands",
                    headers=h_a,
                    json={
                        "operation_id": f"spike-sync-del-rm-{uuid4().hex[:8]}",
                        "device_id": "dev-a",
                        "sync_protocol_version": 1,
                        "command_type": "trip.delete",
                        "entity_id": str(deleted_trip_id),
                        "base_version": 1,
                        "client_created_at": now.isoformat(),
                        "payload": {},
                    },
                )
            ).status_code == 200

            # Snapshot while uow_hold is open -> snapshot_cursor is "0:0" (before all 3),
            # yet snapshot MUST carry deletion version (2) in tombstones without deleted text.
            snap_resp = await client.get("/_spike/sync/snapshot", headers=h_a)
            assert snap_resp.status_code == 200
            assert "SENSITIVE_DELETED_NOTE" not in snap_resp.text
            snap = snap_resp.json()
            assert snap["snapshot_cursor"] == "0:0"
            assert [item["id"] for item in snap["items"]] == [str(active_trip_id)]
            assert len(snap["tombstones"]) == 1
            assert snap["tombstones"][0]["id"] == str(deleted_trip_id)
            assert snap["tombstones"][0]["version"] == 2
            assert snap["checksum_sha256"] == compute_snapshot_checksum(
                snapshot_cursor=snap["snapshot_cursor"],
                authorized_scopes=snap["authorized_scopes"],
                items=snap["items"],
                tombstones=snap["tombstones"],
            )
            # Tampering with tombstones invalidates the snapshot checksum.
            assert snap["checksum_sha256"] != compute_snapshot_checksum(
                snapshot_cursor=snap["snapshot_cursor"],
                authorized_scopes=snap["authorized_scopes"],
                items=snap["items"],
                tombstones=[],
            )

            await uow_hold.rollback()

        # Paginated catch-up (limit=1) replays UPSERT v1 on page 1 before TOMBSTONE v2 on page 3;
        # the snapshot's tombstone version (2 > 1) prevents resurrection.
        page1 = (
            await client.get(
                f"/_spike/sync/changes?cursor={snap['snapshot_cursor']}&limit=1",
                headers=h_a,
            )
        ).json()
        assert page1["has_more"] is True
        assert page1["changes"][0]["entity_id"] == str(deleted_trip_id)
        assert page1["changes"][0]["change_type"] == "UPSERT"
        assert page1["changes"][0]["entity_version"] == 1
        assert page1["changes"][0]["entity_version"] < snap["tombstones"][0]["version"]
