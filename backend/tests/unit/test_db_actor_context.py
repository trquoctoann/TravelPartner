from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.core.auth import (
    ActorType,
    AuthorizationDecision,
    AuthorizationRequest,
    Principal,
    derive_external_identity_hash,
)
from travel_partner.core.canonical_json import compute_command_fingerprint
from travel_partner.core.clock import FixedClock
from travel_partner.platform.idempotency import CommandExecutionOutput, IdempotencyService
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork, bind_db_actor_context


def test_db_actor_context_from_principal_external_and_account() -> None:
    external_principal = Principal(
        issuer="https://idp.travelpartner.test",
        subject="sub-alpha",
    )
    external_ctx = DbActorContext.from_principal(external_principal)
    expected_hash = derive_external_identity_hash("https://idp.travelpartner.test", "sub-alpha")
    assert external_ctx.actor_type == ActorType.EXTERNAL
    assert external_ctx.account_id is None
    assert external_ctx.external_identity_hash == expected_hash
    assert external_ctx.actor_id == expected_hash

    account_uuid = UUID("11111111-1111-4111-8111-111111111111")
    account_principal = Principal(
        issuer="https://idp.travelpartner.test",
        subject="sub-alpha",
        internal_account_id=str(account_uuid),
    )
    account_ctx = DbActorContext.from_principal(account_principal)
    assert account_ctx.actor_type == ActorType.ACCOUNT
    assert account_ctx.account_id == account_uuid
    assert account_ctx.actor_id == f"acct:{account_uuid}"
    assert account_ctx.external_identity_hash == expected_hash


def test_db_actor_context_rejects_invalid_account_uuid_and_mismatched_invariants() -> None:
    bad_principal = Principal(
        issuer="https://idp.travelpartner.test",
        subject="sub-alpha",
        internal_account_id="not-a-uuid",
    )
    with pytest.raises(ValueError):
        DbActorContext.from_principal(bad_principal)

    with pytest.raises(ValueError, match="account_id must be a UUID"):
        DbActorContext(actor_id="acct:123", actor_type=ActorType.ACCOUNT, account_id=None)

    with pytest.raises(ValueError, match="cannot carry account or external identity"):
        DbActorContext(
            actor_id="sys:worker",
            actor_type=ActorType.SYSTEM,
            account_id=UUID("11111111-1111-4111-8111-111111111111"),
        )

    sys_ctx = DbActorContext.system("worker")
    assert sys_ctx.actor_id == "sys:worker"
    assert sys_ctx.actor_type == ActorType.SYSTEM
    assert sys_ctx.account_id is None
    assert sys_ctx.external_identity_hash is None


async def test_bind_db_actor_context_requires_active_transaction() -> None:
    class _InactiveSession:
        def in_transaction(self) -> bool:
            return False

    ctx = DbActorContext.system("worker")
    with pytest.raises(RuntimeError, match="outside an active database transaction"):
        await bind_db_actor_context(cast(AsyncSession, _InactiveSession()), ctx)


async def test_idempotency_service_rejects_mismatched_actor_context() -> None:
    account_a = UUID("11111111-1111-4111-8111-111111111111")
    account_b = UUID("22222222-2222-4222-8222-222222222222")
    principal_a = Principal(
        issuer="https://idp.travelpartner.test",
        subject="sub-a",
        internal_account_id=str(account_a),
    )
    principal_b = Principal(
        issuer="https://idp.travelpartner.test",
        subject="sub-b",
        internal_account_id=str(account_b),
    )

    class _AllowAuthorizer:
        async def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
            _ = request
            return AuthorizationDecision(allowed=True, reason="Allowed in unit test.")

    async def _never_called(uow: SqlAlchemyUnitOfWork) -> CommandExecutionOutput:
        _ = uow
        raise AssertionError("handler must not execute when actor_context mismatches principal")

    service = IdempotencyService(
        session_factory=cast(async_sessionmaker[AsyncSession], object()),
        clock=FixedClock(datetime(2026, 12, 2, 1, 0, tzinfo=UTC)),
    )
    fingerprint = compute_command_fingerprint(
        command_type="trip.create",
        schema_version="1",
        payload={"entity_id": "trip-1", "title": "Da Lat"},
    )
    with pytest.raises(
        ValueError,
        match=r"actor_context\.actor_id must match principal actor key",
    ):
        await service.execute(
            principal=principal_a,
            authorizer=_AllowAuthorizer(),
            authorization_request=AuthorizationRequest(
                principal=principal_a,
                action="trip.create",
                resource_type="trip",
                resource_id="trip-1",
            ),
            operation_id="op-mismatch-1",
            fingerprint=fingerprint,
            actor_context=DbActorContext.from_principal(principal_b),
            handler=_never_called,
        )


def test_integration_conftest_rejects_unsafe_pg_env_overrides_and_dev_db_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.integration.conftest import (
        DEFAULT_LOCAL_APP_DB_URL,
        assert_no_unsafe_pg_env_overrides,
        assert_safe_test_database_url,
    )

    for env_key, env_val in (
        ("PGHOSTADDR", "10.0.0.5"),
        ("PGSERVICE", "production"),
        ("PGSERVICEFILE", "pg_service.conf"),
    ):
        monkeypatch.setenv(env_key, env_val)
        with pytest.raises(ValueError, match=env_key):
            assert_no_unsafe_pg_env_overrides()
        monkeypatch.delenv(env_key)

    assert_safe_test_database_url(DEFAULT_LOCAL_APP_DB_URL)
    with pytest.raises(ValueError, match="travel_partner_test"):
        assert_safe_test_database_url(
            "postgresql+psycopg://tp_app:secret@127.0.0.1:5432/travel_partner"
        )
