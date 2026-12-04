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
from uuid import uuid4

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
from travel_partner.core.auth import (
    Principal,
    derive_external_identity_hash,
    derive_external_session_hash,
)
from travel_partner.core.clock import FixedClock
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.models import AuditEventModel
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration

BACKEND_ROOT = Path(__file__).resolve().parents[2]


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
    pub.update({"kid": "pg-ec-1", "use": "sig", "alg": "ES256"})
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
        headers={"kid": "pg-ec-1"},
    )


async def _cleanup_accounts_tables(migrator_db_url: str) -> None:
    mig_engine = create_async_db_engine(
        migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    try:
        async with mig_engine.begin() as conn:
            await conn.execute(text("DELETE FROM public.account_sessions"))
            await conn.execute(text("DELETE FROM public.accounts"))
            await conn.execute(text("DELETE FROM public.audit_events"))
    finally:
        await mig_engine.dispose()


async def test_migration_0003_2x_reversibility_ownership_rls_and_readiness(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    # 2x idempotent upgrade -> downgrade 20261025_0002 -> upgrade head.
    for _ in range(2):
        down = _run_alembic(migrator_db_url, "downgrade", "20261025_0002")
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
                        "AND tablename IN ('accounts', 'account_sessions')"
                    )
                )
            ).all()
            owners: dict[str, str] = {str(row[0]): str(row[1]) for row in owner_rows}
            assert owners == {"accounts": "tp_migrator", "account_sessions": "tp_migrator"}

            rls_rows = (
                await conn.execute(
                    text(
                        "SELECT c.relname, c.relrowsecurity FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' "
                        "AND c.relname IN ('accounts', 'account_sessions')"
                    )
                )
            ).all()
            rls_flags: dict[str, bool] = {str(row[0]): bool(row[1]) for row in rls_rows}
            assert rls_flags == {"accounts": True, "account_sessions": True}

            policies = (
                await conn.execute(
                    text(
                        "SELECT tablename, policyname, roles::text[] "
                        "FROM pg_policies "
                        "WHERE schemaname = 'public' "
                        "AND tablename IN ('accounts', 'account_sessions')"
                    )
                )
            ).all()
            policy_names = {(row[0], row[1]) for row in policies}
            assert policy_names == {
                ("accounts", "accounts_self_select"),
                ("accounts", "accounts_self_insert"),
                ("accounts", "accounts_self_update"),
                ("account_sessions", "account_sessions_self_select"),
                ("account_sessions", "account_sessions_self_insert"),
                ("account_sessions", "account_sessions_self_update"),
            }
            for _table, _name, roles in policies:
                assert roles == ["tp_app"]
    finally:
        await mig_engine.dispose()

    # /health/ready must pass 200 OK against migrated 20261204_0003 schema_manifest.json.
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


async def test_tp_app_rls_isolation_terminal_revoked_update_and_privilege_denials(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    await _cleanup_accounts_tables(migrator_db_url)
    now = datetime(2026, 12, 4, 11, 0, 0, tzinfo=UTC)
    issuer = "https://auth.pg-test.example/auth/v1"
    acct_a_id = uuid4()
    acct_b_id = uuid4()
    ext_a = derive_external_identity_hash(issuer, "pg-alpha")
    ext_b = derive_external_identity_hash(issuer, "pg-bravo")
    sess_a_id = uuid4()
    sess_b_id = uuid4()
    sid_a = derive_external_session_hash(issuer, "pg-sess-a")
    sid_b = derive_external_session_hash(issuer, "pg-sess-b")

    mig_engine = create_async_db_engine(
        migrator_db_url,
        pool_size=1,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    app_engine = create_async_db_engine(
        app_db_url,
        pool_size=2,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    session_factory = create_session_factory(app_engine)

    try:
        # Seed two accounts + one REVOKED session (A) and one ACTIVE session (B) via tp_migrator.
        async with mig_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO public.accounts "
                    "(id, issuer, external_subject, external_identity_hash, display_name, "
                    "preferred_locale, preferred_currency, home_timezone, status, "
                    "session_epoch, version, created_at, updated_at) "
                    "VALUES "
                    "(:id_a, :iss, 'pg-alpha', :ext_a, 'Alpha', 'en', 'USD', 'UTC', 'ACTIVE', "
                    "1, 1, :now, :now), "
                    "(:id_b, :iss, 'pg-bravo', :ext_b, 'Bravo', 'en', 'EUR', 'UTC', 'ACTIVE', "
                    "1, 1, :now, :now)"
                ),
                {
                    "id_a": acct_a_id,
                    "id_b": acct_b_id,
                    "iss": issuer,
                    "ext_a": ext_a,
                    "ext_b": ext_b,
                    "now": now,
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO public.account_sessions "
                    "(id, account_id, external_session_id_hash, device_id, device_label, "
                    "status, last_seen_at, revoked_at, created_at, updated_at) "
                    "VALUES "
                    "(:sa, :id_a, :sid_a, 'dev-a', 'Phone A', 'REVOKED', :now, :now, :now, :now), "
                    "(:sb, :id_b, :sid_b, 'dev-b', 'Phone B', 'ACTIVE', :now, NULL, :now, :now)"
                ),
                {
                    "sa": sess_a_id,
                    "sb": sess_b_id,
                    "id_a": acct_a_id,
                    "id_b": acct_b_id,
                    "sid_a": sid_a,
                    "sid_b": sid_b,
                    "now": now,
                },
            )

        # 1. Unscoped tp_app connection MUST see 0 rows in both tables (fail-closed RLS).
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            assert await uow.session.scalar(text("SELECT count(*) FROM public.accounts")) == 0
            assert (
                await uow.session.scalar(text("SELECT count(*) FROM public.account_sessions")) == 0
            )

        # 2. Account A sees strictly Account A + Session A, never Account B + Session B.
        principal_a = Principal(
            issuer=issuer,
            subject="pg-alpha",
            internal_account_id=str(acct_a_id),
        )
        ctx_a = DbActorContext.from_principal(principal_a)
        async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_a) as uow:
            acct_ids = (await uow.session.scalars(text("SELECT id FROM public.accounts"))).all()
            sess_ids = (
                await uow.session.scalars(text("SELECT id FROM public.account_sessions"))
            ).all()
            assert acct_ids == [acct_a_id]
            assert sess_ids == [sess_a_id]

            # Cross-account UPDATE affects 0 rows under RLS.
            cross_upd = (
                await uow.session.scalars(
                    text(
                        "UPDATE public.accounts SET display_name = 'Pwned' "
                        "WHERE id = :id_b RETURNING id"
                    ),
                    {"id_b": acct_b_id},
                )
            ).all()
            assert cross_upd == []

            # Terminal REVOKED UPDATE RLS: self-reactivation REVOKED -> ACTIVE affects 0 rows!
            reactivate = (
                await uow.session.scalars(
                    text(
                        "UPDATE public.account_sessions "
                        "SET status = 'ACTIVE', revoked_at = NULL "
                        "WHERE id = :sa RETURNING id"
                    ),
                    {"sa": sess_a_id},
                )
            ).all()
            assert reactivate == []

            # Forging a session row for Account B violates account_sessions_self_insert RLS (42501).
            with pytest.raises(ProgrammingError) as insert_err:
                await uow.session.execute(
                    text(
                        "INSERT INTO public.account_sessions "
                        "(id, account_id, external_session_id_hash, device_id, device_label, "
                        "status, last_seen_at, created_at, updated_at) "
                        "VALUES (:id, :id_b, :sid, 'evil', 'Evil', 'ACTIVE', :now, :now, :now)"
                    ),
                    {
                        "id": uuid4(),
                        "id_b": acct_b_id,
                        "sid": derive_external_session_hash(issuer, "forged-sid"),
                        "now": now,
                    },
                )
            assert isinstance(insert_err.value.orig, psycopg.errors.InsufficientPrivilege)

        # 3. tp_app least-privilege denials (DELETE, DISABLE RLS, DROP POLICY, SET ROLE).
        for forbidden_sql in (
            "DELETE FROM public.accounts",
            "DELETE FROM public.account_sessions",
            "ALTER TABLE public.accounts DISABLE ROW LEVEL SECURITY",
            "DROP POLICY accounts_self_select ON public.accounts",
            "SET ROLE tp_migrator",
        ):
            with pytest.raises(ProgrammingError) as priv_err:
                async with SqlAlchemyUnitOfWork(session_factory, actor_context=ctx_a) as uow:
                    await uow.session.execute(text(forbidden_sql))
            assert isinstance(priv_err.value.orig, psycopg.errors.InsufficientPrivilege)

        # 4. DB CHECK constraints reject invalid currency / bad sid hash format even as tp_migrator.
        with pytest.raises(IntegrityError):
            async with mig_engine.begin() as conn:
                await conn.execute(
                    text("UPDATE public.accounts SET preferred_currency = 'usd' WHERE id = :id_a"),
                    {"id_a": acct_a_id},
                )
        with pytest.raises(IntegrityError):
            async with mig_engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO public.account_sessions "
                        "(id, account_id, external_session_id_hash, device_id, device_label, "
                        "status, last_seen_at, created_at, updated_at) "
                        "VALUES (:id, :id_a, 'raw-unhashed-sid', 'd', 'L', "
                        "'ACTIVE', :now, :now, :now)"
                    ),
                    {"id": uuid4(), "id_a": acct_a_id, "now": now},
                )
    finally:
        await app_engine.dispose()
        await mig_engine.dispose()
        await _cleanup_accounts_tables(migrator_db_url)


async def test_live_postgres_api_concurrent_bootstrap_and_18_task_single_pool_rls(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    await _cleanup_accounts_tables(migrator_db_url)
    now = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)

    try:
        with _running_ec_jwks() as (jwks_server, ec_priv):
            settings = load_app_settings(
                env_file=None,
                database_enabled=True,
                database_url=app_db_url,
                # pool_size=1 + max_overflow=0 proves zero GUC bleed across pooled connection reuse!
                db_pool_size=1,
                db_max_overflow=0,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks_server.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
            )
            app = create_app(settings, clock=clock)

            alpha_s1 = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-live-alpha",
                session_id="pg-live-s1",
                iat=now,
                exp=now + timedelta(hours=1),
            )
            alpha_s2 = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-live-alpha",
                session_id="pg-live-s2",
                iat=now,
                exp=now + timedelta(hours=1),
            )
            bravo_s3 = _sign_es256(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="pg-live-bravo",
                session_id="pg-live-s3",
                iat=now,
                exp=now + timedelta(hours=1),
            )

            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                # 1. Concurrent first-login bootstrap race: 8 parallel requests -> 1 created!
                race_responses = await asyncio.gather(
                    *[
                        client.post(
                            "/api/v1/account/bootstrap",
                            json={
                                "device_id": "race-phone",
                                "device_label": "Redmi Race",
                                "display_name": "Alpha Live",
                                "preferred_currency": "VND",
                                "home_timezone": "Asia/Ho_Chi_Minh",
                            },
                            headers={"Authorization": f"Bearer {alpha_s1}"},
                        )
                        for _ in range(8)
                    ]
                )
                assert all(r.status_code in {200, 201} for r in race_responses)
                created_flags = [r.json()["created"] for r in race_responses]
                assert created_flags.count(True) == 1
                alpha_ids = {r.json()["account_id"] for r in race_responses}
                s1_ids = {r.json()["current_session_id"] for r in race_responses}
                assert len(alpha_ids) == 1
                assert len(s1_ids) == 1
                alpha_account_id = next(iter(alpha_ids))

                # Bootstrap Alpha S2 and Bravo S3.
                r_s2 = await client.post(
                    "/api/v1/account/bootstrap",
                    json={"device_id": "alpha-tablet", "device_label": "Alpha Tablet"},
                    headers={"Authorization": f"Bearer {alpha_s2}"},
                )
                assert r_s2.status_code == 200
                s2_id = r_s2.json()["current_session_id"]

                r_bravo = await client.post(
                    "/api/v1/account/bootstrap",
                    json={
                        "device_id": "bravo-phone",
                        "device_label": "Bravo Phone",
                        "display_name": "Bravo Live",
                        "preferred_currency": "EUR",
                        "home_timezone": "Europe/London",
                    },
                    headers={"Authorization": f"Bearer {bravo_s3}"},
                )
                assert r_bravo.status_code == 201
                bravo_account_id = r_bravo.json()["account_id"]
                assert bravo_account_id != alpha_account_id

                # 2. 18-task concurrent RLS isolation over single pooled connection (pool_size=1).
                async def _read_profile(tok: str) -> tuple[int, str, str]:
                    resp = await client.get(
                        "/api/v1/account",
                        headers={"Authorization": f"Bearer {tok}"},
                    )
                    data = resp.json()
                    return resp.status_code, data["account_id"], data["display_name"]

                tasks = [_read_profile(alpha_s1 if i % 2 == 0 else bravo_s3) for i in range(18)]
                results = await asyncio.gather(*tasks)
                for idx, (code, acct_id, name) in enumerate(results):
                    assert code == 200
                    if idx % 2 == 0:
                        assert acct_id == alpha_account_id
                        assert name == "Alpha Live"
                    else:
                        assert acct_id == bravo_account_id
                        assert name == "Bravo Live"

                # 3. PATCH /account + 409 VERSION_CONFLICT against real PostgreSQL FOR UPDATE.
                r_patch = await client.patch(
                    "/api/v1/account",
                    json={
                        "expected_version": 1,
                        "display_name": "Alpha Live v2",
                        "preferred_currency": "SGD",
                    },
                    headers={"Authorization": f"Bearer {alpha_s1}"},
                )
                assert r_patch.status_code == 200
                assert r_patch.json()["version"] == 2

                r_stale = await client.patch(
                    "/api/v1/account",
                    json={"expected_version": 1, "preferred_currency": "USD"},
                    headers={"Authorization": f"Bearer {alpha_s1}"},
                )
                assert r_stale.status_code == 409
                assert r_stale.json()["server_version"] == 2
                assert r_stale.json()["server_snapshot"]["preferred_currency"] == "SGD"

                # 4. Per-device revoke S2 + expired session-status + global revoke-all race.
                expired_s2 = _sign_es256(
                    ec_priv,
                    issuer=jwks_server.issuer,
                    subject="pg-live-alpha",
                    session_id="pg-live-s2",
                    iat=now - timedelta(hours=2),
                    exp=now - timedelta(hours=1),
                )
                r_status_ok = await client.post(
                    "/api/v1/account/session-status",
                    headers={"Authorization": f"Bearer {expired_s2}"},
                )
                assert r_status_ok.status_code == 200
                assert r_status_ok.json() == {"session_status": "EXPIRED_NOT_REVOKED"}

                r_rev_s2 = await client.post(
                    f"/api/v1/account/sessions/{s2_id}/revoke",
                    headers={"Authorization": f"Bearer {alpha_s1}"},
                )
                assert r_rev_s2.status_code == 200

                # S2 spoofed bootstrap + expired session-status fail closed SESSION_REVOKED.
                r_s2_spoof = await client.post(
                    "/api/v1/account/bootstrap",
                    json={"device_id": "race-phone", "device_label": "Redmi Race"},
                    headers={"Authorization": f"Bearer {alpha_s2}"},
                )
                assert r_s2_spoof.status_code == 401
                assert r_s2_spoof.json()["code"] == "SESSION_REVOKED"

                r_status_rev = await client.post(
                    "/api/v1/account/session-status",
                    headers={"Authorization": f"Bearer {expired_s2}"},
                )
                assert r_status_rev.status_code == 401
                assert r_status_rev.json()["code"] == "SESSION_REVOKED"

                # Global revoke-all + same-second race.
                r_rev_all = await client.post(
                    "/api/v1/account/sessions/revoke-all",
                    headers={"Authorization": f"Bearer {alpha_s1}"},
                )
                assert r_rev_all.status_code == 200
                assert r_rev_all.json()["session_epoch"] == 2

                same_second_new_sid = _sign_es256(
                    ec_priv,
                    issuer=jwks_server.issuer,
                    subject="pg-live-alpha",
                    session_id="pg-live-same-sec",
                    iat=now,
                    exp=now + timedelta(hours=1),
                )
                r_same_sec = await client.post(
                    "/api/v1/account/bootstrap",
                    json={"device_id": "same-sec", "device_label": "Same Sec"},
                    headers={"Authorization": f"Bearer {same_second_new_sid}"},
                )
                assert r_same_sec.status_code == 401
                assert r_same_sec.json()["code"] == "SESSION_REVOKED"

                # Bravo revokes own current session (LOGOUT).
                r_bravo_logout = await client.post(
                    "/api/v1/account/sessions/current/revoke",
                    headers={"Authorization": f"Bearer {bravo_s3}"},
                )
                assert r_bravo_logout.status_code == 200

        # 5. Verify transactional audit_events persisted cleanly in PostgreSQL with zero PII.
        mig_engine = create_async_db_engine(
            migrator_db_url,
            pool_size=1,
            max_overflow=0,
            connect_timeout_seconds=3.0,
        )
        try:
            async with mig_engine.connect() as conn:
                rows = (
                    await conn.execute(
                        select(
                            AuditEventModel.action,
                            AuditEventModel.actor_id,
                            AuditEventModel.actor_type,
                            AuditEventModel.metadata_json,
                        )
                    )
                ).all()
            actions = {row[0] for row in rows}
            assert {
                "ACCOUNT_BOOTSTRAPPED",
                "ACCOUNT_UPDATED",
                "SESSION_REVOKED",
                "REVOKE_ALL_SESSIONS",
                "LOGOUT",
            }.issubset(actions)
            for _action, actor_id, actor_type, metadata in rows:
                assert actor_type == "account"
                assert isinstance(actor_id, str)
                assert actor_id.startswith("acct:")
                meta_text = json.dumps(metadata)
                assert "Alpha Live" not in meta_text
                assert "Bravo Live" not in meta_text
                assert "sid:sha256:" not in meta_text
        finally:
            await mig_engine.dispose()
    finally:
        await _cleanup_accounts_tables(migrator_db_url)
