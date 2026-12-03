"""Unified local Uvicorn + JWKS + PostgreSQL 17 + DOC-00 Vault closure server for Android runs.

Combines the verified `ARCH-01` sync router (`tp_app` RLS over `travel_partner_test`) and the
verified `DOC-00` private document Vault router (`AuthorizedStorageService` + `LocalObjectStorage`)
plus an admin-protected client request counter (`/_spike/admin/request-count`) so physical Android
offline phases can prove `delta == 0` backend requests after `adb reverse --remove tcp:8000`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import secrets
import socket
import sys
import tempfile
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

import jwt
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Header, HTTPException, Request, Response
from jwt.algorithms import RSAAlgorithm
from sqlalchemy import delete, insert, text, update
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from tests.integration.conftest import (
    DEFAULT_LOCAL_APP_DB_URL,
    DEFAULT_LOCAL_MIGRATOR_DB_URL,
    assert_no_unsafe_pg_env_overrides,
    assert_safe_test_database_url,
)
from tests.integration.spike_arch_sync_01.prototype import (
    SpikeSyncAccountModel,
    SpikeSyncChangeModel,
    SpikeSyncMembershipModel,
    SpikeSyncTripModel,
    SpikeSyncWatermarkModel,
    SyncCommandAuthorizer,
    create_spike_sync_router,
    serialize_trip_dto,
    trip_scope_id,
)
from tests.unit.spike_offsec_doc_00.doc00_prototype import (
    MAX_DOCUMENT_BYTES,
    SessionRegistry,
    StreamGrantSigner,
    VaultObjectAuthorizer,
    VaultRegistry,
    create_spike_vault_router,
)
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AppSettings, Environment
from travel_partner.core.auth import (
    AuthorizationDecision,
    AuthorizationRequest,
    Authorizer,
    derive_external_identity_hash,
)
from travel_partner.core.clock import Clock, SystemUtcClock
from travel_partner.core.storage import (
    InMemoryLogicalKeyRegistry,
    ObjectStorage,
    StorageProviderKind,
)
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.models import AuditEventModel, IdempotencyRecordModel
from travel_partner.platform.observability import configure_logging
from travel_partner.platform.storage.local import LocalObjectStorage
from travel_partner.platform.storage.service import AuthorizedStorageService


def validate_closure_database_targets(app_db_url: str, migrator_db_url: str) -> None:
    """Refuse unsafe libpq env overrides and non-test DB URLs before any DB access."""
    assert_no_unsafe_pg_env_overrides()
    assert_safe_test_database_url(app_db_url)
    assert_safe_test_database_url(migrator_db_url)


class CombinedClosureAuthorizer:
    """Enforces session revocation globally before delegating Vault/storage or sync actions."""

    def __init__(
        self,
        *,
        sessions: SessionRegistry,
        sync_authorizer: Authorizer,
        vault_authorizer: VaultObjectAuthorizer,
    ) -> None:
        self._sessions = sessions
        self._sync = sync_authorizer
        self._vault = vault_authorizer

    async def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        if not self._sessions.is_principal_active(request.principal):
            return AuthorizationDecision(allowed=False, reason="Session has been revoked.")
        if request.action.startswith(("storage.object.", "vault.document.")):
            return await self._vault.authorize(request)
        return await self._sync.authorize(request)


@dataclass(slots=True)
class ClientRequestCounter:
    """Tracks non-admin HTTP requests to verify zero backend traffic during offline phases."""

    count: int = 0


class _ClientRequestCounterMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: Any, *, counter: ClientRequestCounter) -> None:
        super().__init__(app)
        self._counter = counter

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        path = request.url.path
        if not path.startswith("/_spike/admin/") and path != "/metrics":
            self._counter.count += 1
        return await call_next(request)


@dataclass(slots=True)
class ClosureVaultComponents:
    registry: VaultRegistry
    sessions: SessionRegistry
    vault_authorizer: VaultObjectAuthorizer
    storage_service: AuthorizedStorageService
    counter: ClientRequestCounter


def attach_closure_vault_and_telemetry(
    app: FastAPI,
    *,
    storage_root: Path,
    clock: Clock,
    admin_secret: str,
    logger: logging.Logger,
    sessions: SessionRegistry | None = None,
    vault_registry: VaultRegistry | None = None,
    vault_authorizer: VaultObjectAuthorizer | None = None,
) -> ClosureVaultComponents:
    """Mount DOC-00 Vault routes and offline-phase request-count endpoint on an isolated app."""
    active_registry = vault_registry if vault_registry is not None else VaultRegistry()
    active_sessions = sessions if sessions is not None else SessionRegistry()
    active_authorizer = (
        vault_authorizer
        if vault_authorizer is not None
        else VaultObjectAuthorizer(registry=active_registry, sessions=active_sessions)
    )
    local_storage = LocalObjectStorage(storage_root, max_object_bytes=MAX_DOCUMENT_BYTES)
    adapters: dict[StorageProviderKind, ObjectStorage] = {
        StorageProviderKind.LOCAL: local_storage,
    }
    storage_service = AuthorizedStorageService(
        adapters=adapters,
        default_provider=StorageProviderKind.LOCAL,
        authorizer=active_authorizer,
        key_registry=InMemoryLogicalKeyRegistry(),
    )
    grant_signer = StreamGrantSigner(secret_key=secrets.token_bytes(32))

    app.include_router(
        create_spike_vault_router(
            storage_service=storage_service,
            provider_upload_services={StorageProviderKind.LOCAL: storage_service},
            authorizer=active_authorizer,
            registry=active_registry,
            sessions=active_sessions,
            grant_signer=grant_signer,
            clock=clock,
            logger=logger,
        )
    )

    counter = ClientRequestCounter()
    app.add_middleware(_ClientRequestCounterMiddleware, counter=counter)

    @app.get("/_spike/admin/request-count", include_in_schema=False)
    async def get_client_request_count(x_spike_admin: str = Header(default="")) -> dict[str, int]:
        if not secrets.compare_digest(x_spike_admin, admin_secret):
            raise HTTPException(status_code=403, detail="Forbidden")
        return {"client_request_count": counter.count}

    return ClosureVaultComponents(
        registry=active_registry,
        sessions=active_sessions,
        vault_authorizer=active_authorizer,
        storage_service=storage_service,
        counter=counter,
    )


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_jwks_server(jwk_dict: dict[str, Any]) -> tuple[HTTPServer, str]:
    payload = json.dumps({"keys": [jwk_dict]}).encode("utf-8")

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/.well-known/jwks.json":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            _ = (format, args)

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}/.well-known/jwks.json"


async def _run_server(args: argparse.Namespace) -> None:
    validate_closure_database_targets(args.app_db_url, args.migrator_db_url)
    logger = configure_logging(
        level="INFO",
        environment=Environment.LOCAL.value,
        service="travel-partner-api",
    )

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict: dict[str, Any] = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict["kid"] = "android-closure-key-1"
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "RS256"

    jwks_server, jwks_url = _start_jwks_server(jwk_dict)
    issuer = "https://auth.android-closure.travelpartner.test"
    audience = "travel-partner-api"
    admin_secret = secrets.token_urlsafe(24)

    migrator_engine = create_async_db_engine(
        args.migrator_db_url,
        pool_size=2,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    app_engine = create_async_db_engine(
        args.app_db_url,
        pool_size=4,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    session_factory = create_session_factory(app_engine)

    now = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=30)
    account_a_id = uuid4()
    account_b_id = uuid4()
    shared_trip_id = uuid4()
    shared_scope_id = trip_scope_id(shared_trip_id)
    sub_a = f"closure-alpha-{account_a_id.hex[:8]}"
    sub_b = f"closure-beta-{account_b_id.hex[:8]}"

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
            .values(min_retained_xid=0, min_retained_seq=0, updated_at=now)
        )
        await conn.execute(
            delete(IdempotencyRecordModel).where(
                IdempotencyRecordModel.operation_id.like("closure-op-%")
            )
        )
        await conn.execute(
            delete(AuditEventModel).where(AuditEventModel.action.like("spike.sync.%"))
        )
        await conn.execute(
            insert(SpikeSyncAccountModel),
            [
                {
                    "id": account_a_id,
                    "issuer": issuer,
                    "external_subject": sub_a,
                    "external_identity_hash": derive_external_identity_hash(issuer, sub_a),
                    "display_label": "Closure User Alpha",
                    "created_at": now,
                },
                {
                    "id": account_b_id,
                    "issuer": issuer,
                    "external_subject": sub_b,
                    "external_identity_hash": derive_external_identity_hash(issuer, sub_b),
                    "display_label": "Closure User Beta",
                    "created_at": now,
                },
            ],
        )
        await conn.execute(
            insert(SpikeSyncMembershipModel),
            [
                {
                    "scope_id": shared_scope_id,
                    "account_id": account_a_id,
                    "role": "OWNER",
                    "status": "ACTIVE",
                    "scope_version": 1,
                    "key_epoch": 1,
                    "updated_at": now,
                },
                {
                    "scope_id": shared_scope_id,
                    "account_id": account_b_id,
                    "role": "EDITOR",
                    "status": "ACTIVE",
                    "scope_version": 1,
                    "key_epoch": 1,
                    "updated_at": now,
                },
            ],
        )
        shared_trip = SpikeSyncTripModel(
            id=shared_trip_id,
            scope_id=shared_scope_id,
            owner_account_id=account_a_id,
            title="Synthetic Shared Closure Trip",
            destination="Osaka, JP",
            notes="Synthetic seed trip for physical Android closure",
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )
        await conn.execute(
            insert(SpikeSyncTripModel).values(
                id=shared_trip.id,
                scope_id=shared_trip.scope_id,
                owner_account_id=shared_trip.owner_account_id,
                title=shared_trip.title,
                destination=shared_trip.destination,
                notes=shared_trip.notes,
                version=shared_trip.version,
                deleted_at=shared_trip.deleted_at,
                created_at=shared_trip.created_at,
                updated_at=shared_trip.updated_at,
            )
        )
        await conn.execute(
            insert(SpikeSyncChangeModel).values(
                scope_id=shared_scope_id,
                entity_type="trip",
                entity_id=shared_trip_id,
                change_type="UPSERT",
                entity_version=1,
                origin_operation_id="closure-seed-shared",
                payload_json=serialize_trip_dto(shared_trip),
                occurred_at=now,
            )
        )

    sessions = SessionRegistry()

    def _mint(subject: str, jti: str) -> str:
        account_key = derive_external_identity_hash(issuer, subject)
        sessions.register_session_token(account_key, jti)
        return str(
            jwt.encode(
                {
                    "iss": issuer,
                    "sub": subject,
                    "aud": audience,
                    "jti": jti,
                    "iat": int(now.timestamp()),
                    "nbf": int(now.timestamp()),
                    "exp": int((now + timedelta(hours=2)).timestamp()),
                    "scope": "trips:read trips:write vault:read vault:write",
                },
                private_key,
                algorithm="RS256",
                headers={"kid": "android-closure-key-1"},
            )
        )

    vault_storage_dir = Path(tempfile.mkdtemp(prefix="tp-android-closure-vault-"))
    vault_registry = VaultRegistry()
    vault_authorizer = VaultObjectAuthorizer(registry=vault_registry, sessions=sessions)
    combined_authorizer = CombinedClosureAuthorizer(
        sessions=sessions,
        sync_authorizer=SyncCommandAuthorizer(),
        vault_authorizer=vault_authorizer,
    )
    clock = SystemUtcClock()
    settings = AppSettings(
        environment=Environment.LOCAL,
        auth_enabled=True,
        auth_issuer=issuer,
        auth_audience=audience,
        auth_jwks_url=jwks_url,
        metrics_enabled=True,
    )
    app = create_app(
        settings=settings,
        clock=clock,
        authorizer=combined_authorizer,
    )
    app.include_router(create_spike_sync_router(session_factory=session_factory, clock=clock))
    attach_closure_vault_and_telemetry(
        app,
        storage_root=vault_storage_dir,
        clock=clock,
        admin_secret=admin_secret,
        logger=logger,
        sessions=sessions,
        vault_registry=vault_registry,
        vault_authorizer=vault_authorizer,
    )

    port = args.port or _pick_free_port()
    config = uvicorn.Config(
        app=app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    ready_payload = {
        "base_url": f"http://127.0.0.1:{port}",
        "issuer": issuer,
        "account_a_id": str(account_a_id),
        "account_b_id": str(account_b_id),
        "subject_a": sub_a,
        "subject_b": sub_b,
        "token_a": _mint(sub_a, f"jti-a-{uuid4().hex[:8]}"),
        "token_b": _mint(sub_b, f"jti-b-{uuid4().hex[:8]}"),
        "shared_trip_id": str(shared_trip_id),
        "shared_scope_id": shared_scope_id,
        "admin_secret": admin_secret,
        "vault_storage_root": str(vault_storage_dir),
    }
    ready_path = Path(args.ready_file)
    ready_path.parent.mkdir(parents=True, exist_ok=True)

    class _ReadySignalingServer(uvicorn.Server):
        async def startup(self, sockets: list[socket.socket] | None = None) -> None:
            await super().startup(sockets=sockets)
            await asyncio.to_thread(
                ready_path.write_text,
                json.dumps(ready_payload, indent=2),
                encoding="utf-8",
            )

    server = _ReadySignalingServer(config)

    @app.post("/_spike/admin/shutdown", include_in_schema=False)
    async def shutdown(x_spike_admin: str = Header(default="")) -> dict[str, bool]:
        if not secrets.compare_digest(x_spike_admin, admin_secret):
            raise HTTPException(status_code=403, detail="Forbidden")
        server.should_exit = True
        return {"shutting_down": True}

    try:
        await server.serve()
    finally:
        jwks_server.shutdown()
        jwks_server.server_close()
        await app_engine.dispose()
        await migrator_engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Unified ARCH-01 + DOC-00 physical Android closure server harness."
    )
    parser.add_argument("--ready-file", required=True)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--app-db-url", default=DEFAULT_LOCAL_APP_DB_URL)
    parser.add_argument("--migrator-db-url", default=DEFAULT_LOCAL_MIGRATOR_DB_URL)
    args = parser.parse_args()
    if sys.platform == "win32":
        asyncio.run(_run_server(args), loop_factory=asyncio.SelectorEventLoop)
    else:
        asyncio.run(_run_server(args))


if __name__ == "__main__":
    main()
