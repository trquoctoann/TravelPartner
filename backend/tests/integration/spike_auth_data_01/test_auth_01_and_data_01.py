from __future__ import annotations

import asyncio
import json
import os
import struct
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
from sqlalchemy.exc import DataError, IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from tests.integration.spike_auth_data_01.prototype import (
    GeoPoint,
    PrivateResourceOwnershipAuthorizer,
    SpikeAccountModel,
    SpikePrivateResourceModel,
    SpikePrivateResourceRepository,
    create_spike_private_resource_router,
)
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AppSettings, Environment
from travel_partner.core.auth import (
    AuthorizationRequest,
    DenyByDefaultAuthorizer,
    Principal,
    derive_external_identity_hash,
    require_authorized,
)
from travel_partner.core.clock import FixedClock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.platform.audit import AuditWriter, build_audit_event_for_principal
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.models import AuditEventModel
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration

SPIKE_DIR = Path(__file__).resolve().parent
BACKEND_ROOT = SPIKE_DIR.parents[2]
ALEMBIC_SPIKE_INI = SPIKE_DIR / "alembic_spike.ini"
SPIKE_ISSUER = "https://auth.spike.travelpartner.test"
SPIKE_AUDIENCE = "travel-partner-api"
SPIKE_JWKS_URL = "https://auth.spike.travelpartner.test/.well-known/jwks.json"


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
        conn.execute("DROP TABLE IF EXISTS public.alembic_version_spike_auth_data_01")


@pytest.fixture(scope="module")
def spike_schema(migrator_db_url: str) -> Iterator[None]:
    """Apply isolated spike Alembic schema under tp_migrator and tear down cleanly afterward."""
    up = _run_spike_alembic(migrator_db_url, "upgrade", "head")
    assert up.returncode == 0, f"Spike Alembic upgrade failed:\n{up.stdout}\n{up.stderr}"
    try:
        yield
    finally:
        down = _run_spike_alembic(migrator_db_url, "downgrade", "base")
        _drop_spike_version_table(migrator_db_url)
        assert down.returncode == 0, (
            f"Spike Alembic downgrade failed:\n{down.stdout}\n{down.stderr}"
        )


@pytest.fixture
async def spike_engines(
    spike_schema: None,
    app_db_url: str,
    migrator_db_url: str,
) -> AsyncIterator[tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]]]:
    _ = spike_schema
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
    try:
        async with migrator_engine.begin() as conn:
            await conn.execute(
                text("TRUNCATE TABLE public.spike_private_resources, public.spike_accounts")
            )
        yield app_engine, migrator_engine, session_factory
    finally:
        async with migrator_engine.begin() as conn:
            await conn.execute(
                text("TRUNCATE TABLE public.spike_private_resources, public.spike_accounts")
            )
        await app_engine.dispose()
        await migrator_engine.dispose()


async def _seed_two_accounts(
    migrator_engine: AsyncEngine,
    *,
    now: datetime,
) -> tuple[UUID, UUID, Principal, Principal]:
    account_a_id = uuid4()
    account_b_id = uuid4()
    sub_a = f"sub-a-{account_a_id.hex[:8]}"
    sub_b = f"sub-b-{account_b_id.hex[:8]}"

    async with migrator_engine.begin() as conn:
        await conn.execute(
            insert(SpikeAccountModel),
            [
                {
                    "id": account_a_id,
                    "issuer": SPIKE_ISSUER,
                    "external_subject": sub_a,
                    "external_identity_hash": derive_external_identity_hash(SPIKE_ISSUER, sub_a),
                    "display_label": "Account Alpha",
                    "created_at": now,
                },
                {
                    "id": account_b_id,
                    "issuer": SPIKE_ISSUER,
                    "external_subject": sub_b,
                    "external_identity_hash": derive_external_identity_hash(SPIKE_ISSUER, sub_b),
                    "display_label": "Account Beta",
                    "created_at": now,
                },
            ],
        )

    principal_a = Principal(
        issuer=SPIKE_ISSUER,
        subject=sub_a,
        scopes=frozenset({"trips:write"}),
        internal_account_id=str(account_a_id),
    )
    principal_b = Principal(
        issuer=SPIKE_ISSUER,
        subject=sub_b,
        scopes=frozenset({"trips:write"}),
        internal_account_id=str(account_b_id),
    )
    return account_a_id, account_b_id, principal_a, principal_b


def _make_rsa_keypair() -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict["kid"] = "spike-rs256-key-1"
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "RS256"
    return private_key, jwk_dict


def _sign_token(
    private_key: rsa.RSAPrivateKey,
    *,
    subject: str,
    now: datetime,
    issuer: str = SPIKE_ISSUER,
    kid: str = "spike-rs256-key-1",
) -> str:
    payload = {
        "iss": issuer,
        "sub": subject,
        "aud": SPIKE_AUDIENCE,
        "scope": "trips:read trips:write",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=15)).timestamp()),
        "jti": uuid4().hex,
    }
    return jwt.encode(payload, private_key, algorithm="RS256", headers={"kid": kid})


async def test_data_01_alembic_migration_offline_sql_autogenerate_and_rollback(
    spike_schema: None,
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    _ = spike_schema

    # Offline SQL generation must include PostGIS column, constraints, and RLS policies.
    offline_up = _run_spike_alembic(migrator_db_url, "upgrade", "head", "--sql")
    assert offline_up.returncode == 0, offline_up.stderr
    assert "CREATE TABLE spike_accounts" in offline_up.stdout
    assert "CREATE TABLE spike_private_resources" in offline_up.stdout
    assert "geometry(Point, 4326)" in offline_up.stdout
    assert "ON DELETE RESTRICT" in offline_up.stdout
    assert (
        "ALTER TABLE public.spike_private_resources ENABLE ROW LEVEL SECURITY" in offline_up.stdout
    )
    assert "CREATE POLICY spike_private_resources_owner_select" in offline_up.stdout

    offline_down = _run_spike_alembic(
        migrator_db_url, "downgrade", "20261130_spike01:base", "--sql"
    )
    assert offline_down.returncode == 0, offline_down.stderr
    assert "DROP TABLE spike_private_resources" in offline_down.stdout
    assert "DROP TABLE spike_accounts" in offline_down.stdout

    # Autogenerate comparison against real PostgreSQL 17 / PostGIS 3.5 must produce zero diff.
    check = _run_spike_alembic(migrator_db_url, "check")
    assert check.returncode == 0, (
        f"Unexpected spike autogenerate diff:\n{check.stdout}\n{check.stderr}"
    )

    # Verify full downgrade -> clean upgrade reversibility.
    down = _run_spike_alembic(migrator_db_url, "downgrade", "base")
    assert down.returncode == 0, down.stderr
    up = _run_spike_alembic(migrator_db_url, "upgrade", "head")
    assert up.returncode == 0, up.stderr

    # Verify table ownership, RLS enabled, and tp_app cannot disable RLS or escalate roles.
    app_engine = create_async_db_engine(
        app_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    try:
        async with app_engine.connect() as conn:
            meta_rows = (
                await conn.execute(
                    text(
                        "SELECT t.tablename, t.tableowner, c.relrowsecurity "
                        "FROM pg_tables t "
                        "JOIN pg_class c ON c.relname = t.tablename "
                        "JOIN pg_namespace n "
                        "ON n.oid = c.relnamespace AND n.nspname = t.schemaname "
                        "WHERE t.schemaname = 'public' "
                        "AND t.tablename IN ('spike_accounts', 'spike_private_resources') "
                        "ORDER BY t.tablename"
                    )
                )
            ).all()
        assert meta_rows == [
            ("spike_accounts", "tp_migrator", True),
            ("spike_private_resources", "tp_migrator", True),
        ]

        for forbidden_sql in (
            "ALTER TABLE public.spike_private_resources DISABLE ROW LEVEL SECURITY",
            "DROP POLICY spike_private_resources_owner_select ON public.spike_private_resources",
            "SET ROLE tp_migrator",
        ):
            with pytest.raises(ProgrammingError) as exc_info:
                async with app_engine.begin() as conn:
                    await conn.execute(text(forbidden_sql))
            assert isinstance(exc_info.value.orig, psycopg.errors.InsufficientPrivilege)
    finally:
        await app_engine.dispose()


async def test_data_01_constraints_postgis_repository_flush_and_uow_rollback(
    spike_engines: tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, migrator_engine, session_factory = spike_engines
    now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    clock = FixedClock(now)
    account_a_id, _, principal_a, _ = await _seed_two_accounts(migrator_engine, now=now)
    repo = SpikePrivateResourceRepository()
    audit_writer = AuditWriter(clock=clock)

    # 1. Duplicate (issuer, external_subject) rejected by UNIQUE constraint.
    with pytest.raises(IntegrityError):
        async with migrator_engine.begin() as conn:
            await conn.execute(
                insert(SpikeAccountModel).values(
                    id=uuid4(),
                    issuer=principal_a.issuer,
                    external_subject=principal_a.subject,
                    external_identity_hash=derive_external_identity_hash(
                        SPIKE_ISSUER, f"distinct-{uuid4().hex}"
                    ),
                    display_label="Duplicate Identity",
                    created_at=now,
                )
            )

    # 2. CHECK constraints reject blank title, non-private visibility, bad coords, and wrong SRID.
    bad_rows: list[dict[str, Any]] = [
        {"title": "   ", "visibility": "private", "version": 1, "loc": None},
        {"title": "Valid", "visibility": "public", "version": 1, "loc": None},
        {"title": "Valid", "visibility": "private", "version": 0, "loc": None},
        {
            "title": "Out-of-bounds lon",
            "visibility": "private",
            "version": 1,
            "loc": "SRID=4326;POINT(181.0 10.0)",
        },
        {
            "title": "Out-of-bounds lat",
            "visibility": "private",
            "version": 1,
            "loc": "SRID=4326;POINT(106.7 95.0)",
        },
        {
            "title": "Wrong SRID",
            "visibility": "private",
            "version": 1,
            "loc": "SRID=3857;POINT(106.7 10.7)",
        },
    ]
    for case in bad_rows:
        with pytest.raises((IntegrityError, DataError)):
            async with migrator_engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO public.spike_private_resources "
                        "(id, owner_account_id, visibility, title, secret_note, "
                        "location, version, created_at, updated_at) "
                        "VALUES (:id, :owner, :vis, :title, 'note', "
                        "ST_GeomFromEWKT(CAST(:loc AS text)), "
                        ":ver, :now, :now)"
                    ),
                    {
                        "id": uuid4(),
                        "owner": account_a_id,
                        "vis": case["visibility"],
                        "title": case["title"],
                        "loc": case["loc"],
                        "ver": case["version"],
                        "now": now,
                    },
                )

    # 3. FK rejects unknown owner_account_id.
    with pytest.raises(IntegrityError):
        async with migrator_engine.begin() as conn:
            await conn.execute(
                insert(SpikePrivateResourceModel).values(
                    id=uuid4(),
                    owner_account_id=uuid4(),
                    visibility="private",
                    title="Orphan",
                    secret_note="orphan",
                    location=None,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )

    # 4. Repository flush + AuditWriter rollback atomicity on exception (zero partial writes).
    aborted_id = uuid4()
    ctx_a = DbActorContext.from_principal(principal_a)
    with pytest.raises(RuntimeError, match="force-rollback"):
        async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_a) as uow:
            await repo.add(
                uow.session,
                SpikePrivateResourceModel(
                    id=aborted_id,
                    owner_account_id=account_a_id,
                    visibility="private",
                    title="Must Roll Back",
                    secret_note="secret",
                    location=GeoPoint(106.7009, 10.7769),
                    version=1,
                    created_at=now,
                    updated_at=now,
                ),
            )
            await audit_writer.record(
                uow.session,
                build_audit_event_for_principal(
                    principal_a,
                    action="spike.private_resource.created",
                    target_type="spike_private_resource",
                    target_id=str(aborted_id),
                    after_version=1,
                ),
            )
            raise RuntimeError("force-rollback")

    async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_a) as uow:
        assert await repo.get_by_id(uow.session, resource_id=aborted_id) is None
        orphan_audit = (
            await uow.session.scalars(
                select(AuditEventModel).where(AuditEventModel.target_id == str(aborted_id))
            )
        ).all()
        assert orphan_audit == []

    # 5. Committed PostGIS geometry(Point, 4326) + Unicode + optimistic concurrency + FK RESTRICT.
    saved_id = uuid4()
    unicode_title = "Phở Thìn — Đà Nẵng"
    async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_a) as uow:
        await repo.add(
            uow.session,
            SpikePrivateResourceModel(
                id=saved_id,
                owner_account_id=account_a_id,
                visibility="private",
                title=unicode_title,
                secret_note="Passport vault test ref",
                location=GeoPoint(106.7009, 10.7769),
                version=1,
                created_at=now,
                updated_at=now,
            ),
        )
        await uow.commit()

    # 6. Near-zero and boundary WGS-84 coordinates (where PostGIS EWKT emits scientific notation)
    # must round-trip losslessly across fresh UoW sessions via structural EWKB and EWKT parsing.
    edge_points = (
        GeoPoint(1e-10, 10.0),
        GeoPoint(10.0, -1e-9),
        GeoPoint(-1e-12, 1e-12),
        GeoPoint(0.0, 0.0),
        GeoPoint(-180.0, -90.0),
        GeoPoint(180.0, 90.0),
    )
    edge_ids: list[tuple[UUID, GeoPoint]] = []
    async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_a) as uow:
        for idx, pt in enumerate(edge_points):
            edge_id = uuid4()
            edge_ids.append((edge_id, pt))
            await repo.add(
                uow.session,
                SpikePrivateResourceModel(
                    id=edge_id,
                    owner_account_id=account_a_id,
                    visibility="private",
                    title=f"Edge Point {idx}",
                    secret_note="edge-coord-check",
                    location=pt,
                    version=1,
                    created_at=now,
                    updated_at=now,
                ),
            )
        await uow.commit()

    # Fresh UoW (empty SQLAlchemy identity map) forces real PostGIS -> result_processor decoding.
    async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_a) as uow:
        for edge_id, expected_pt in edge_ids:
            reloaded = await repo.get_by_id(uow.session, resource_id=edge_id)
            assert reloaded is not None
            assert reloaded.location == expected_pt

            raw_ewkt = await uow.session.scalar(
                text(
                    "SELECT ST_AsEWKT(location) FROM public.spike_private_resources WHERE id = :rid"
                ),
                {"rid": edge_id},
            )
            assert isinstance(raw_ewkt, str)
            if expected_pt in {GeoPoint(1e-10, 10.0), GeoPoint(10.0, -1e-9)}:
                assert "e" in raw_ewkt.lower()
            assert GeoPoint.from_ewkt(raw_ewkt) == expected_pt

    # Codec negative/endianness checks (finite guard, big-endian EWKB, wrong SRID).
    with pytest.raises(ValueError, match="finite"):
        GeoPoint(float("nan"), 10.0)
    with pytest.raises(ValueError, match="finite"):
        GeoPoint(10.0, float("inf"))
    big_endian_ewkb = b"\x00" + (0x20000001).to_bytes(4, "big") + (4326).to_bytes(4, "big")
    big_endian_ewkb += struct.pack(">2d", 1e-10, -1e-9)
    assert GeoPoint.from_ewkb(big_endian_ewkb) == GeoPoint(1e-10, -1e-9)
    wrong_srid_ewkb = b"\x01" + (0x20000001).to_bytes(4, "little") + (3857).to_bytes(4, "little")
    wrong_srid_ewkb += struct.pack("<2d", 10.0, 10.0)
    with pytest.raises(ValueError, match="SRID"):
        GeoPoint.from_ewkb(wrong_srid_ewkb)

    async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_a) as uow:
        loaded = await repo.get_by_id(uow.session, resource_id=saved_id)
        assert loaded is not None
        assert loaded.title == unicode_title
        assert loaded.location == GeoPoint(106.7009, 10.7769)

        # Stale expected_version returns None instead of silently overwriting.
        stale_attempt = await repo.update_with_optimistic_version(
            uow.session,
            resource_id=saved_id,
            owner_account_id=account_a_id,
            expected_version=99,
            title="Stale Write",
            secret_note="Stale",
            location=None,
            updated_at=now + timedelta(minutes=1),
        )
        assert stale_attempt is None

    # FK ON DELETE RESTRICT prevents deleting an account while private resources exist.
    with pytest.raises(IntegrityError):
        async with migrator_engine.begin() as conn:
            await conn.execute(
                delete(SpikeAccountModel).where(SpikeAccountModel.id == account_a_id)
            )


async def test_auth_01_api_two_accounts_ownership_deny_by_default_and_idor_negative(
    spike_engines: tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, migrator_engine, session_factory = spike_engines
    now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    clock = FixedClock(now)
    account_a_id, account_b_id, principal_a, principal_b = await _seed_two_accounts(
        migrator_engine, now=now
    )
    private_key, jwk_dict = _make_rsa_keypair()
    wrong_key, _ = _make_rsa_keypair()

    token_a = _sign_token(private_key, subject=principal_a.subject, now=now)
    token_b = _sign_token(private_key, subject=principal_b.subject, now=now)
    token_unmapped = _sign_token(private_key, subject="sub-unmapped-external", now=now)
    token_wrong_sig = _sign_token(wrong_key, subject=principal_a.subject, now=now)
    token_wrong_iss = _sign_token(
        private_key,
        subject=principal_a.subject,
        now=now,
        issuer="https://evil.issuer.example",
    )

    def _mock_jwks_client(_settings: AppSettings) -> httpx.AsyncClient:
        def _handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == SPIKE_JWKS_URL:
                return httpx.Response(200, json={"keys": [jwk_dict]})
            return httpx.Response(404)

        return httpx.AsyncClient(transport=httpx.MockTransport(_handler))

    settings = AppSettings(
        environment=Environment.LOCAL,
        auth_enabled=True,
        auth_issuer=SPIKE_ISSUER,
        auth_audience=(SPIKE_AUDIENCE,),
        auth_jwks_url=SPIKE_JWKS_URL,
        metrics_enabled=False,
    )

    # 1. Default DenyByDefaultAuthorizer rejects authenticated callers on all actions.
    deny_app = create_app(
        settings=settings,
        clock=clock,
        authorizer=DenyByDefaultAuthorizer(),
        http_client_factory=_mock_jwks_client,
    )
    deny_app.include_router(
        create_spike_private_resource_router(session_factory=session_factory, clock=clock)
    )
    async with (
        deny_app.router.lifespan_context(deny_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=deny_app), base_url="http://testserver"
        ) as client,
    ):
        denied_create = await client.post(
            "/_spike/private-resources",
            headers={"Authorization": f"Bearer {token_a}"},
            json={"title": "Blocked by default", "secret_note": "secret"},
        )
        assert denied_create.status_code == 403
        assert denied_create.json()["code"] == "FORBIDDEN"

    # 2. Direct ownership policy negative check (Account B targeting Account A's resource).
    policy_authorizer = PrivateResourceOwnershipAuthorizer()
    with pytest.raises(AppError) as exc_info:
        await require_authorized(
            policy_authorizer,
            AuthorizationRequest(
                principal=principal_b,
                action="private_resource.read",
                resource_type="private_resource",
                resource_id=str(uuid4()),
                owner_account_id=str(account_a_id),
            ),
        )
    assert exc_info.value.code == ErrorCode.FORBIDDEN

    # 3. Full FastAPI stack with ownership authorizer + real JWKS + real PostgreSQL RLS.
    app = create_app(
        settings=settings,
        clock=clock,
        authorizer=policy_authorizer,
        http_client_factory=_mock_jwks_client,
    )
    app.include_router(
        create_spike_private_resource_router(session_factory=session_factory, clock=clock)
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client,
    ):
        # Missing / forged / wrong-issuer tokens fail closed with 401 UNAUTHENTICATED.
        for bad_headers in (
            {},
            {"Authorization": f"Bearer {token_wrong_sig}"},
            {"Authorization": f"Bearer {token_wrong_iss}"},
        ):
            unauth = await client.get("/_spike/private-resources", headers=bad_headers)
            assert unauth.status_code == 401
            assert unauth.json()["code"] == "UNAUTHENTICATED"

        # Valid JWT with no internal account mapping fails closed with 403 FORBIDDEN.
        unmapped_resp = await client.get(
            "/_spike/private-resources",
            headers={"Authorization": f"Bearer {token_unmapped}"},
        )
        assert unmapped_resp.status_code == 403
        assert unmapped_resp.json()["code"] == "FORBIDDEN"

        # Unregistered action fails closed with 403 FORBIDDEN under deny-by-default policy.
        unregistered_resp = await client.post(
            "/_spike/private-resources/_unregistered-action",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert unregistered_resp.status_code == 403
        assert unregistered_resp.json()["code"] == "FORBIDDEN"

        # Client-supplied owner_account_id is rejected (extra="forbid" -> 422 VALIDATION_ERROR).
        spoof_resp = await client.post(
            "/_spike/private-resources",
            headers={"Authorization": f"Bearer {token_b}"},
            json={
                "title": "Spoof attempt",
                "secret_note": "spoof",
                "owner_account_id": str(account_a_id),
            },
        )
        assert spoof_resp.status_code == 422
        assert spoof_resp.json()["code"] == "VALIDATION_ERROR"

        # Account A and Account B each create a private resource.
        create_a = await client.post(
            "/_spike/private-resources",
            headers={"Authorization": f"Bearer {token_a}"},
            json={
                "title": "Hồ Gươm — Hà Nội",
                "secret_note": "ALPHA-PRIVATE-BOOKING-991",
                "location": {"longitude": 105.8525, "latitude": 21.0285},
            },
        )
        assert create_a.status_code == 201
        res_a = create_a.json()
        assert res_a["owner_account_id"] == str(account_a_id)
        assert res_a["version"] == 1
        assert res_a["title"] == "Hồ Gươm — Hà Nội"

        create_b = await client.post(
            "/_spike/private-resources",
            headers={"Authorization": f"Bearer {token_b}"},
            json={"title": "Beta Solo Trip", "secret_note": "BETA-PRIVATE-NOTE-442"},
        )
        assert create_b.status_code == 201
        res_b = create_b.json()
        assert res_b["owner_account_id"] == str(account_b_id)

        # List isolation: each caller only sees their own private resources.
        list_a = await client.get(
            "/_spike/private-resources",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        list_b = await client.get(
            "/_spike/private-resources",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert [item["id"] for item in list_a.json()] == [res_a["id"]]
        assert [item["id"] for item in list_b.json()] == [res_b["id"]]

        # IDOR negative tests: Account B cannot read, update, or delete Account A's resource.
        idor_get = await client.get(
            f"/_spike/private-resources/{res_a['id']}",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert idor_get.status_code == 404
        assert "ALPHA-PRIVATE-BOOKING-991" not in idor_get.text

        idor_patch = await client.patch(
            f"/_spike/private-resources/{res_a['id']}",
            headers={"Authorization": f"Bearer {token_b}"},
            json={
                "expected_version": 1,
                "title": "Tampered",
                "secret_note": "Tampered",
            },
        )
        assert idor_patch.status_code == 404

        idor_delete = await client.delete(
            f"/_spike/private-resources/{res_a['id']}",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert idor_delete.status_code == 404

        # Near-zero coordinate API round-trip (where PostGIS EWKT emits scientific notation).
        near_zero_create = await client.post(
            "/_spike/private-resources",
            headers={"Authorization": f"Bearer {token_a}"},
            json={
                "title": "Near-Zero Meridian",
                "secret_note": "ALPHA-NEAR-ZERO",
                "location": {"longitude": 1e-10, "latitude": -1e-9},
            },
        )
        assert near_zero_create.status_code == 201
        near_zero_id = near_zero_create.json()["id"]
        near_zero_get = await client.get(
            f"/_spike/private-resources/{near_zero_id}",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert near_zero_get.status_code == 200
        assert near_zero_get.json()["location"] == {"longitude": 1e-10, "latitude": -1e-9}
        near_zero_del = await client.delete(
            f"/_spike/private-resources/{near_zero_id}",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert near_zero_del.status_code == 204

        # Account A confirms its row is untouched and updates with optimistic version checks.
        stale_patch = await client.patch(
            f"/_spike/private-resources/{res_a['id']}",
            headers={"Authorization": f"Bearer {token_a}"},
            json={
                "expected_version": 5,
                "title": "Stale",
                "secret_note": "Stale",
            },
        )
        assert stale_patch.status_code == 409
        assert stale_patch.json()["code"] == "VERSION_CONFLICT"

        good_patch = await client.patch(
            f"/_spike/private-resources/{res_a['id']}",
            headers={"Authorization": f"Bearer {token_a}"},
            json={
                "expected_version": 1,
                "title": "Hồ Gươm Updated",
                "secret_note": "ALPHA-UPDATED",
                "location": {"longitude": 105.8525, "latitude": 21.0285},
            },
        )
        assert good_patch.status_code == 200
        assert good_patch.json()["version"] == 2

        delete_a = await client.delete(
            f"/_spike/private-resources/{res_a['id']}",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert delete_a.status_code == 204


async def test_auth_01_direct_postgres_rls_defense_in_depth_under_tp_app(
    spike_engines: tuple[AsyncEngine, AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, migrator_engine, session_factory = spike_engines
    now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    account_a_id, account_b_id, principal_a, principal_b = await _seed_two_accounts(
        migrator_engine, now=now
    )
    res_a_id = uuid4()
    res_b_id = uuid4()

    async with migrator_engine.begin() as conn:
        await conn.execute(
            insert(SpikePrivateResourceModel),
            [
                {
                    "id": res_a_id,
                    "owner_account_id": account_a_id,
                    "visibility": "private",
                    "title": "Alpha Secret",
                    "secret_note": "alpha-only",
                    "location": None,
                    "version": 1,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": res_b_id,
                    "owner_account_id": account_b_id,
                    "visibility": "private",
                    "title": "Beta Secret",
                    "secret_note": "beta-only",
                    "location": None,
                    "version": 1,
                    "created_at": now,
                    "updated_at": now,
                },
            ],
        )

    # 1. Unset actor context and system actor context must both fail closed under tp_app.
    for non_user_ctx in (None, DbActorContext.system("worker")):
        async with SqlAlchemyUnitOfWork(session_factory, actor_context=non_user_ctx) as uow:
            visible_accounts = (await uow.session.scalars(select(SpikeAccountModel.id))).all()
            visible_resources = (
                await uow.session.scalars(select(SpikePrivateResourceModel.id))
            ).all()
            assert visible_accounts == []
            assert visible_resources == []

            upd_ids = (
                await uow.session.scalars(
                    update(SpikePrivateResourceModel)
                    .where(SpikePrivateResourceModel.id == res_a_id)
                    .values(title="Hijacked")
                    .returning(SpikePrivateResourceModel.id)
                )
            ).all()
            assert upd_ids == []
            del_ids = (
                await uow.session.scalars(
                    delete(SpikePrivateResourceModel)
                    .where(SpikePrivateResourceModel.id == res_a_id)
                    .returning(SpikePrivateResourceModel.id)
                )
            ).all()
            assert del_ids == []

        with pytest.raises(ProgrammingError) as exc_info:
            async with SqlAlchemyUnitOfWork(session_factory, actor_context=non_user_ctx) as uow:
                await uow.session.execute(
                    insert(SpikePrivateResourceModel).values(
                        id=uuid4(),
                        owner_account_id=account_a_id,
                        visibility="private",
                        title="Unscoped insert",
                        secret_note="denied",
                        location=None,
                        version=1,
                        created_at=now,
                        updated_at=now,
                    )
                )
        assert isinstance(exc_info.value.orig, psycopg.errors.InsufficientPrivilege)

    # 2. Account B context with NO WHERE clause sees only Account B and cannot mutate Account A.
    ctx_b = DbActorContext.from_principal(principal_b)
    async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_b) as uow:
        seen_accounts = list((await uow.session.scalars(select(SpikeAccountModel.id))).all())
        seen_resources = list(
            (await uow.session.scalars(select(SpikePrivateResourceModel.id))).all()
        )
        assert seen_accounts == [account_b_id]
        assert seen_resources == [res_b_id]

        cross_upd_ids = (
            await uow.session.scalars(
                update(SpikePrivateResourceModel)
                .where(SpikePrivateResourceModel.id == res_a_id)
                .values(title="Cross-account overwrite")
                .returning(SpikePrivateResourceModel.id)
            )
        ).all()
        assert cross_upd_ids == []
        cross_del_ids = (
            await uow.session.scalars(
                delete(SpikePrivateResourceModel)
                .where(SpikePrivateResourceModel.id == res_a_id)
                .returning(SpikePrivateResourceModel.id)
            )
        ).all()
        assert cross_del_ids == []

    # 3. Account B cannot insert a row claiming owner_account_id=account_a_id (RLS WITH CHECK).
    with pytest.raises(ProgrammingError) as insert_exc:
        async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_b) as uow:
            await uow.session.execute(
                insert(SpikePrivateResourceModel).values(
                    id=uuid4(),
                    owner_account_id=account_a_id,
                    visibility="private",
                    title="Forged Owner",
                    secret_note="denied",
                    location=None,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
    assert isinstance(insert_exc.value.orig, psycopg.errors.InsufficientPrivilege)

    # 4. Account B cannot reassign its own resource to Account A (RLS UPDATE WITH CHECK).
    with pytest.raises(ProgrammingError) as reassign_exc:
        async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_b) as uow:
            await uow.session.execute(
                update(SpikePrivateResourceModel)
                .where(SpikePrivateResourceModel.id == res_b_id)
                .values(owner_account_id=account_a_id)
            )
    assert isinstance(reassign_exc.value.orig, psycopg.errors.InsufficientPrivilege)

    # 5. Account A sees only Account A's untouched row.
    ctx_a = DbActorContext.from_principal(principal_a)
    async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_a) as uow:
        seen_a = list((await uow.session.scalars(select(SpikePrivateResourceModel))).all())
        assert [(row.id, row.title) for row in seen_a] == [(res_a_id, "Alpha Secret")]


async def test_auth_01_data_01_pooled_connection_reuse_and_concurrent_task_isolation(
    spike_schema: None,
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    _ = spike_schema
    now = datetime(2026, 12, 1, 10, 30, tzinfo=UTC)
    migrator_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    single_conn_engine = create_async_db_engine(
        app_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    concurrent_engine = create_async_db_engine(
        app_db_url, pool_size=2, max_overflow=0, connect_timeout_seconds=5.0
    )

    try:
        async with migrator_engine.begin() as conn:
            await conn.execute(
                text("TRUNCATE TABLE public.spike_private_resources, public.spike_accounts")
            )

        account_a_id, account_b_id, principal_a, principal_b = await _seed_two_accounts(
            migrator_engine, now=now
        )
        res_a_id = uuid4()
        res_b_id = uuid4()
        async with migrator_engine.begin() as conn:
            await conn.execute(
                insert(SpikePrivateResourceModel),
                [
                    {
                        "id": res_a_id,
                        "owner_account_id": account_a_id,
                        "visibility": "private",
                        "title": "Pool Alpha",
                        "secret_note": "a",
                        "location": None,
                        "version": 1,
                        "created_at": now,
                        "updated_at": now,
                    },
                    {
                        "id": res_b_id,
                        "owner_account_id": account_b_id,
                        "visibility": "private",
                        "title": "Pool Beta",
                        "secret_note": "b",
                        "location": None,
                        "version": 1,
                        "created_at": now,
                        "updated_at": now,
                    },
                ],
            )

        ctx_a = DbActorContext.from_principal(principal_a)
        ctx_b = DbActorContext.from_principal(principal_b)

        # Part A: Single physical connection reuse across commit, rollback, exception, and cancel.
        single_factory = create_session_factory(single_conn_engine)
        observed_pids: list[int] = []

        async def _probe(
            actor_ctx: DbActorContext | None,
            *,
            commit: bool = False,
        ) -> tuple[str | None, list[UUID]]:
            async with SqlAlchemyUnitOfWork(single_factory, actor_context=actor_ctx) as uow:
                pid = await uow.session.scalar(text("SELECT pg_backend_pid()"))
                assert isinstance(pid, int)
                observed_pids.append(pid)
                guc = await uow.session.scalar(
                    text("SELECT current_setting('app.account_id', true)")
                )
                rows = list((await uow.session.scalars(select(SpikePrivateResourceModel.id))).all())
                if commit:
                    await uow.commit()
                return (str(guc) if guc is not None else None), rows

        guc_1, rows_1 = await _probe(ctx_a, commit=True)
        assert guc_1 == str(account_a_id)
        assert rows_1 == [res_a_id]

        guc_2, rows_2 = await _probe(None)
        assert guc_2 in (None, "")
        assert rows_2 == []

        guc_3, rows_3 = await _probe(ctx_b, commit=True)
        assert guc_3 == str(account_b_id)
        assert rows_3 == [res_b_id]

        with pytest.raises(RuntimeError, match="tx-fail"):
            async with SqlAlchemyUnitOfWork(single_factory, actor_context=ctx_a) as uow:
                pid = await uow.session.scalar(text("SELECT pg_backend_pid()"))
                assert isinstance(pid, int)
                observed_pids.append(pid)
                raise RuntimeError("tx-fail")

        guc_5, rows_5 = await _probe(None)
        assert guc_5 in (None, "")
        assert rows_5 == []

        entered = asyncio.Event()
        gate = asyncio.Event()

        async def _cancelled_tx() -> None:
            async with SqlAlchemyUnitOfWork(single_factory, actor_context=ctx_a) as uow:
                pid = await uow.session.scalar(text("SELECT pg_backend_pid()"))
                assert isinstance(pid, int)
                observed_pids.append(pid)
                rows = list((await uow.session.scalars(select(SpikePrivateResourceModel.id))).all())
                assert rows == [res_a_id]
                entered.set()
                await gate.wait()

        task = asyncio.create_task(_cancelled_tx())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        guc_7, rows_7 = await _probe(None)
        assert guc_7 in (None, "")
        assert rows_7 == []
        # All 7 transactions executed on the single pooled backend PID with zero context bleed.
        assert len(observed_pids) == 7
        assert len(set(observed_pids)) == 1

        # Part B: 18 concurrent tasks sharing a 2-connection pool stay strictly isolated.
        concurrent_factory = create_session_factory(concurrent_engine)

        async def _concurrent_worker(idx: int) -> tuple[int, str, list[UUID]]:
            mod = idx % 3
            actor_ctx = ctx_a if mod == 0 else (ctx_b if mod == 1 else None)
            label = "A" if mod == 0 else ("B" if mod == 1 else "NONE")
            async with SqlAlchemyUnitOfWork(concurrent_factory, actor_context=actor_ctx) as uow:
                sid = id(uow.session)
                await asyncio.sleep(0.015 if mod == 0 else 0.01)
                rows = list((await uow.session.scalars(select(SpikePrivateResourceModel.id))).all())
                await uow.commit()
                return sid, label, rows

        results = await asyncio.gather(*(_concurrent_worker(i) for i in range(18)))
        assert len({sid for sid, _, _ in results}) == 18
        for _, label, rows in results:
            if label == "A":
                assert rows == [res_a_id]
            elif label == "B":
                assert rows == [res_b_id]
            else:
                assert rows == []
    finally:
        async with migrator_engine.begin() as conn:
            await conn.execute(
                text("TRUNCATE TABLE public.spike_private_resources, public.spike_accounts")
            )
        await single_conn_engine.dispose()
        await concurrent_engine.dispose()
        await migrator_engine.dispose()
