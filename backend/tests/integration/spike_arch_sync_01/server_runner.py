"""Live Uvicorn + JWKS + PostgreSQL 17 server harness for the ARCH-01 host Walking Skeleton E2E."""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import socket
import sys
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

import jwt
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Header, HTTPException
from jwt.algorithms import RSAAlgorithm
from sqlalchemy import delete, insert, text, update

from tests.integration.conftest import (
    DEFAULT_LOCAL_APP_DB_URL,
    DEFAULT_LOCAL_MIGRATOR_DB_URL,
    assert_no_unsafe_pg_env_overrides,
    assert_safe_test_database_url,
)
from tests.integration.spike_arch_sync_01.prototype import (
    SpikeEntitlementEventModel,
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
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AppSettings, Environment
from travel_partner.core.auth import derive_external_identity_hash
from travel_partner.core.clock import SystemUtcClock
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.models import AuditEventModel, IdempotencyRecordModel
from travel_partner.platform.observability import configure_logging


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


def validate_runtime_database_targets(app_db_url: str, migrator_db_url: str) -> None:
    """Refuse unsafe libpq env redirects and non-test DB URLs before any DB access."""
    assert_no_unsafe_pg_env_overrides()
    assert_safe_test_database_url(app_db_url)
    assert_safe_test_database_url(migrator_db_url)


async def _run_server(args: argparse.Namespace) -> None:
    validate_runtime_database_targets(args.app_db_url, args.migrator_db_url)

    configure_logging(
        level="INFO",
        environment=Environment.LOCAL.value,
        service="travel-partner-api",
    )

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict: dict[str, Any] = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict["kid"] = "arch01-e2e-key-1"
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "RS256"

    jwks_server, jwks_url = _start_jwks_server(jwk_dict)
    issuer = "https://auth.arch01-e2e.travelpartner.test"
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
    sub_a = f"e2e-alpha-{account_a_id.hex[:8]}"
    sub_b = f"e2e-beta-{account_b_id.hex[:8]}"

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
                IdempotencyRecordModel.operation_id.like("arch01-e2e-%")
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
                    "display_label": "E2E User Alpha",
                    "created_at": now,
                },
                {
                    "id": account_b_id,
                    "issuer": issuer,
                    "external_subject": sub_b,
                    "external_identity_hash": derive_external_identity_hash(issuer, sub_b),
                    "display_label": "E2E User Beta",
                    "created_at": now,
                },
            ],
        )
        # Seed a shared trip readable by A and B so the E2E can prove revoke-while-offline.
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
        await conn.execute(
            insert(SpikeEntitlementEventModel),
            [
                {
                    "target_account_id": account_a_id,
                    "scope_id": shared_scope_id,
                    "scope_version": 1,
                    "key_epoch": 1,
                    "status": "ACTIVE",
                    "occurred_at": now,
                },
                {
                    "target_account_id": account_b_id,
                    "scope_id": shared_scope_id,
                    "scope_version": 1,
                    "key_epoch": 1,
                    "status": "ACTIVE",
                    "occurred_at": now,
                },
            ],
        )
        shared_trip = SpikeSyncTripModel(
            id=shared_trip_id,
            owner_account_id=account_a_id,
            scope_id=shared_scope_id,
            title="Shared Ha Long Cruise",
            destination="Ha Long Bay",
            notes="Authorized before revoke",
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )
        await conn.execute(
            insert(SpikeSyncTripModel).values(
                id=shared_trip.id,
                owner_account_id=shared_trip.owner_account_id,
                scope_id=shared_trip.scope_id,
                title=shared_trip.title,
                destination=shared_trip.destination,
                notes=shared_trip.notes,
                version=shared_trip.version,
                deleted_at=None,
                created_at=now,
                updated_at=now,
            )
        )
        await conn.execute(
            insert(SpikeSyncChangeModel).values(
                scope_id=shared_scope_id,
                entity_type="trip",
                entity_id=shared_trip_id,
                change_type="UPSERT",
                entity_version=1,
                origin_operation_id="arch01-e2e-seed-shared",
                payload_json=serialize_trip_dto(shared_trip),
                occurred_at=now,
            )
        )

    def _mint(subject: str) -> str:
        return str(
            jwt.encode(
                {
                    "iss": issuer,
                    "sub": subject,
                    "aud": audience,
                    "iat": int(now.timestamp()),
                    "nbf": int(now.timestamp()),
                    "exp": int((now + timedelta(hours=1)).timestamp()),
                    "scope": "trips:read trips:write",
                },
                private_key,
                algorithm="RS256",
                headers={"kid": "arch01-e2e-key-1"},
            )
        )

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
        clock=SystemUtcClock(),
        authorizer=SyncCommandAuthorizer(),
    )
    app.include_router(
        create_spike_sync_router(session_factory=session_factory, clock=SystemUtcClock())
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
        "token_a": _mint(sub_a),
        "token_b": _mint(sub_b),
        "shared_trip_id": str(shared_trip_id),
        "shared_scope_id": shared_scope_id,
        "admin_secret": admin_secret,
    }
    ready_path = Path(args.ready_file)

    class _ReadySignalingServer(uvicorn.Server):
        async def startup(self, sockets: list[socket.socket] | None = None) -> None:
            await super().startup(sockets=sockets)
            await asyncio.to_thread(
                ready_path.write_text,
                json.dumps(ready_payload, indent=2),
                encoding="utf-8",
            )

    server = _ReadySignalingServer(config)

    @app.post("/_spike/admin/revoke-b")
    async def revoke_b(x_spike_admin: str = Header(default="")) -> dict[str, Any]:
        if not secrets.compare_digest(x_spike_admin, admin_secret):
            raise HTTPException(status_code=403, detail="Forbidden")
        ts = datetime.now(UTC)
        async with migrator_engine.begin() as conn:
            await conn.execute(
                update(SpikeSyncMembershipModel)
                .where(
                    SpikeSyncMembershipModel.scope_id == shared_scope_id,
                    SpikeSyncMembershipModel.account_id == account_b_id,
                )
                .values(status="REVOKED", scope_version=2, key_epoch=2, updated_at=ts)
            )
            await conn.execute(
                insert(SpikeEntitlementEventModel).values(
                    target_account_id=account_b_id,
                    scope_id=shared_scope_id,
                    scope_version=2,
                    key_epoch=2,
                    status="REVOKED",
                    occurred_at=ts,
                )
            )
        return {"revoked": True, "scope_id": shared_scope_id}

    @app.post("/_spike/admin/shutdown")
    async def shutdown(x_spike_admin: str = Header(default="")) -> dict[str, Any]:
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
    parser = argparse.ArgumentParser(description="ARCH-01 live Walking Skeleton server harness.")
    parser.add_argument("--ready-file", required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--app-db-url", default=DEFAULT_LOCAL_APP_DB_URL)
    parser.add_argument("--migrator-db-url", default=DEFAULT_LOCAL_MIGRATOR_DB_URL)
    args = parser.parse_args()
    if sys.platform == "win32":
        asyncio.run(_run_server(args), loop_factory=asyncio.SelectorEventLoop)
    else:
        asyncio.run(_run_server(args))


if __name__ == "__main__":
    main()
