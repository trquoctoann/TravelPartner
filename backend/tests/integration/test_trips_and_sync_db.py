from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError

from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AuthAlgorithm, load_app_settings
from travel_partner.core.auth import ActorType
from travel_partner.core.canonical_json import compute_command_fingerprint
from travel_partner.core.clock import Clock
from travel_partner.modules.sync.domain.entities import compute_snapshot_checksum
from travel_partner.modules.sync.infrastructure.models import SyncChangeModel
from travel_partner.modules.trips.domain.validators import CURRENCY_REGISTRY_VERSION
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.models import AuditEventModel, IdempotencyRecordModel
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration

BACKEND_ROOT = Path(__file__).resolve().parents[2]


class _MutableClock(Clock):
    def __init__(self, initial: datetime) -> None:
        self._now = initial.astimezone(UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> datetime:
        self._now = self._now + delta
        return self._now


def _run_alembic(migrator_db_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("TP_") and not k.upper().startswith("PG")
    }
    clean_env["TP_DB_MIGRATOR_URL"] = migrator_db_url
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_ROOT,
        env=clean_env,
        check=False,
        capture_output=True,
        text=True,
    )


class _TestJwksServer:
    def __init__(self, jwk: dict[str, Any]) -> None:
        self.jwk = jwk
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._build_handler())
        self.port: int = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def issuer(self) -> str:
        return f"http://127.0.0.1:{self.port}/auth/v1"

    @property
    def jwks_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/auth/v1/.well-known/jwks.json"

    def _build_handler(self) -> type[BaseHTTPRequestHandler]:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps({"keys": [parent.jwk]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                _ = (format, args)

        return Handler

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5.0)


@contextmanager
def _running_ec_jwks() -> Iterator[tuple[_TestJwksServer, ec.EllipticCurvePrivateKey]]:
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub.update({"kid": "pg-b2-ec-1", "use": "sig", "alg": "ES256"})
    server = _TestJwksServer(pub)
    server.start()
    try:
        yield server, priv
    finally:
        server.stop()


def _sign_es256(
    priv: ec.EllipticCurvePrivateKey,
    *,
    issuer: str,
    subject: str,
    session_id: str,
    iat: datetime,
    exp: datetime,
) -> str:
    return jwt.encode(
        {
            "iss": issuer,
            "sub": subject,
            "aud": "authenticated",
            "role": "authenticated",
            "session_id": session_id,
            "iat": int(iat.timestamp()),
            "exp": int(exp.timestamp()),
        },
        priv,
        algorithm="ES256",
        headers={"kid": "pg-b2-ec-1"},
    )


async def _cleanup_trips_and_sync_tables(migrator_db_url: str) -> None:
    mig_engine = create_async_db_engine(
        migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    try:
        async with mig_engine.begin() as conn:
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


async def _bootstrap_user(
    client: httpx.AsyncClient,
    *,
    token: str,
    device_id: str,
    display_name: str,
    preferred_currency: str = "USD",
) -> tuple[str, str]:
    resp = await client.post(
        "/api/v1/account/bootstrap",
        json={
            "device_id": device_id,
            "device_label": f"{display_name} Phone",
            "display_name": display_name,
            "preferred_currency": preferred_currency,
            "home_timezone": "Asia/Ho_Chi_Minh",
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code in {200, 201}, resp.text
    body = resp.json()
    return str(body["account_id"]), str(body["current_session_id"])


def _make_create_command(
    *,
    entity_id: UUID,
    operation_id: str,
    created_at: datetime,
    title: str = "Kyoto Autumn Solo",
    destination_summary: str = "Kyoto, Japan",
    notes: str = "Private solo itinerary notes",
    base_currency: str | None = None,
    device_id: str = "dev-alpha-1",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "title": title,
        "destination_summary": destination_summary,
        "notes": notes,
        "expected_travelers": 1,
    }
    if base_currency is not None:
        payload["base_currency"] = base_currency
    return {
        "operation_id": operation_id,
        "device_id": device_id,
        "sync_protocol_version": 1,
        "command_type": "trip.create",
        "entity_id": str(entity_id),
        "base_version": 0,
        "client_created_at": created_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "payload": payload,
    }


async def test_migration_0004_2x_reversibility_ownership_rls_and_readiness(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    await _cleanup_trips_and_sync_tables(migrator_db_url)
    for _ in range(2):
        down = _run_alembic(migrator_db_url, "downgrade", "20261204_0003")
        assert down.returncode == 0, down.stderr
        up = _run_alembic(migrator_db_url, "upgrade", "head")
        assert up.returncode == 0, up.stderr

    check = _run_alembic(migrator_db_url, "check")
    assert check.returncode == 0, f"Alembic check diff:\n{check.stdout}\n{check.stderr}"

    mig_engine = create_async_db_engine(
        migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    try:
        async with mig_engine.connect() as conn:
            owner_rows = (
                await conn.execute(
                    text(
                        "SELECT tablename, tableowner FROM pg_tables "
                        "WHERE schemaname = 'public' "
                        "AND tablename IN ("
                        "'trips', 'trip_memberships', 'sync_changes', "
                        "'entitlement_events', 'sync_watermarks'"
                        ")"
                    )
                )
            ).all()
            owners = {str(row[0]): str(row[1]) for row in owner_rows}
            assert owners == {
                "trips": "tp_migrator",
                "trip_memberships": "tp_migrator",
                "sync_changes": "tp_migrator",
                "entitlement_events": "tp_migrator",
                "sync_watermarks": "tp_migrator",
            }

            rls_rows = (
                await conn.execute(
                    text(
                        "SELECT c.relname, c.relrowsecurity FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' "
                        "AND c.relname IN ("
                        "'trips', 'trip_memberships', 'sync_changes', "
                        "'entitlement_events', 'sync_watermarks'"
                        ")"
                    )
                )
            ).all()
            rls_flags = {str(row[0]): bool(row[1]) for row in rls_rows}
            assert rls_flags == {
                "trips": True,
                "trip_memberships": True,
                "sync_changes": True,
                "entitlement_events": True,
                "sync_watermarks": False,
            }

            policies = (
                await conn.execute(
                    text(
                        "SELECT tablename, policyname, roles::text[] "
                        "FROM pg_policies "
                        "WHERE schemaname = 'public' "
                        "AND tablename IN ("
                        "'trips', 'trip_memberships', 'sync_changes', 'entitlement_events'"
                        ")"
                    )
                )
            ).all()
            policy_names = {(str(row[0]), str(row[1])) for row in policies}
            assert policy_names == {
                ("trips", "trips_owner_select"),
                ("trips", "trips_owner_insert"),
                ("trips", "trips_owner_update"),
                ("trip_memberships", "trip_memberships_self_select"),
                ("trip_memberships", "trip_memberships_owner_insert"),
                ("trip_memberships", "trip_memberships_owner_update"),
                ("sync_changes", "sync_changes_owner_select"),
                ("sync_changes", "sync_changes_owner_insert"),
                ("entitlement_events", "entitlement_events_self_select"),
                ("entitlement_events", "entitlement_events_self_insert"),
            }
            for _table, _name, roles in policies:
                assert roles == ["tp_app"]

            wm_row = (
                await conn.execute(
                    text(
                        "SELECT id, min_retained_xid::text, min_retained_seq "
                        "FROM public.sync_watermarks"
                    )
                )
            ).one()
            assert wm_row[0] == 1
            assert wm_row[1] == "0"
            assert wm_row[2] == 0
    finally:
        await mig_engine.dispose()

    app = create_app(
        load_app_settings(
            env_file=None,
            database_enabled=True,
            database_url=app_db_url,
        )
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        ready = await client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready"}


async def test_tp_app_rls_ownership_constraints_anti_self_grant_and_privilege_denials(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    await _cleanup_trips_and_sync_tables(migrator_db_url)
    clock = _MutableClock(datetime(2026, 12, 4, 10, 0, tzinfo=UTC))
    try:
        with _running_ec_jwks() as (jwks_server, ec_priv):
            settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience="authenticated",
                auth_algorithm=AuthAlgorithm.ES256,
                auth_jwks_url=jwks_server.jwks_url,
            )
            app = create_app(settings, clock=clock)
            alpha_token = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b2-rls-alpha",
                session_id="pg-b2-rls-s1",
                iat=clock.now(),
                exp=clock.now() + timedelta(hours=1),
            )
            bravo_token = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b2-rls-bravo",
                session_id="pg-b2-rls-s2",
                iat=clock.now(),
                exp=clock.now() + timedelta(hours=1),
            )

            trip_alpha_id = uuid4()
            trip_bravo_id = uuid4()
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                alpha_id, _ = await _bootstrap_user(
                    client,
                    token=alpha_token,
                    device_id="alpha-dev-1",
                    display_name="Alpha RLS",
                    preferred_currency="JPY",
                )
                bravo_id, _ = await _bootstrap_user(
                    client,
                    token=bravo_token,
                    device_id="bravo-dev-1",
                    display_name="Bravo RLS",
                    preferred_currency="EUR",
                )

                # Creating both trips proves INSERT INTO trips ... RETURNING passes cleanly
                # under tp_app RLS without 42501 or 42P17 recursion.
                r_create_a = await client.post(
                    "/api/v1/sync/commands",
                    json=_make_create_command(
                        entity_id=trip_alpha_id,
                        operation_id="op-rls-a-1",
                        created_at=clock.now(),
                        title="Alpha Secret Trip",
                    ),
                    headers={"Authorization": f"Bearer {alpha_token}"},
                )
                assert r_create_a.status_code == 201, r_create_a.text
                assert r_create_a.json()["server_trip"]["base_currency"] == "JPY"

                r_create_b = await client.post(
                    "/api/v1/sync/commands",
                    json=_make_create_command(
                        entity_id=trip_bravo_id,
                        operation_id="op-rls-b-1",
                        created_at=clock.now(),
                        title="Bravo Secret Trip",
                        device_id="bravo-dev-1",
                    ),
                    headers={"Authorization": f"Bearer {bravo_token}"},
                )
                assert r_create_b.status_code == 201, r_create_b.text

        # Direct tp_app DB boundary checks under Alpha's DbActorContext.
        app_engine = create_async_db_engine(
            app_db_url,
            pool_size=2,
            max_overflow=0,
            connect_timeout_seconds=3.0,
        )
        session_factory = create_session_factory(app_engine)
        alpha_ctx = DbActorContext(
            actor_id=f"acct:{alpha_id}",
            actor_type=ActorType.ACCOUNT,
            account_id=UUID(alpha_id),
        )
        bravo_scope = f"trip:{trip_bravo_id}"
        alpha_scope = f"trip:{trip_alpha_id}"
        try:
            # 1. Anti-self-grant: Alpha tries to insert a membership for Bravo's trip.
            with pytest.raises(IntegrityError):
                async with SqlAlchemyUnitOfWork(session_factory, actor_context=alpha_ctx) as uow:
                    await uow.session.execute(
                        text(
                            "INSERT INTO public.trip_memberships "
                            "(scope_id, account_id, trip_id, role, status) "
                            "VALUES (:scope_id, :account_id, :trip_id, 'OWNER', 'ACTIVE')"
                        ),
                        {
                            "scope_id": bravo_scope,
                            "account_id": alpha_id,
                            "trip_id": str(trip_bravo_id),
                        },
                    )
                    await uow.commit()

            # 2. Scope-mix attack: Alpha's trip_id paired with Bravo's scope_id -> FK failure.
            with pytest.raises(IntegrityError):
                async with SqlAlchemyUnitOfWork(session_factory, actor_context=alpha_ctx) as uow:
                    await uow.session.execute(
                        text(
                            "INSERT INTO public.trip_memberships "
                            "(scope_id, account_id, trip_id, role, status) "
                            "VALUES (:scope_id, :account_id, :trip_id, 'OWNER', 'ACTIVE')"
                        ),
                        {
                            "scope_id": bravo_scope,
                            "account_id": alpha_id,
                            "trip_id": str(trip_alpha_id),
                        },
                    )
                    await uow.commit()

            # 3. Foreign account insert into trip_memberships blocked by RLS (42501).
            with pytest.raises(ProgrammingError) as rls_exc:
                async with SqlAlchemyUnitOfWork(session_factory, actor_context=alpha_ctx) as uow:
                    await uow.session.execute(
                        text(
                            "INSERT INTO public.trip_memberships "
                            "(scope_id, account_id, trip_id, role, status) "
                            "VALUES (:scope_id, :account_id, :trip_id, 'OWNER', 'ACTIVE')"
                        ),
                        {
                            "scope_id": bravo_scope,
                            "account_id": bravo_id,
                            "trip_id": str(trip_bravo_id),
                        },
                    )
                    await uow.commit()
            assert isinstance(rls_exc.value.orig, psycopg.errors.InsufficientPrivilege)

            # 4. Forged entitlement event for Bravo's scope blocked by composite membership FK.
            with pytest.raises(IntegrityError):
                async with SqlAlchemyUnitOfWork(session_factory, actor_context=alpha_ctx) as uow:
                    await uow.session.execute(
                        text(
                            "INSERT INTO public.entitlement_events "
                            "(target_account_id, scope_id, scope_version, key_epoch, status) "
                            "VALUES (:acct, :scope, 1, 1, 'ACTIVE')"
                        ),
                        {"acct": alpha_id, "scope": bravo_scope},
                    )
                    await uow.commit()

            # 5. Alpha sees strictly 0 rows of Bravo's trips and sync_changes.
            async with SqlAlchemyUnitOfWork(session_factory, actor_context=alpha_ctx) as uow:
                bravo_trip_count = await uow.session.scalar(
                    text("SELECT count(*) FROM public.trips WHERE id = :tid"),
                    {"tid": str(trip_bravo_id)},
                )
                bravo_change_count = await uow.session.scalar(
                    text("SELECT count(*) FROM public.sync_changes WHERE scope_id = :scope"),
                    {"scope": bravo_scope},
                )
                assert bravo_trip_count == 0
                assert bravo_change_count == 0

            # 6. Terminal REVOKED membership RLS: once REVOKED, Alpha cannot self-reactivate
            # and loses visibility to trips + sync_changes, while entitlement_events still streams!
            async with SqlAlchemyUnitOfWork(session_factory, actor_context=alpha_ctx) as uow:
                revoked_rows = (
                    await uow.session.execute(
                        text(
                            "UPDATE public.trip_memberships "
                            "SET status = 'REVOKED', scope_version = scope_version + 1 "
                            "WHERE scope_id = :scope AND account_id = :acct "
                            "RETURNING status"
                        ),
                        {"scope": alpha_scope, "acct": alpha_id},
                    )
                ).all()
                assert len(revoked_rows) == 1
                assert revoked_rows[0][0] == "REVOKED"
                await uow.session.execute(
                    text(
                        "INSERT INTO public.entitlement_events "
                        "(target_account_id, scope_id, scope_version, key_epoch, status) "
                        "VALUES (:acct, :scope, 2, 1, 'REVOKED')"
                    ),
                    {"acct": alpha_id, "scope": alpha_scope},
                )
                await uow.commit()

            async with SqlAlchemyUnitOfWork(session_factory, actor_context=alpha_ctx) as uow:
                reactivated = (
                    await uow.session.execute(
                        text(
                            "UPDATE public.trip_memberships "
                            "SET status = 'ACTIVE' "
                            "WHERE scope_id = :scope AND account_id = :acct "
                            "RETURNING trip_id"
                        ),
                        {"scope": alpha_scope, "acct": alpha_id},
                    )
                ).all()
                assert reactivated == []

                visible_trip = await uow.session.scalar(
                    text("SELECT count(*) FROM public.trips WHERE id = :tid"),
                    {"tid": str(trip_alpha_id)},
                )
                visible_changes = await uow.session.scalar(
                    text("SELECT count(*) FROM public.sync_changes WHERE scope_id = :scope"),
                    {"scope": alpha_scope},
                )
                entitlement_statuses = list(
                    (
                        await uow.session.scalars(
                            text(
                                "SELECT status FROM public.entitlement_events "
                                "WHERE scope_id = :scope ORDER BY control_seq ASC"
                            ),
                            {"scope": alpha_scope},
                        )
                    ).all()
                )
                assert visible_trip == 0
                assert visible_changes == 0
                assert entitlement_statuses == ["ACTIVE", "REVOKED"]

            # 7. Least-privilege denials for tp_app across all 5 tables + DDL + SET ROLE.
            forbidden_statements = [
                "DELETE FROM public.trips",
                "DELETE FROM public.trip_memberships",
                "DELETE FROM public.sync_changes",
                "DELETE FROM public.entitlement_events",
                "DELETE FROM public.sync_watermarks",
                "UPDATE public.sync_changes SET entity_version = 99",
                "UPDATE public.entitlement_events SET status = 'ACTIVE'",
                "UPDATE public.sync_watermarks SET min_retained_seq = 99 WHERE id = 1",
                "INSERT INTO public.sync_watermarks (id, min_retained_xid, min_retained_seq) "
                "VALUES (2, '0'::xid8, 0)",
                "ALTER TABLE public.trips DISABLE ROW LEVEL SECURITY",
                "DROP POLICY trips_owner_select ON public.trips",
                "SET ROLE tp_migrator",
            ]
            for sql in forbidden_statements:
                with pytest.raises(ProgrammingError) as priv_exc:
                    async with SqlAlchemyUnitOfWork(
                        session_factory,
                        actor_context=alpha_ctx,
                    ) as uow:
                        await uow.session.execute(text(sql))
                        await uow.commit()
                assert isinstance(priv_exc.value.orig, psycopg.errors.InsufficientPrivilege), sql
        finally:
            await app_engine.dispose()

        # 8. DB CHECK constraint ck_trips_no_delete_while_active enforced even under tp_migrator.
        mig_engine = create_async_db_engine(
            migrator_db_url,
            pool_size=1,
            max_overflow=0,
            connect_timeout_seconds=3.0,
        )
        try:
            with pytest.raises(IntegrityError):
                async with mig_engine.begin() as conn:
                    await conn.execute(
                        text(
                            "UPDATE public.trips "
                            "SET status = 'ACTIVE', deleted_at = NOW() "
                            "WHERE id = :tid"
                        ),
                        {"tid": str(trip_bravo_id)},
                    )
        finally:
            await mig_engine.dispose()
    finally:
        await _cleanup_trips_and_sync_tables(migrator_db_url)


async def test_sync_commands_atomic_writes_idempotency_180d_conflicts_and_revoked_replay(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    await _cleanup_trips_and_sync_tables(migrator_db_url)
    base_time = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    clock = _MutableClock(base_time)
    try:
        with _running_ec_jwks() as (jwks_server, ec_priv):
            settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience="authenticated",
                auth_algorithm=AuthAlgorithm.ES256,
                auth_jwks_url=jwks_server.jwks_url,
            )
            app = create_app(settings, clock=clock)

            def _mint(subject: str, sid: str) -> str:
                return _sign_es256(
                    ec_priv,
                    issuer=jwks_server.issuer,
                    subject=subject,
                    session_id=sid,
                    iat=clock.now(),
                    exp=clock.now() + timedelta(hours=2),
                )

            alpha_tok = _mint("pg-b2-idem-alpha", "pg-b2-idem-s1")
            bravo_tok = _mint("pg-b2-idem-bravo", "pg-b2-idem-s2")
            trip_id = uuid4()
            trip_active_id = uuid4()
            create_cmd = _make_create_command(
                entity_id=trip_id,
                operation_id="op-idem-create-1",
                created_at=base_time,
                title="Secret Kyoto Plan",
                destination_summary="Kyoto, JP",
                notes="Private family vault note: passport-free sample",
            )

            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                alpha_id, _ = await _bootstrap_user(
                    client,
                    token=alpha_tok,
                    device_id="dev-alpha-1",
                    display_name="Alpha Idem",
                    preferred_currency="VND",
                )
                await _bootstrap_user(
                    client,
                    token=bravo_tok,
                    device_id="dev-bravo-1",
                    display_name="Bravo Idem",
                    preferred_currency="EUR",
                )

                # 1. Atomic trip.create (201) inheriting preferred_currency='VND'.
                r_create = await client.post(
                    "/api/v1/sync/commands",
                    json=create_cmd,
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_create.status_code == 201, r_create.text
                create_body = r_create.json()
                assert create_body["replayed"] is False
                assert create_body["version"] == 1
                assert create_body["server_trip"]["base_currency"] == "VND"

                # 2. Cross-account UUID collision -> opaque 409 VERSION_CONFLICT (zero snapshot).
                r_collision = await client.post(
                    "/api/v1/sync/commands",
                    json=_make_create_command(
                        entity_id=trip_id,
                        operation_id="op-bravo-collide-1",
                        created_at=clock.now(),
                        title="Bravo Collide",
                        device_id="dev-bravo-1",
                    ),
                    headers={"Authorization": f"Bearer {bravo_tok}"},
                )
                assert r_collision.status_code == 409
                assert r_collision.json()["code"] == "VERSION_CONFLICT"
                assert "server_snapshot" not in r_collision.json()
                assert "Secret Kyoto Plan" not in r_collision.text

                # 3. Change Alpha's preferred_currency, then advance 150 days and replay!
                r_patch_acct = await client.patch(
                    "/api/v1/account",
                    json={"expected_version": 1, "preferred_currency": "SGD"},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_patch_acct.status_code == 200

                clock.advance(timedelta(days=150))
                alpha_tok_day150 = _mint("pg-b2-idem-alpha", "pg-b2-idem-s1")
                r_replay = await client.post(
                    "/api/v1/sync/commands",
                    json=create_cmd,
                    headers={"Authorization": f"Bearer {alpha_tok_day150}"},
                )
                assert r_replay.status_code == 200, r_replay.text
                assert r_replay.json()["replayed"] is True
                assert r_replay.json()["change_seq"] == create_body["change_seq"]
                assert r_replay.json()["server_trip"]["base_currency"] == "VND"

                # 4. Same operation_id with modified payload -> 409 IDEMPOTENCY_MISMATCH.
                tampered_cmd = dict(create_cmd)
                tampered_cmd["payload"] = {**create_cmd["payload"], "title": "Mutated Title"}
                r_mismatch = await client.post(
                    "/api/v1/sync/commands",
                    json=tampered_cmd,
                    headers={"Authorization": f"Bearer {alpha_tok_day150}"},
                )
                assert r_mismatch.status_code == 409
                assert r_mismatch.json()["code"] == "IDEMPOTENCY_MISMATCH"

                # 5. Offline command older than 120d -> 409 EXPIRED (atomic rollback).
                r_expired = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-expired-121d",
                        "device_id": "dev-alpha-1",
                        "sync_protocol_version": 1,
                        "command_type": "trip.update",
                        "entity_id": str(trip_id),
                        "base_version": 1,
                        "client_created_at": (clock.now() - timedelta(days=121))
                        .isoformat()
                        .replace("+00:00", "Z"),
                        "payload": {"title": "Too Old"},
                    },
                    headers={"Authorization": f"Bearer {alpha_tok_day150}"},
                )
                assert r_expired.status_code == 409
                assert r_expired.json()["code"] == "SYNC_OPERATION_EXPIRED"

                # 6. Concurrent IN_PROGRESS idempotency record -> 409 + Retry-After: 1.
                in_flight_trip = uuid4()
                in_flight_op = "op-in-progress-1"
                in_flight_cmd = _make_create_command(
                    entity_id=in_flight_trip,
                    operation_id=in_flight_op,
                    created_at=clock.now(),
                    title="In Flight Trip",
                    destination_summary="Osaka",
                    notes="",
                )
                in_flight_fp = compute_command_fingerprint(
                    command_type="trip.create",
                    schema_version="1",
                    rule_set_version=CURRENCY_REGISTRY_VERSION,
                    payload={
                        "base_currency": None,
                        "base_version": 0,
                        "destination_summary": "Osaka",
                        "end_at_utc": None,
                        "end_timezone": None,
                        "entity_id": str(in_flight_trip),
                        "expected_travelers": 1,
                        "notes": "",
                        "start_at_utc": None,
                        "start_timezone": None,
                        "title": "In Flight Trip",
                    },
                )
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
                                "INSERT INTO public.idempotency_records ("
                                "id, actor_id, operation_id, command_type, schema_version, "
                                "rule_set_version, payload_hash, fingerprint_hash, device_id, "
                                "status, lock_token, lease_expires_at, created_at, updated_at, "
                                "expires_at, response_expires_at"
                                ") VALUES ("
                                ":id, :actor_id, :op_id, 'trip.create', '1', :rsv, :ph, :fh, "
                                "'dev-alpha-1', 'IN_PROGRESS', :lock_token, :lease_exp, "
                                ":now, :now, "
                                ":exp, :exp"
                                ")"
                            ),
                            {
                                "id": str(uuid4()),
                                "actor_id": f"acct:{alpha_id}",
                                "op_id": in_flight_op,
                                "rsv": CURRENCY_REGISTRY_VERSION,
                                "ph": in_flight_fp.payload_hash,
                                "fh": in_flight_fp.fingerprint_hash,
                                "lock_token": str(uuid4()),
                                "lease_exp": clock.now() + timedelta(seconds=60),
                                "now": clock.now(),
                                "exp": clock.now() + timedelta(days=180),
                            },
                        )
                finally:
                    await mig_engine.dispose()

                r_in_flight = await client.post(
                    "/api/v1/sync/commands",
                    json=in_flight_cmd,
                    headers={"Authorization": f"Bearer {alpha_tok_day150}"},
                )
                assert r_in_flight.status_code == 409
                assert r_in_flight.json()["code"] == "IDEMPOTENCY_IN_PROGRESS"
                assert r_in_flight.headers.get("retry-after") == "1"

                # 7. Update v1 -> v2, stale v1 -> 409 VERSION_CONFLICT, then delete v2 -> v3.
                r_upd = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-idem-update-1",
                        "device_id": "dev-alpha-1",
                        "sync_protocol_version": 1,
                        "command_type": "trip.update",
                        "entity_id": str(trip_id),
                        "base_version": 1,
                        "client_created_at": clock.now().isoformat().replace("+00:00", "Z"),
                        "payload": {"title": "Secret Kyoto Updated"},
                    },
                    headers={"Authorization": f"Bearer {alpha_tok_day150}"},
                )
                assert r_upd.status_code == 200
                assert r_upd.json()["version"] == 2

                r_stale = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-idem-stale-1",
                        "device_id": "dev-alpha-1",
                        "sync_protocol_version": 1,
                        "command_type": "trip.update",
                        "entity_id": str(trip_id),
                        "base_version": 1,
                        "client_created_at": clock.now().isoformat().replace("+00:00", "Z"),
                        "payload": {"title": "Stale Overwrite"},
                    },
                    headers={"Authorization": f"Bearer {alpha_tok_day150}"},
                )
                assert r_stale.status_code == 409
                assert r_stale.json()["code"] == "VERSION_CONFLICT"
                assert r_stale.json()["server_version"] == 2
                assert r_stale.json()["server_snapshot"]["title"] == "Secret Kyoto Updated"

                # 8. BR-ST07: ACTIVE trip cannot be deleted.
                r_act_create = await client.post(
                    "/api/v1/sync/commands",
                    json=_make_create_command(
                        entity_id=trip_active_id,
                        operation_id="op-active-create-1",
                        created_at=clock.now(),
                        title="Ongoing Roadtrip",
                    ),
                    headers={"Authorization": f"Bearer {alpha_tok_day150}"},
                )
                assert r_act_create.status_code == 201
                mig_engine = create_async_db_engine(
                    migrator_db_url,
                    pool_size=1,
                    max_overflow=0,
                    connect_timeout_seconds=3.0,
                )
                try:
                    async with mig_engine.begin() as conn:
                        await conn.execute(
                            text("UPDATE public.trips SET status = 'ACTIVE' WHERE id = :tid"),
                            {"tid": str(trip_active_id)},
                        )
                finally:
                    await mig_engine.dispose()

                r_del_active = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-active-del-1",
                        "device_id": "dev-alpha-1",
                        "sync_protocol_version": 1,
                        "command_type": "trip.delete",
                        "entity_id": str(trip_active_id),
                        "base_version": 1,
                        "client_created_at": clock.now().isoformat().replace("+00:00", "Z"),
                        "payload": {},
                    },
                    headers={"Authorization": f"Bearer {alpha_tok_day150}"},
                )
                assert r_del_active.status_code == 409
                assert r_del_active.json()["code"] == "VERSION_CONFLICT"

                # Soft-delete trip_id (EXPLORING -> tombstone v3).
                r_del = await client.post(
                    "/api/v1/sync/commands",
                    json={
                        "operation_id": "op-idem-del-1",
                        "device_id": "dev-alpha-1",
                        "sync_protocol_version": 1,
                        "command_type": "trip.delete",
                        "entity_id": str(trip_id),
                        "base_version": 2,
                        "client_created_at": clock.now().isoformat().replace("+00:00", "Z"),
                        "payload": {},
                    },
                    headers={"Authorization": f"Bearer {alpha_tok_day150}"},
                )
                assert r_del.status_code == 200
                assert r_del.json()["version"] == 3
                assert r_del.json()["deleted_at"] is not None

                # GET /trips excludes tombstoned trip; GET /trips/{id} returns 404.
                r_list = await client.get(
                    "/api/v1/trips",
                    headers={"Authorization": f"Bearer {alpha_tok_day150}"},
                )
                assert r_list.status_code == 200
                assert [item["id"] for item in r_list.json()["items"]] == [str(trip_active_id)]

                r_get_deleted = await client.get(
                    f"/api/v1/trips/{trip_id}",
                    headers={"Authorization": f"Bearer {alpha_tok_day150}"},
                )
                assert r_get_deleted.status_code == 404

                # 9. Revoked membership blocks idempotent replay BEFORE returning cached ACK!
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
                                "UPDATE public.trip_memberships SET status = 'REVOKED' "
                                "WHERE trip_id = :tid"
                            ),
                            {"tid": str(trip_id)},
                        )
                finally:
                    await mig_engine.dispose()

                r_revoked_replay = await client.post(
                    "/api/v1/sync/commands",
                    json=create_cmd,
                    headers={"Authorization": f"Bearer {alpha_tok_day150}"},
                )
                assert r_revoked_replay.status_code == 403
                assert r_revoked_replay.json()["code"] == "FORBIDDEN"

                # Revoked session blocks replay with 401 SESSION_REVOKED.
                r_logout = await client.post(
                    "/api/v1/account/sessions/current/revoke",
                    headers={"Authorization": f"Bearer {alpha_tok_day150}"},
                )
                assert r_logout.status_code == 200
                r_revoked_sess_replay = await client.post(
                    "/api/v1/sync/commands",
                    json=create_cmd,
                    headers={"Authorization": f"Bearer {alpha_tok_day150}"},
                )
                assert r_revoked_sess_replay.status_code == 401
                assert r_revoked_sess_replay.json()["code"] == "SESSION_REVOKED"

        # 10. Inspect PostgreSQL persistence: 180d retention, zero PII, zero leaked rolled-back ops.
        mig_engine = create_async_db_engine(
            migrator_db_url,
            pool_size=1,
            max_overflow=0,
            connect_timeout_seconds=3.0,
        )
        try:
            async with mig_engine.connect() as conn:
                idem_rows = (
                    await conn.execute(
                        select(
                            IdempotencyRecordModel.operation_id,
                            IdempotencyRecordModel.status,
                            IdempotencyRecordModel.created_at,
                            IdempotencyRecordModel.response_expires_at,
                            IdempotencyRecordModel.response_payload,
                        )
                    )
                ).all()
                idem_by_op = {row[0]: row for row in idem_rows}
                assert "op-idem-create-1" in idem_by_op
                assert "op-expired-121d" not in idem_by_op
                assert "op-idem-stale-1" not in idem_by_op
                assert "op-active-del-1" not in idem_by_op
                assert "op-bravo-collide-1" not in idem_by_op

                create_idem = idem_by_op["op-idem-create-1"]
                assert create_idem[1] == "COMPLETED"
                assert create_idem[3] is not None
                assert create_idem[3] >= create_idem[2] + timedelta(days=180)
                idem_json = json.dumps(create_idem[4])
                assert "Secret Kyoto" not in idem_json
                assert "Private family vault" not in idem_json

                audit_rows = (
                    await conn.execute(
                        select(AuditEventModel.action, AuditEventModel.metadata_json)
                    )
                ).all()
                actions = {row[0] for row in audit_rows}
                assert {"TRIP_CREATED", "TRIP_UPDATED", "TRIP_DELETED"}.issubset(actions)
                for _action, metadata in audit_rows:
                    meta_text = json.dumps(metadata)
                    assert "Secret Kyoto" not in meta_text
                    assert "Private family vault" not in meta_text

                change_ops = list(
                    (await conn.scalars(select(SyncChangeModel.origin_operation_id))).all()
                )
                assert "op-expired-121d" not in change_ops
                assert "op-idem-stale-1" not in change_ops
                assert "op-active-del-1" not in change_ops
        finally:
            await mig_engine.dispose()
    finally:
        await _cleanup_trips_and_sync_tables(migrator_db_url)


async def test_xid8_reversed_commits_compaction_410_snapshot_jcs_and_single_pool_rls(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    await _cleanup_trips_and_sync_tables(migrator_db_url)
    clock = _MutableClock(datetime(2026, 12, 4, 10, 0, tzinfo=UTC))
    try:
        with _running_ec_jwks() as (jwks_server, ec_priv):
            settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                db_pool_size=1,
                db_max_overflow=0,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience="authenticated",
                auth_algorithm=AuthAlgorithm.ES256,
                auth_jwks_url=jwks_server.jwks_url,
            )
            app = create_app(settings, clock=clock)
            alpha_tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b2-xid-alpha",
                session_id="pg-b2-xid-s1",
                iat=clock.now(),
                exp=clock.now() + timedelta(hours=2),
            )
            bravo_tok = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-b2-xid-bravo",
                session_id="pg-b2-xid-s2",
                iat=clock.now(),
                exp=clock.now() + timedelta(hours=2),
            )

            trip_a1 = uuid4()
            trip_a2 = uuid4()
            trip_b1 = uuid4()

            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                alpha_id, _ = await _bootstrap_user(
                    client,
                    token=alpha_tok,
                    device_id="alpha-xid-dev",
                    display_name="Alpha XID",
                )
                await _bootstrap_user(
                    client,
                    token=bravo_tok,
                    device_id="bravo-xid-dev",
                    display_name="Bravo XID",
                )

                # Seed initial trips A1 and B1.
                assert (
                    await client.post(
                        "/api/v1/sync/commands",
                        json=_make_create_command(
                            entity_id=trip_a1,
                            operation_id="op-xid-a1",
                            created_at=clock.now(),
                            title="Alpha Trip One",
                        ),
                        headers={"Authorization": f"Bearer {alpha_tok}"},
                    )
                ).status_code == 201
                assert (
                    await client.post(
                        "/api/v1/sync/commands",
                        json=_make_create_command(
                            entity_id=trip_b1,
                            operation_id="op-xid-b1",
                            created_at=clock.now(),
                            title="Bravo Trip One",
                            device_id="bravo-xid-dev",
                        ),
                        headers={"Authorization": f"Bearer {bravo_tok}"},
                    )
                ).status_code == 201

                r_init_feed = await client.get(
                    "/api/v1/sync/changes",
                    params={"cursor": "0:0", "control_cursor": "0:0"},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_init_feed.status_code == 200
                cursor_after_a1 = r_init_feed.json()["next_cursor"]
                assert len(r_init_feed.json()["changes"]) == 1
                assert r_init_feed.json()["changes"][0]["entity_id"] == str(trip_a1)

                # 1. Reversed concurrent commits (xid1 < xid2, Tx2 commits BEFORE Tx1).
                # Open separate tp_app connection for Tx1 and hold it uncommitted.
                tx1_engine = create_async_db_engine(
                    app_db_url,
                    pool_size=1,
                    max_overflow=0,
                    connect_timeout_seconds=3.0,
                )
                tx1_session_factory = create_session_factory(tx1_engine)
                alpha_ctx = DbActorContext(
                    actor_id=f"acct:{alpha_id}",
                    actor_type=ActorType.ACCOUNT,
                    account_id=UUID(alpha_id),
                )
                try:
                    async with SqlAlchemyUnitOfWork(
                        tx1_session_factory,
                        actor_context=alpha_ctx,
                    ) as tx1_uow:
                        tx1_row = (
                            await tx1_uow.session.execute(
                                text(
                                    "INSERT INTO public.sync_changes ("
                                    "scope_id, entity_type, entity_id, change_type, "
                                    "entity_version, origin_operation_id, payload_json"
                                    ") VALUES ("
                                    ":scope_id, 'trip', :entity_id, 'UPSERT', 2, "
                                    "'op-tx1-older-xid', CAST(:payload AS jsonb)"
                                    ") RETURNING commit_xid::text, change_seq"
                                ),
                                {
                                    "scope_id": f"trip:{trip_a1}",
                                    "entity_id": str(trip_a1),
                                    "payload": json.dumps({"id": str(trip_a1), "version": 2}),
                                },
                            )
                        ).one()
                        tx1_xid = int(tx1_row[0])

                        # Tx2 starts AFTER Tx1 and commits FIRST via HTTP!
                        r_tx2 = await client.post(
                            "/api/v1/sync/commands",
                            json=_make_create_command(
                                entity_id=trip_a2,
                                operation_id="op-tx2-newer-xid",
                                created_at=clock.now(),
                                title="Alpha Trip Two",
                            ),
                            headers={"Authorization": f"Bearer {alpha_tok}"},
                        )
                        assert r_tx2.status_code == 201

                        # While Tx1 is STILL open, pg_snapshot_xmin == tx1_xid, so Tx2 MUST NOT
                        # be returned yet (preventing cursor from skipping Tx1).
                        r_held = await client.get(
                            "/api/v1/sync/changes",
                            params={"cursor": cursor_after_a1},
                            headers={"Authorization": f"Bearer {alpha_tok}"},
                        )
                        assert r_held.status_code == 200
                        assert r_held.json()["changes"] == []
                        assert r_held.json()["next_cursor"] == cursor_after_a1

                        # Now commit Tx1!
                        await tx1_uow.commit()
                finally:
                    await tx1_engine.dispose()

                # After Tx1 commits, BOTH Tx1 and Tx2 are visible in (commit_xid, seq) order.
                r_released = await client.get(
                    "/api/v1/sync/changes",
                    params={"cursor": cursor_after_a1},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_released.status_code == 200
                released_changes = r_released.json()["changes"]
                assert [c["origin_operation_id"] for c in released_changes] == [
                    "op-tx1-older-xid",
                    "op-tx2-newer-xid",
                ]
                tx1_cursor_xid = int(released_changes[0]["cursor"].split(":")[0])
                tx2_cursor_xid = int(released_changes[1]["cursor"].split(":")[0])
                assert tx1_cursor_xid == tx1_xid
                assert tx1_cursor_xid < tx2_cursor_xid

                # 2. Update + delete A2 -> paginated catch-up (limit=1) never resurrects tombstone.
                assert (
                    await client.post(
                        "/api/v1/sync/commands",
                        json={
                            "operation_id": "op-xid-a2-upd",
                            "device_id": "alpha-xid-dev",
                            "sync_protocol_version": 1,
                            "command_type": "trip.update",
                            "entity_id": str(trip_a2),
                            "base_version": 1,
                            "client_created_at": clock.now().isoformat().replace("+00:00", "Z"),
                            "payload": {"title": "Alpha Trip Two v2"},
                        },
                        headers={"Authorization": f"Bearer {alpha_tok}"},
                    )
                ).status_code == 200
                assert (
                    await client.post(
                        "/api/v1/sync/commands",
                        json={
                            "operation_id": "op-xid-a2-del",
                            "device_id": "alpha-xid-dev",
                            "sync_protocol_version": 1,
                            "command_type": "trip.delete",
                            "entity_id": str(trip_a2),
                            "base_version": 2,
                            "client_created_at": clock.now().isoformat().replace("+00:00", "Z"),
                            "payload": {},
                        },
                        headers={"Authorization": f"Bearer {alpha_tok}"},
                    )
                ).status_code == 200

                cursor = "0:0"
                collected_changes: list[dict[str, Any]] = []
                for _ in range(20):
                    r_page = await client.get(
                        "/api/v1/sync/changes",
                        params={"cursor": cursor, "limit": 1},
                        headers={"Authorization": f"Bearer {alpha_tok}"},
                    )
                    assert r_page.status_code == 200
                    body = r_page.json()
                    collected_changes.extend(body["changes"])
                    cursor = body["next_cursor"]
                    if not body["has_more"]:
                        break
                assert all(c["entity_id"] != str(trip_b1) for c in collected_changes)
                a2_events = [c for c in collected_changes if c["entity_id"] == str(trip_a2)]
                assert [(e["change_type"], e["entity_version"]) for e in a2_events] == [
                    ("UPSERT", 1),
                    ("UPSERT", 2),
                    ("TOMBSTONE", 3),
                ]

                # 3. Compaction -> 410 SYNC_CURSOR_EXPIRED with attached entitlement_events ->
                # consistent REPEATABLE READ snapshot with RFC 8785 JCS SHA-256 verification.
                latest_xid_str, latest_seq_str = cursor.split(":")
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
                                "UPDATE public.sync_watermarks "
                                "SET min_retained_xid = CAST(:xid AS xid8), "
                                "min_retained_seq = :seq, updated_at = NOW() "
                                "WHERE id = 1"
                            ),
                            {"xid": latest_xid_str, "seq": int(latest_seq_str)},
                        )
                finally:
                    await mig_engine.dispose()

                r_410 = await client.get(
                    "/api/v1/sync/changes",
                    params={"cursor": "0:0", "control_cursor": "0:0"},
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_410.status_code == 410
                body_410 = r_410.json()
                assert body_410["code"] == "SYNC_CURSOR_EXPIRED"
                assert body_410["resync_required"] is True
                assert body_410["min_retained_cursor"] == cursor
                assert body_410["next_control_cursor"] != "0:0"
                ent_scopes = {ev["scope_id"] for ev in body_410["entitlement_events"]}
                assert ent_scopes == {f"trip:{trip_a1}", f"trip:{trip_a2}"}
                assert f"trip:{trip_b1}" not in ent_scopes

                r_snap = await client.get(
                    "/api/v1/sync/snapshot",
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_snap.status_code == 200
                snap = r_snap.json()
                assert [item["id"] for item in snap["items"]] == [str(trip_a1)]
                assert [t["id"] for t in snap["tombstones"]] == [str(trip_a2)]
                assert snap["tombstones"][0]["version"] == 3
                assert {s["scope_id"] for s in snap["authorized_scopes"]} == {
                    f"trip:{trip_a1}",
                    f"trip:{trip_a2}",
                }
                expected_sha = compute_snapshot_checksum(
                    snapshot_cursor=snap["snapshot_cursor"],
                    authorized_scopes=snap["authorized_scopes"],
                    items=snap["items"],
                    tombstones=snap["tombstones"],
                )
                assert snap["checksum_sha256"] == expected_sha

                # Follow-up incremental poll from snapshot_cursor succeeds (no 410 loop).
                r_post_snap = await client.get(
                    "/api/v1/sync/changes",
                    params={
                        "cursor": snap["snapshot_cursor"],
                        "control_cursor": snap["latest_control_cursor"],
                    },
                    headers={"Authorization": f"Bearer {alpha_tok}"},
                )
                assert r_post_snap.status_code == 200
                assert r_post_snap.json()["changes"] == []

                # 4. 18-task concurrent RLS isolation over single pooled connection (pool_size=1).
                async def _probe(idx: int) -> tuple[int, set[str]]:
                    tok = alpha_tok if idx % 2 == 0 else bravo_tok
                    if idx % 3 == 0:
                        resp = await client.get(
                            "/api/v1/trips",
                            headers={"Authorization": f"Bearer {tok}"},
                        )
                        assert resp.status_code == 200
                        return idx, {item["id"] for item in resp.json()["items"]}
                    if idx % 3 == 1:
                        resp = await client.get(
                            "/api/v1/sync/snapshot",
                            headers={"Authorization": f"Bearer {tok}"},
                        )
                        assert resp.status_code == 200
                        return idx, {item["id"] for item in resp.json()["items"]}
                    resp = await client.get(
                        "/api/v1/sync/changes",
                        params={"cursor": snap["snapshot_cursor"]},
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                    assert resp.status_code == 200
                    return idx, {c["entity_id"] for c in resp.json()["changes"]}

                probe_results = await asyncio.gather(*[_probe(i) for i in range(18)])
                for idx, seen_ids in probe_results:
                    if idx % 3 == 2:
                        assert seen_ids == set()
                    elif idx % 2 == 0:
                        assert seen_ids == {str(trip_a1)}
                    else:
                        assert seen_ids == {str(trip_b1)}
    finally:
        await _cleanup_trips_and_sync_tables(migrator_db_url)
