from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, delete, insert, select, update
from sqlalchemy.exc import ProgrammingError

from travel_partner.core.auth import Principal
from travel_partner.core.clock import FixedClock
from travel_partner.platform.audit import AuditWriter, build_audit_event_for_principal
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.models import AuditEventModel
from travel_partner.platform.uow import SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration


async def test_audit_commits_atomically_rolls_back_without_orphans_and_is_append_only(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    migrator_engine = create_async_db_engine(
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

    scratch_name = f"_audit_domain_{uuid4().hex[:12]}"
    metadata = MetaData()
    domain_table = Table(
        scratch_name,
        metadata,
        Column("id", Integer, primary_key=True),
        Column("label", String(64), nullable=False),
        schema="public",
    )

    clock = FixedClock(datetime(2026, 10, 30, 11, 0, tzinfo=UTC))
    writer = AuditWriter(clock)
    principal = Principal(
        issuer="https://auth.example.com",
        subject="subject-audit-1",
        internal_account_id=f"acct-{uuid4().hex[:8]}",
    )
    committed_op = f"op-commit-{uuid4().hex[:10]}"
    rolled_back_op = f"op-rollback-{uuid4().hex[:10]}"
    cancelled_op = f"op-cancel-{uuid4().hex[:10]}"

    try:
        async with migrator_engine.begin() as mig_conn:
            await mig_conn.run_sync(metadata.create_all)

        # 1. Domain write and audit event commit atomically in the same UoW.
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await uow.session.execute(insert(domain_table).values(id=1, label="committed"))
            audit_row = await writer.record(
                uow.session,
                build_audit_event_for_principal(
                    principal,
                    action="test.domain.created",
                    target_type="test_domain",
                    target_id="1",
                    before_version=0,
                    after_version=1,
                    on_behalf_of_actor_id="ghost:member-7",
                    request_id="req-audit-1",
                    operation_id=committed_op,
                    metadata={
                        "changed_fields": ["label"],
                        "reason": "test_create",
                        "passport_number": "P-SENSITIVE-001",
                        "booking_code": "BK-SECRET-99",
                        "signed_url": "https://storage.example/doc?X-Amz-Signature=secret",
                    },
                ),
            )
            committed_audit_id = audit_row.id
            await uow.commit()

        # 2. Exception rollback must leave zero orphan audit rows.
        with pytest.raises(RuntimeError, match="force-audit-rollback"):
            async with SqlAlchemyUnitOfWork(session_factory) as uow:
                await uow.session.execute(insert(domain_table).values(id=2, label="aborted"))
                await writer.record(
                    uow.session,
                    build_audit_event_for_principal(
                        principal,
                        action="test.domain.created",
                        target_type="test_domain",
                        target_id="2",
                        operation_id=rolled_back_op,
                    ),
                )
                raise RuntimeError("force-audit-rollback")

        # 3. Task cancellation before commit must also leave zero orphan audit rows.
        flushed = asyncio.Event()
        hold = asyncio.Event()

        async def _cancelled_audit_tx() -> None:
            async with SqlAlchemyUnitOfWork(session_factory) as uow:
                await uow.session.execute(insert(domain_table).values(id=3, label="cancelled"))
                await writer.record(
                    uow.session,
                    build_audit_event_for_principal(
                        principal,
                        action="test.domain.created",
                        target_type="test_domain",
                        target_id="3",
                        operation_id=cancelled_op,
                    ),
                )
                flushed.set()
                await hold.wait()
                await uow.commit()  # pragma: no cover

        task = asyncio.create_task(_cancelled_audit_tx())
        await flushed.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        # Verify only the committed audit event exists and PII fields were stripped.
        op_ids = [committed_op, rolled_back_op, cancelled_op]
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            rows = (
                await uow.session.scalars(
                    select(AuditEventModel).where(AuditEventModel.operation_id.in_(op_ids))
                )
            ).all()
            assert len(rows) == 1
            persisted = rows[0]
            assert persisted.id == committed_audit_id
            assert persisted.actor_id == principal.actor_key
            assert persisted.actor_type == "account"
            assert persisted.on_behalf_of_actor_id == "ghost:member-7"
            assert persisted.before_version == 0
            assert persisted.after_version == 1
            assert persisted.metadata_json == {
                "changed_fields": ["label"],
                "reason": "test_create",
            }
            assert "passport_number" not in persisted.metadata_json
            assert "booking_code" not in persisted.metadata_json
            assert "signed_url" not in persisted.metadata_json

        # 4. Runtime app role must be denied UPDATE and DELETE on append-only audit_events.
        with pytest.raises(ProgrammingError) as update_exc:
            async with SqlAlchemyUnitOfWork(session_factory) as uow:
                await uow.session.execute(
                    update(AuditEventModel)
                    .where(AuditEventModel.id == committed_audit_id)
                    .values(action="tampered")
                )
        assert isinstance(update_exc.value.orig, psycopg.errors.InsufficientPrivilege)

        with pytest.raises(ProgrammingError) as delete_exc:
            async with SqlAlchemyUnitOfWork(session_factory) as uow:
                await uow.session.execute(
                    delete(AuditEventModel).where(AuditEventModel.id == committed_audit_id)
                )
        assert isinstance(delete_exc.value.orig, psycopg.errors.InsufficientPrivilege)
    finally:
        # Always drop the scratch table even if foundation audit-row cleanup fails.
        try:
            try:
                async with migrator_engine.begin() as mig_conn:
                    await mig_conn.execute(
                        delete(AuditEventModel).where(
                            AuditEventModel.operation_id.in_(
                                [committed_op, rolled_back_op, cancelled_op]
                            )
                        )
                    )
            finally:
                async with migrator_engine.begin() as mig_conn:
                    await mig_conn.run_sync(metadata.drop_all)
        finally:
            await app_engine.dispose()
            await migrator_engine.dispose()
