from __future__ import annotations

import base64
import io
import json
import logging
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any, Self
from uuid import UUID, uuid4

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from travel_partner.api.errors import PROBLEM_MEDIA_TYPE
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AuthAlgorithm, load_app_settings
from travel_partner.core.auth import Principal, derive_external_identity_hash
from travel_partner.core.clock import FixedClock
from travel_partner.modules.accounts.application.service import AccountsService
from travel_partner.modules.accounts.domain.entities import (
    Account,
    AccountSession,
    AccountStatus,
    SessionStatus,
)
from travel_partner.modules.accounts.domain.policies import R1PolicyAuthorizer
from travel_partner.platform.observability import JsonLogFormatter


class _ControlledJwksServer:
    def __init__(self, initial_keys: list[dict[str, Any]]) -> None:
        self.keys = list(initial_keys)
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
                body = json.dumps({"keys": parent.keys}).encode("utf-8")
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
def _running_jwks(initial_keys: list[dict[str, Any]]) -> Iterator[_ControlledJwksServer]:
    server = _ControlledJwksServer(initial_keys)
    server.start()
    try:
        yield server
    finally:
        server.stop()


def _make_ec(kid: str) -> tuple[ec.EllipticCurvePrivateKey, dict[str, Any]]:
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = json.loads(ECAlgorithm.to_jwk(priv.public_key()))
    pub.update({"kid": kid, "use": "sig", "alg": "ES256"})
    return priv, pub


def _make_rsa(kid: str) -> tuple[rsa.RSAPrivateKey, dict[str, Any]]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = json.loads(RSAAlgorithm.to_jwk(priv.public_key()))
    pub.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return priv, pub


class _InMemoryAccountsStore:
    """In-memory test double faithfully modeling transactional commit/rollback and RLS scoping."""

    def __init__(self) -> None:
        self.accounts: dict[UUID, Account] = {}
        self.sessions: dict[UUID, AccountSession] = {}
        self.audit_events: list[dict[str, Any]] = []


class _InMemoryAccountRepo:
    def __init__(
        self,
        accounts: dict[UUID, Account],
        *,
        ext_hash_getter: Any,
        account_id_getter: Any,
    ) -> None:
        self._accounts = accounts
        self._ext_hash_getter = ext_hash_getter
        self._account_id_getter = account_id_getter

    async def get_by_external_identity_hash(self, external_identity_hash: str) -> Account | None:
        allowed_ext = self._ext_hash_getter()
        allowed_id = self._account_id_getter()
        for account in self._accounts.values():
            visible = (account.external_identity_hash == allowed_ext) or (
                allowed_id is not None and account.id == allowed_id
            )
            if visible and account.external_identity_hash == external_identity_hash:
                return account
        return None

    async def get_by_id_for_update(self, account_id: UUID) -> Account | None:
        if self._account_id_getter() != account_id:
            return None
        return self._accounts.get(account_id)

    async def create_if_absent(self, account: Account) -> Account | None:
        if account.external_identity_hash != self._ext_hash_getter():
            raise PermissionError("RLS violation on accounts insert")
        if any(
            existing.external_identity_hash == account.external_identity_hash
            for existing in self._accounts.values()
        ):
            return None
        self._accounts[account.id] = account
        return account

    async def update_profile(
        self,
        *,
        account_id: UUID,
        expected_version: int,
        display_name: str,
        preferred_locale: str,
        preferred_currency: str,
        home_timezone: str,
        updated_at: datetime,
    ) -> Account | None:
        if self._account_id_getter() != account_id:
            return None
        current = self._accounts.get(account_id)
        if current is None or current.version != expected_version:
            return None
        updated = replace(
            current,
            display_name=display_name,
            preferred_locale=preferred_locale,
            preferred_currency=preferred_currency,
            home_timezone=home_timezone,
            version=current.version + 1,
            updated_at=updated_at,
        )
        self._accounts[account_id] = updated
        return updated

    async def bump_session_epoch(
        self,
        *,
        account_id: UUID,
        revoked_before_utc: datetime,
        updated_at: datetime,
    ) -> Account | None:
        if self._account_id_getter() != account_id:
            return None
        current = self._accounts.get(account_id)
        if current is None:
            return None
        updated = replace(
            current,
            session_epoch=current.session_epoch + 1,
            session_revoked_before_utc=revoked_before_utc,
            updated_at=updated_at,
        )
        self._accounts[account_id] = updated
        return updated


class _InMemorySessionRepo:
    def __init__(
        self,
        sessions: dict[UUID, AccountSession],
        *,
        account_id_getter: Any,
    ) -> None:
        self._sessions = sessions
        self._account_id_getter = account_id_getter

    async def get_by_external_hash(
        self,
        *,
        account_id: UUID,
        external_session_id_hash: str,
    ) -> AccountSession | None:
        if self._account_id_getter() != account_id:
            return None
        for session in self._sessions.values():
            if (
                session.account_id == account_id
                and session.external_session_id_hash == external_session_id_hash
            ):
                return session
        return None

    async def get_by_id_for_account(
        self,
        *,
        account_id: UUID,
        session_id: UUID,
    ) -> AccountSession | None:
        if self._account_id_getter() != account_id:
            return None
        session = self._sessions.get(session_id)
        if session is None or session.account_id != account_id:
            return None
        return session

    async def list_for_account(self, account_id: UUID) -> list[AccountSession]:
        if self._account_id_getter() != account_id:
            return []
        owned = [s for s in self._sessions.values() if s.account_id == account_id]
        owned.sort(key=lambda s: (-s.created_at.timestamp(), str(s.id)))
        return owned

    async def create_if_absent(self, session: AccountSession) -> AccountSession | None:
        if self._account_id_getter() != session.account_id:
            raise PermissionError("RLS violation on account_sessions insert")
        if any(
            existing.account_id == session.account_id
            and existing.external_session_id_hash == session.external_session_id_hash
            for existing in self._sessions.values()
        ):
            return None
        self._sessions[session.id] = session
        return session

    async def update_active_metadata(
        self,
        *,
        account_id: UUID,
        session_id: UUID,
        device_id: str,
        device_label: str,
        last_seen_at: datetime,
        updated_at: datetime,
    ) -> AccountSession | None:
        if self._account_id_getter() != account_id:
            return None
        current = self._sessions.get(session_id)
        if (
            current is None
            or current.account_id != account_id
            or current.status != SessionStatus.ACTIVE
        ):
            return None
        updated = replace(
            current,
            device_id=device_id,
            device_label=device_label,
            last_seen_at=last_seen_at,
            updated_at=updated_at,
        )
        self._sessions[session_id] = updated
        return updated

    async def revoke_one(
        self,
        *,
        account_id: UUID,
        session_id: UUID,
        revoked_at: datetime,
    ) -> AccountSession | None:
        if self._account_id_getter() != account_id:
            return None
        current = self._sessions.get(session_id)
        if (
            current is None
            or current.account_id != account_id
            or current.status != SessionStatus.ACTIVE
        ):
            return None
        updated = replace(
            current,
            status=SessionStatus.REVOKED,
            revoked_at=revoked_at,
            updated_at=revoked_at,
        )
        self._sessions[session_id] = updated
        return updated

    async def revoke_all_active(self, *, account_id: UUID, revoked_at: datetime) -> int:
        if self._account_id_getter() != account_id:
            return 0
        count = 0
        for sid, current in list(self._sessions.items()):
            if current.account_id == account_id and current.status == SessionStatus.ACTIVE:
                self._sessions[sid] = replace(
                    current,
                    status=SessionStatus.REVOKED,
                    revoked_at=revoked_at,
                    updated_at=revoked_at,
                )
                count += 1
        return count


class _InMemoryAccountsUoW:
    def __init__(self, store: _InMemoryAccountsStore, principal: Principal) -> None:
        self._store = store
        self._ext_hash = derive_external_identity_hash(principal.issuer, principal.subject)
        self._account_id: UUID | None = (
            UUID(principal.internal_account_id) if principal.internal_account_id else None
        )
        self._staged_accounts: dict[UUID, Account] = {}
        self._staged_sessions: dict[UUID, AccountSession] = {}
        self._staged_audits: list[dict[str, Any]] = []
        self._committed = False
        self._accounts_repo: _InMemoryAccountRepo | None = None
        self._sessions_repo: _InMemorySessionRepo | None = None

    @property
    def accounts(self) -> _InMemoryAccountRepo:
        assert self._accounts_repo is not None
        return self._accounts_repo

    @property
    def sessions(self) -> _InMemorySessionRepo:
        assert self._sessions_repo is not None
        return self._sessions_repo

    async def elevate_to_account(self, principal: Principal) -> None:
        assert principal.internal_account_id is not None
        self._account_id = UUID(principal.internal_account_id)

    async def record_audit(
        self,
        *,
        principal: Principal,
        action: str,
        target_type: str,
        target_id: str,
        before_version: int | None = None,
        after_version: int | None = None,
        request_id: str | None = None,
        correlation_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        self._staged_audits.append(
            {
                "actor_id": principal.actor_key,
                "action": action,
                "target_type": target_type,
                "target_id": target_id,
                "before_version": before_version,
                "after_version": after_version,
                "request_id": request_id,
                "correlation_id": correlation_id,
                "metadata": dict(metadata) if metadata else {},
            }
        )

    async def commit(self) -> None:
        self._store.accounts = dict(self._staged_accounts)
        self._store.sessions = dict(self._staged_sessions)
        self._store.audit_events.extend(self._staged_audits)
        self._staged_audits.clear()
        self._committed = True

    async def rollback(self) -> None:
        self._staged_accounts = dict(self._store.accounts)
        self._staged_sessions = dict(self._store.sessions)
        self._staged_audits.clear()

    async def __aenter__(self) -> Self:
        self._staged_accounts = dict(self._store.accounts)
        self._staged_sessions = dict(self._store.sessions)
        self._staged_audits = []
        self._committed = False
        self._accounts_repo = _InMemoryAccountRepo(
            self._staged_accounts,
            ext_hash_getter=lambda: self._ext_hash,
            account_id_getter=lambda: self._account_id,
        )
        self._sessions_repo = _InMemorySessionRepo(
            self._staged_sessions,
            account_id_getter=lambda: self._account_id,
        )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        _ = (exc_type, exc, tb)
        if not self._committed:
            await self.rollback()


class _InMemoryAccountsUoWFactory:
    def __init__(self, store: _InMemoryAccountsStore) -> None:
        self._store = store

    def open_for_principal(self, principal: Principal) -> _InMemoryAccountsUoW:
        return _InMemoryAccountsUoW(self._store, principal)


def _mint_jwt(
    private_key: Any,
    *,
    issuer: str,
    subject: str,
    alg: str = "ES256",
    kid: str = "ec-1",
    iat: datetime | None,
    exp: datetime,
    session_id: str | None = None,
    sid: str | None = None,
    role: str | None = "authenticated",
    scope: str | None = None,
    aud: str = "authenticated",
) -> str:
    claims: dict[str, Any] = {
        "iss": issuer,
        "sub": subject,
        "aud": aud,
        "exp": int(exp.timestamp()),
    }
    if iat is not None:
        claims["iat"] = int(iat.timestamp())
    if session_id is not None:
        claims["session_id"] = session_id
    if sid is not None:
        claims["sid"] = sid
    if role is not None:
        claims["role"] = role
    if scope is not None:
        claims["scope"] = scope
    return jwt.encode(claims, private_key, algorithm=alg, headers={"kid": kid})


async def test_accounts_endpoints_fail_closed_when_auth_or_db_is_unconfigured() -> None:
    app_no_auth = create_app(load_app_settings(env_file=None, auth_enabled=False))
    async with (
        app_no_auth.router.lifespan_context(app_no_auth),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_no_auth),
            base_url="http://testserver",
        ) as client,
    ):
        for method, path, body in (
            ("POST", "/api/v1/account/bootstrap", {"device_id": "d1", "device_label": "Phone"}),
            ("POST", "/api/v1/account/session-status", None),
            ("GET", "/api/v1/account", None),
            ("PATCH", "/api/v1/account", {"expected_version": 1, "display_name": "Name"}),
            ("GET", "/api/v1/account/sessions", None),
            ("POST", "/api/v1/account/sessions/current/revoke", None),
            ("POST", f"/api/v1/account/sessions/{uuid4()}/revoke", None),
            ("POST", "/api/v1/account/sessions/revoke-all", None),
        ):
            resp = await client.request(method, path, json=body)
            assert resp.status_code == 503
            assert resp.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
            assert resp.json()["code"] == "AUTH_NOT_CONFIGURED"

    # Auth enabled, DB disabled (accounts_service is None) -> 503 DEPENDENCY_UNAVAILABLE.
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    clock = FixedClock(now)
    ec_priv, ec_jwk = _make_ec("ec-1")
    with _running_jwks([ec_jwk]) as jwks_server:
        app_no_db = create_app(
            load_app_settings(
                env_file=None,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks_server.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256,),
                database_enabled=False,
            ),
            clock=clock,
        )
        token = _mint_jwt(
            ec_priv,
            issuer=jwks_server.issuer,
            subject="user-a",
            iat=now,
            exp=now + timedelta(hours=1),
            session_id="sess-1",
        )
        async with (
            app_no_db.router.lifespan_context(app_no_db),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_no_db),
                base_url="http://testserver",
            ) as client,
        ):
            resp = await client.get(
                "/api/v1/account",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert resp.status_code == 503
            assert resp.json()["code"] == "DEPENDENCY_UNAVAILABLE"


async def test_accounts_two_account_two_device_revocation_anti_bypass_and_session_status() -> None:
    now = datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC)
    clock = FixedClock(now)
    ec_priv, ec_jwk = _make_ec("ec-1")
    rsa_priv, rsa_jwk = _make_rsa("rsa-1")
    rogue_priv, _ = _make_ec("rogue-1")

    store = _InMemoryAccountsStore()
    authorizer = R1PolicyAuthorizer()
    accounts_service = AccountsService(
        uow_factory=_InMemoryAccountsUoWFactory(store),
        authorizer=authorizer,
        clock=clock,
    )

    stream = io.StringIO()
    logger = logging.getLogger("travel_partner")
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLogFormatter(service="travel-partner-api", environment="local"))
    logger.addHandler(handler)

    try:
        with _running_jwks([ec_jwk, rsa_jwk]) as jwks_server:
            settings = load_app_settings(
                env_file=None,
                auth_enabled=True,
                auth_issuer=jwks_server.issuer,
                auth_audience=("authenticated",),
                auth_jwks_url=jwks_server.jwks_url,
                auth_algorithms=(AuthAlgorithm.ES256, AuthAlgorithm.RS256),
            )
            app = create_app(
                settings,
                clock=clock,
                authorizer=authorizer,
                accounts_service=accounts_service,
            )

            alpha_s1_jwt = _mint_jwt(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="alpha-sub",
                iat=now,
                exp=now + timedelta(hours=1),
                session_id="alpha-sess-1",
            )
            alpha_s2_jwt = _mint_jwt(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="alpha-sub",
                iat=now,
                exp=now + timedelta(hours=1),
                session_id="alpha-sess-2",
            )
            bravo_s3_jwt = _mint_jwt(
                rsa_priv,
                issuer=jwks_server.issuer,
                subject="bravo-sub",
                alg="RS256",
                kid="rsa-1",
                iat=now,
                exp=now + timedelta(hours=1),
                sid="bravo-sid-3",
                role=None,
                scope="openid",
            )
            missing_sid_jwt = _mint_jwt(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="alpha-sub",
                iat=now,
                exp=now + timedelta(hours=1),
                session_id=None,
            )
            missing_iat_jwt = _mint_jwt(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="alpha-sub",
                iat=None,
                exp=now + timedelta(hours=1),
                session_id="alpha-sess-1",
            )
            anon_jwt = _mint_jwt(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="anon-sub",
                iat=now,
                exp=now + timedelta(hours=1),
                session_id="anon-sess-1",
                role="anon",
            )
            readonly_jwt = _mint_jwt(
                ec_priv,
                issuer=jwks_server.issuer,
                subject="alpha-sub",
                iat=now,
                exp=now + timedelta(hours=1),
                session_id="alpha-sess-1",
                role="authenticated",
                scope="account:read trips:read",
            )

            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client,
            ):
                # 1. Missing signed session_id or iat fails closed with 401 UNAUTHENTICATED.
                for bad_tok in (missing_sid_jwt, missing_iat_jwt):
                    r_bad = await client.post(
                        "/api/v1/account/bootstrap",
                        json={"device_id": "d1", "device_label": "Phone"},
                        headers={"Authorization": f"Bearer {bad_tok}"},
                    )
                    assert r_bad.status_code == 401
                    assert r_bad.json()["code"] == "UNAUTHENTICATED"
                    assert "Bearer" in r_bad.headers.get("www-authenticate", "")

                # 2. Unbootstrapped account fails closed with 403 FORBIDDEN on domain routes.
                r_unboot = await client.get(
                    "/api/v1/account",
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_unboot.status_code == 403
                assert r_unboot.json()["code"] == "FORBIDDEN"

                # 3. Anon / narrowed read-only tokens denied 403 on write bootstrap.
                for denied_tok in (anon_jwt, readonly_jwt):
                    r_denied = await client.post(
                        "/api/v1/account/bootstrap",
                        json={"device_id": "d1", "device_label": "Phone"},
                        headers={"Authorization": f"Bearer {denied_tok}"},
                    )
                    assert r_denied.status_code == 403
                    assert r_denied.json()["code"] == "FORBIDDEN"

                # 4. Strict validation: extra="forbid", duplicate JSON keys, NaN, invalid tz/ccy.
                r_extra = await client.post(
                    "/api/v1/account/bootstrap",
                    json={
                        "device_id": "d1",
                        "device_label": "Phone",
                        "owner_account_id": str(uuid4()),
                    },
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_extra.status_code == 422
                assert r_extra.json()["code"] == "VALIDATION_ERROR"

                r_dup_json = await client.post(
                    "/api/v1/account/bootstrap",
                    content=b'{"device_id":"d1","device_id":"d2","device_label":"Phone"}',
                    headers={
                        "Authorization": f"Bearer {alpha_s1_jwt}",
                        "Content-Type": "application/json",
                    },
                )
                assert r_dup_json.status_code == 422
                assert r_dup_json.json()["code"] == "VALIDATION_ERROR"
                assert r_dup_json.json()["errors"][0]["code"] == "json_duplicate_key"

                r_nan_json = await client.post(
                    "/api/v1/account/bootstrap",
                    content=b'{"device_id":NaN}',
                    headers={
                        "Authorization": f"Bearer {alpha_s1_jwt}",
                        "Content-Type": "application/json",
                    },
                )
                assert r_nan_json.status_code == 422
                assert r_nan_json.json()["errors"][0]["code"] == "json_non_finite"

                # 5. Bootstrap Alpha Device 1 (S1) -> 201 Created with Unicode preserved.
                r_boot1 = await client.post(
                    "/api/v1/account/bootstrap",
                    json={
                        "device_id": "redmi-device-1",
                        "device_label": "Redmi Note 13 Pro+ 🇻🇳",
                        "display_name": "Nguyễn Minh Tuấn",
                        "preferred_currency": "VND",
                        "home_timezone": "Asia/Ho_Chi_Minh",
                    },
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_boot1.status_code == 201
                body1 = r_boot1.json()
                assert body1["created"] is True
                assert body1["display_name"] == "Nguyễn Minh Tuấn"
                assert body1["preferred_currency"] == "VND"
                assert body1["home_timezone"] == "Asia/Ho_Chi_Minh"
                assert body1["session_epoch"] == 1
                assert body1["version"] == 1
                alpha_account_id = body1["account_id"]
                alpha_s1_id = body1["current_session_id"]

                # Re-bootstrap same S1 -> 200 OK (idempotent, never overwrites existing profile).
                clock.advance(timedelta(minutes=2))
                r_boot1_again = await client.post(
                    "/api/v1/account/bootstrap",
                    json={
                        "device_id": "redmi-device-1",
                        "device_label": "Redmi Note 13 Pro+ 🇻🇳",
                        "display_name": "Should Not Overwrite",
                    },
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_boot1_again.status_code == 200
                assert r_boot1_again.json()["created"] is False
                assert r_boot1_again.json()["display_name"] == "Nguyễn Minh Tuấn"
                assert r_boot1_again.json()["current_session_id"] == alpha_s1_id

                # last_seen_at throttle: < 5m stays at initial time; >= 5m updates last_seen_at.
                s1_before = store.sessions[UUID(alpha_s1_id)]
                assert s1_before.last_seen_at == now
                clock.advance(timedelta(minutes=4))
                r_boot1_5m = await client.post(
                    "/api/v1/account/bootstrap",
                    json={"device_id": "redmi-device-1", "device_label": "Redmi Note 13 Pro+ 🇻🇳"},
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_boot1_5m.status_code == 200
                assert store.sessions[UUID(alpha_s1_id)].last_seen_at == clock.now()

                # 6. Narrowed account:read token can read account, denied 403 on PATCH / revoke.
                r_ro_get = await client.get(
                    "/api/v1/account",
                    headers={"Authorization": f"Bearer {readonly_jwt}"},
                )
                assert r_ro_get.status_code == 200
                r_ro_patch = await client.patch(
                    "/api/v1/account",
                    json={"expected_version": 1, "display_name": "Blocked"},
                    headers={"Authorization": f"Bearer {readonly_jwt}"},
                )
                assert r_ro_patch.status_code == 403
                assert r_ro_patch.json()["code"] == "FORBIDDEN"

                # 7. Unbootstrapped Device 2 (S2) cannot read /account until bootstrapped.
                r_s2_pre = await client.get(
                    "/api/v1/account",
                    headers={"Authorization": f"Bearer {alpha_s2_jwt}"},
                )
                assert r_s2_pre.status_code == 403

                # Bootstrap Alpha Device 2 (S2) -> 200 existing account, distinct session UUID.
                r_boot2 = await client.post(
                    "/api/v1/account/bootstrap",
                    json={"device_id": "pixel-device-2", "device_label": "Pixel 9 Backup"},
                    headers={"Authorization": f"Bearer {alpha_s2_jwt}"},
                )
                assert r_boot2.status_code == 200
                assert r_boot2.json()["account_id"] == alpha_account_id
                alpha_s2_id = r_boot2.json()["current_session_id"]
                assert alpha_s2_id != alpha_s1_id

                # Bootstrap Bravo (S3 via RS256 + openid + sid claim) -> 201 Created.
                r_bravo = await client.post(
                    "/api/v1/account/bootstrap",
                    json={"device_id": "bravo-phone", "device_label": "Bravo Device"},
                    headers={"Authorization": f"Bearer {bravo_s3_jwt}"},
                )
                assert r_bravo.status_code == 201
                bravo_s3_id = r_bravo.json()["current_session_id"]
                assert r_bravo.json()["account_id"] != alpha_account_id

                # 8. PATCH /api/v1/account: validation, success, and 409 VERSION_CONFLICT snapshot.
                r_patch_bad_tz = await client.patch(
                    "/api/v1/account",
                    json={"expected_version": 1, "home_timezone": "UTC+7"},
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_patch_bad_tz.status_code == 422

                r_patch_null = await client.patch(
                    "/api/v1/account",
                    json={"expected_version": 1, "display_name": None},
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_patch_null.status_code == 422

                r_patch_bool_ver = await client.patch(
                    "/api/v1/account",
                    json={"expected_version": True, "display_name": "Invalid"},
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_patch_bool_ver.status_code == 422

                r_patch_ok = await client.patch(
                    "/api/v1/account",
                    json={
                        "expected_version": 1,
                        "display_name": "Minh Tuấn Updated",
                        "preferred_currency": "JPY",
                        "home_timezone": "Asia/Tokyo",
                    },
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_patch_ok.status_code == 200
                assert r_patch_ok.json()["version"] == 2
                assert r_patch_ok.json()["preferred_currency"] == "JPY"
                assert r_patch_ok.json()["home_timezone"] == "Asia/Tokyo"

                r_conflict = await client.patch(
                    "/api/v1/account",
                    json={"expected_version": 1, "preferred_currency": "USD"},
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_conflict.status_code == 409
                conflict_body = r_conflict.json()
                assert conflict_body["code"] == "VERSION_CONFLICT"
                assert conflict_body["server_version"] == 2
                snapshot = conflict_body["server_snapshot"]
                assert snapshot["version"] == 2
                assert snapshot["preferred_currency"] == "JPY"
                assert "issuer" not in snapshot
                assert "external_subject" not in snapshot
                assert "external_identity_hash" not in snapshot

                # 9. GET /api/v1/account/sessions & cross-account 404 concealment.
                r_sessions = await client.get(
                    "/api/v1/account/sessions",
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_sessions.status_code == 200
                sess_list = r_sessions.json()["sessions"]
                assert len(sess_list) == 2
                assert "external_session_id_hash" not in r_sessions.text
                by_id = {item["id"]: item for item in sess_list}
                assert by_id[alpha_s1_id]["is_current"] is True
                assert by_id[alpha_s2_id]["is_current"] is False

                r_cross_revoke = await client.post(
                    f"/api/v1/account/sessions/{bravo_s3_id}/revoke",
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_cross_revoke.status_code == 404
                assert r_cross_revoke.json()["code"] == "NOT_FOUND"
                assert store.sessions[UUID(bravo_s3_id)].status == SessionStatus.ACTIVE

                # 10. Expired-JWT session-status before revocation -> 200 EXPIRED_NOT_REVOKED.
                expired_s2_jwt = _mint_jwt(
                    ec_priv,
                    issuer=jwks_server.issuer,
                    subject="alpha-sub",
                    iat=clock.now() - timedelta(hours=3),
                    exp=clock.now() - timedelta(hours=2),
                    session_id="alpha-sess-2",
                )
                r_status_active = await client.post(
                    "/api/v1/account/session-status",
                    headers={"Authorization": f"Bearer {expired_s2_jwt}"},
                )
                assert r_status_active.status_code == 200
                assert r_status_active.json() == {"session_status": "EXPIRED_NOT_REVOKED"}

                # Normal domain routes MUST still reject the expired JWT (401 UNAUTHENTICATED).
                for route_method, route_path, route_body in (
                    ("GET", "/api/v1/account", None),
                    ("POST", "/api/v1/account/bootstrap", {"device_id": "pixel-device-2"}),
                    ("GET", "/api/v1/account/sessions", None),
                ):
                    r_exp_denied = await client.request(
                        route_method,
                        route_path,
                        json=route_body,
                        headers={"Authorization": f"Bearer {expired_s2_jwt}"},
                    )
                    assert r_exp_denied.status_code == 401
                    assert r_exp_denied.json()["code"] == "UNAUTHENTICATED"

                # 11. Per-device revocation of S2 + anti-bypass verification!
                r_revoke_s2 = await client.post(
                    f"/api/v1/account/sessions/{alpha_s2_id}/revoke",
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_revoke_s2.status_code == 200
                assert r_revoke_s2.json()["status"] == "REVOKED"

                # Idempotent re-revoke of S2 returns 200 without failing.
                r_revoke_s2_again = await client.post(
                    f"/api/v1/account/sessions/{alpha_s2_id}/revoke",
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_revoke_s2_again.status_code == 200

                # Anti-bypass (a): S2 unexpired JWT on GET /account -> 401 SESSION_REVOKED.
                r_s2_get = await client.get(
                    "/api/v1/account",
                    headers={"Authorization": f"Bearer {alpha_s2_jwt}"},
                )
                assert r_s2_get.status_code == 401
                assert r_s2_get.json()["code"] == "SESSION_REVOKED"
                assert r_s2_get.json()["session_revoked"] is True

                # Anti-bypass (b): S2 bootstrap with omitted device metadata -> SESSION_REVOKED.
                r_s2_boot_omit = await client.post(
                    "/api/v1/account/bootstrap",
                    json={},
                    headers={"Authorization": f"Bearer {alpha_s2_jwt}"},
                )
                assert r_s2_boot_omit.status_code == 401
                assert r_s2_boot_omit.json()["code"] == "SESSION_REVOKED"

                # Anti-bypass (c): S2 bootstrap with spoofed Device 1 metadata -> SESSION_REVOKED.
                r_s2_boot_spoof = await client.post(
                    "/api/v1/account/bootstrap",
                    json={"device_id": "redmi-device-1", "device_label": "Redmi Note 13 Pro+ 🇻🇳"},
                    headers={"Authorization": f"Bearer {alpha_s2_jwt}"},
                )
                assert r_s2_boot_spoof.status_code == 401
                assert r_s2_boot_spoof.json()["code"] == "SESSION_REVOKED"

                # Anti-bypass (d): Refreshed JWT with same revoked S2 -> 401 SESSION_REVOKED.
                refreshed_s2_jwt = _mint_jwt(
                    ec_priv,
                    issuer=jwks_server.issuer,
                    subject="alpha-sub",
                    iat=clock.now() + timedelta(seconds=10),
                    exp=clock.now() + timedelta(hours=2),
                    session_id="alpha-sess-2",
                )
                r_s2_refreshed = await client.get(
                    "/api/v1/account",
                    headers={"Authorization": f"Bearer {refreshed_s2_jwt}"},
                )
                assert r_s2_refreshed.status_code == 401
                assert r_s2_refreshed.json()["code"] == "SESSION_REVOKED"

                # Anti-bypass (e): Expired S2 JWT on session-status now returns 401 SESSION_REVOKED.
                r_status_revoked = await client.post(
                    "/api/v1/account/session-status",
                    headers={"Authorization": f"Bearer {expired_s2_jwt}"},
                )
                assert r_status_revoked.status_code == 401
                assert r_status_revoked.json()["code"] == "SESSION_REVOKED"
                assert r_status_revoked.json()["session_revoked"] is True

                # Meanwhile Alpha Device 1 (S1) remains 200 OK!
                r_s1_still_ok = await client.get(
                    "/api/v1/account",
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_s1_still_ok.status_code == 200

                # 12. Same-second revoke-all race under FixedClock + expired session-status check!
                revoke_time = clock.now()
                # Bootstrap S4 to verify expired S4 gets SESSION_REVOKED via global watermark.
                alpha_s4_jwt = _mint_jwt(
                    ec_priv,
                    issuer=jwks_server.issuer,
                    subject="alpha-sub",
                    iat=revoke_time - timedelta(hours=2),
                    exp=revoke_time + timedelta(hours=1),
                    session_id="alpha-sess-4",
                )
                assert (
                    await client.post(
                        "/api/v1/account/bootstrap",
                        json={"device_id": "tablet-4", "device_label": "Tablet"},
                        headers={"Authorization": f"Bearer {alpha_s4_jwt}"},
                    )
                ).status_code == 200

                r_revoke_all = await client.post(
                    "/api/v1/account/sessions/revoke-all",
                    headers={"Authorization": f"Bearer {alpha_s1_jwt}"},
                )
                assert r_revoke_all.status_code == 200
                ra_body = r_revoke_all.json()
                assert ra_body["session_epoch"] == 2
                assert ra_body["revoked_count"] == 2  # S1 and S4

                # New session_id minted in exact same second as revoke-all MUST fail closed.
                same_sec_race_jwt = _mint_jwt(
                    ec_priv,
                    issuer=jwks_server.issuer,
                    subject="alpha-sub",
                    iat=revoke_time,
                    exp=revoke_time + timedelta(hours=1),
                    session_id="alpha-sess-same-sec",
                )
                r_race = await client.post(
                    "/api/v1/account/bootstrap",
                    json={"device_id": "race-dev", "device_label": "Race"},
                    headers={"Authorization": f"Bearer {same_sec_race_jwt}"},
                )
                assert r_race.status_code == 401
                assert r_race.json()["code"] == "SESSION_REVOKED"

                # Expired JWT for S4 on session-status after revoke-all -> SESSION_REVOKED.
                expired_s4_jwt = _mint_jwt(
                    ec_priv,
                    issuer=jwks_server.issuer,
                    subject="alpha-sub",
                    iat=revoke_time - timedelta(hours=2),
                    exp=revoke_time - timedelta(minutes=30),
                    session_id="alpha-sess-4",
                )
                r_s4_status = await client.post(
                    "/api/v1/account/session-status",
                    headers={"Authorization": f"Bearer {expired_s4_jwt}"},
                )
                assert r_s4_status.status_code == 401
                assert r_s4_status.json()["code"] == "SESSION_REVOKED"

                # Fresh session at revoke_time + 1s succeeds on bootstrap with session_epoch 2.
                clock.advance(timedelta(seconds=2))
                alpha_s5_jwt = _mint_jwt(
                    ec_priv,
                    issuer=jwks_server.issuer,
                    subject="alpha-sub",
                    iat=revoke_time + timedelta(seconds=1),
                    exp=clock.now() + timedelta(hours=1),
                    session_id="alpha-sess-5",
                )
                r_s5_boot = await client.post(
                    "/api/v1/account/bootstrap",
                    json={"device_id": "fresh-dev", "device_label": "Fresh Phone"},
                    headers={"Authorization": f"Bearer {alpha_s5_jwt}"},
                )
                assert r_s5_boot.status_code == 200
                assert r_s5_boot.json()["session_epoch"] == 2

                # Current-session logout revokes S5 and records LOGOUT audit event.
                r_logout = await client.post(
                    "/api/v1/account/sessions/current/revoke",
                    headers={"Authorization": f"Bearer {alpha_s5_jwt}"},
                )
                assert r_logout.status_code == 200
                assert r_logout.json()["status"] == "REVOKED"
                r_s5_after = await client.get(
                    "/api/v1/account",
                    headers={"Authorization": f"Bearer {alpha_s5_jwt}"},
                )
                assert r_s5_after.status_code == 401
                assert r_s5_after.json()["code"] == "SESSION_REVOKED"

                # 13. session-status negative checks: tampered, alg=none, >180d, unknown acct.
                tampered_jwt = _mint_jwt(
                    rogue_priv,
                    issuer=jwks_server.issuer,
                    subject="alpha-sub",
                    iat=clock.now() - timedelta(hours=2),
                    exp=clock.now() - timedelta(hours=1),
                    session_id="alpha-sess-2",
                )
                hdr = (
                    base64.urlsafe_b64encode(json.dumps({"alg": "none", "kid": "ec-1"}).encode())
                    .rstrip(b"=")
                    .decode()
                )
                pld = (
                    base64.urlsafe_b64encode(
                        json.dumps(
                            {
                                "iss": jwks_server.issuer,
                                "sub": "alpha-sub",
                                "aud": "authenticated",
                                "session_id": "alpha-sess-2",
                                "iat": int((clock.now() - timedelta(hours=2)).timestamp()),
                                "exp": int((clock.now() - timedelta(hours=1)).timestamp()),
                            }
                        ).encode()
                    )
                    .rstrip(b"=")
                    .decode()
                )
                alg_none_jwt = f"{hdr}.{pld}."
                expired_181d_jwt = _mint_jwt(
                    ec_priv,
                    issuer=jwks_server.issuer,
                    subject="alpha-sub",
                    iat=clock.now() - timedelta(days=182),
                    exp=clock.now() - timedelta(days=181),
                    session_id="alpha-sess-2",
                )
                for invalid_tok in (tampered_jwt, alg_none_jwt, expired_181d_jwt):
                    r_inv = await client.post(
                        "/api/v1/account/session-status",
                        headers={"Authorization": f"Bearer {invalid_tok}"},
                    )
                    assert r_inv.status_code == 401
                    assert r_inv.json()["code"] == "UNAUTHENTICATED"

                unknown_acct_expired = _mint_jwt(
                    ec_priv,
                    issuer=jwks_server.issuer,
                    subject="never-existed-sub",
                    iat=clock.now() - timedelta(hours=2),
                    exp=clock.now() - timedelta(hours=1),
                    session_id="unknown-sess",
                )
                r_unknown = await client.post(
                    "/api/v1/account/session-status",
                    headers={"Authorization": f"Bearer {unknown_acct_expired}"},
                )
                assert r_unknown.status_code == 401
                assert r_unknown.json()["code"] == "SESSION_REVOKED"

                # 14. Non-ACTIVE account fails closed: 403 normal, 401 SESSION_REVOKED status.
                bravo_acct_id = UUID(r_bravo.json()["account_id"])
                store.accounts[bravo_acct_id] = replace(
                    store.accounts[bravo_acct_id],
                    status=AccountStatus.DELETION_PENDING,
                    deletion_requested_at=clock.now(),
                )
                r_bravo_inactive = await client.get(
                    "/api/v1/account",
                    headers={"Authorization": f"Bearer {bravo_s3_jwt}"},
                )
                assert r_bravo_inactive.status_code == 403
                r_bravo_status = await client.post(
                    "/api/v1/account/session-status",
                    headers={"Authorization": f"Bearer {bravo_s3_jwt}"},
                )
                assert r_bravo_status.status_code == 401
                assert r_bravo_status.json()["code"] == "SESSION_REVOKED"

            # Verify audit events recorded with allowlisted metadata and zero raw PII/JWTs.
            actions = [ev["action"] for ev in store.audit_events]
            assert "ACCOUNT_BOOTSTRAPPED" in actions
            assert "ACCOUNT_UPDATED" in actions
            assert "SESSION_REVOKED" in actions
            assert "REVOKE_ALL_SESSIONS" in actions
            assert "LOGOUT" in actions
            serialized_audits = json.dumps(store.audit_events)
            assert "Nguyễn Minh Tuấn" not in serialized_audits
            assert "sid:sha256:" not in serialized_audits
            assert alpha_s1_jwt not in serialized_audits
    finally:
        logger.removeHandler(handler)

    # Verify structured JSON access logs contain zero JWTs, session IDs, or profile PII.
    log_text = stream.getvalue()
    assert alpha_s1_jwt not in log_text
    assert alpha_s2_jwt not in log_text
    assert bravo_s3_jwt not in log_text
    assert "alpha-sess-1" not in log_text
    assert "Nguyễn Minh Tuấn" not in log_text
    assert "sid:sha256:" not in log_text
