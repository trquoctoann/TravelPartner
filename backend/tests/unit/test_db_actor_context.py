from __future__ import annotations

from typing import cast
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from travel_partner.core.auth import ActorType, Principal, derive_external_identity_hash
from travel_partner.platform.uow import DbActorContext, bind_db_actor_context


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
