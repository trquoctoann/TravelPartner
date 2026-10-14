from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table, delete, func, insert, select

from travel_partner.core.auth import (
    AuthorizationDecision,
    AuthorizationRequest,
    Principal,
)
from travel_partner.core.clock import FixedClock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.platform.audit import AuditWriter, build_audit_event_for_principal
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.idempotency import (
    CommandExecutionOutput,
    CurrencyCodeStr,
    IdempotencyService,
    MinorAmountStr,
    StrictCommandPayload,
    build_command_fingerprint,
    parse_and_validate_command_payload,
)
from travel_partner.platform.models import (
    AuditEventModel,
    IdempotencyRecordModel,
    OutboxMessageModel,
)
from travel_partner.platform.uow import SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration


class _TestLedgerCommand(StrictCommandPayload):
    label: str
    amount_minor: MinorAmountStr
    currency: CurrencyCodeStr


class _ToggleAuthorizer:
    """Test-only authorizer whose allow/revoke state can be toggled mid-test."""

    def __init__(self, *, allowed: bool = True) -> None:
        self.allowed = allowed
        self.calls: int = 0

    async def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        _ = request
        self.calls += 1
        if self.allowed:
            return AuthorizationDecision(allowed=True, reason="allowed by test fixture")
        return AuthorizationDecision(allowed=False, reason="revoked by test fixture")


async def test_idempotency_replay_cross_device_isolation_mismatch_and_revoked_auth(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    migrator_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    app_engine = create_async_db_engine(
        app_db_url, pool_size=4, max_overflow=0, connect_timeout_seconds=3.0
    )
    session_factory = create_session_factory(app_engine)

    scratch_name = f"_idem_effects_{uuid4().hex[:12]}"
    metadata = MetaData()
    effects_table = Table(
        scratch_name,
        metadata,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("actor_id", String(128), nullable=False),
        Column("operation_id", String(128), nullable=False),
        Column("label", String(64), nullable=False),
        schema="public",
    )

    clock = FixedClock(datetime(2026, 11, 2, 15, 0, tzinfo=UTC))
    service = IdempotencyService(session_factory, clock=clock)
    audit_writer = AuditWriter(clock)
    authorizer = _ToggleAuthorizer(allowed=True)

    actor_a = Principal(issuer="https://idp.example", subject=f"actor-a-{uuid4().hex[:8]}")
    actor_b = Principal(issuer="https://idp.example", subject=f"actor-b-{uuid4().hex[:8]}")
    shared_op = f"op-shared-{uuid4().hex[:10]}"
    exec_count = 0

    payload_json_1 = '{"currency":"vnd","amount_minor":"150000","label":"Đà Lạt ticket"}'
    payload_json_2 = (
        '{\n  "label": "Đà Lạt ticket",\n  "amount_minor": "150000",\n  "currency": "VND"\n}'
    )
    fp_1 = build_command_fingerprint(
        parse_and_validate_command_payload(_TestLedgerCommand, payload_json_1),
        command_type="test.create_effect",
        schema_version="1",
        rule_set_version="r1",
    )
    fp_2 = build_command_fingerprint(
        parse_and_validate_command_payload(_TestLedgerCommand, payload_json_2),
        command_type="test.create_effect",
        schema_version="1",
        rule_set_version="r1",
    )
    assert fp_1 == fp_2

    async def _run_effect(
        uow: SqlAlchemyUnitOfWork,
        *,
        principal: Principal,
        label: str,
    ) -> CommandExecutionOutput:
        nonlocal exec_count
        exec_count += 1
        inserted_id = (
            await uow.session.execute(
                insert(effects_table)
                .values(actor_id=principal.actor_key, operation_id=shared_op, label=label)
                .returning(effects_table.c.id)
            )
        ).scalar_one()
        await audit_writer.record(
            uow.session,
            build_audit_event_for_principal(
                principal,
                action="test.effect.created",
                target_type="test_effect",
                target_id=str(inserted_id),
                before_version=0,
                after_version=1,
                operation_id=shared_op,
                metadata={"command_type": "test.create_effect"},
            ),
        )
        return CommandExecutionOutput(
            status_code=201,
            response_payload={"effect_id": inserted_id, "label": label},
        )

    try:
        async with migrator_engine.begin() as mig_conn:
            await mig_conn.run_sync(metadata.create_all)

        req_a = AuthorizationRequest(principal=actor_a, action="test.write", resource_type="effect")
        req_b = AuthorizationRequest(principal=actor_b, action="test.write", resource_type="effect")

        # 1. First execution for actor A on device-1 creates exactly one effect and one audit row.
        first = await service.execute(
            principal=actor_a,
            authorizer=authorizer,
            authorization_request=req_a,
            operation_id=shared_op,
            fingerprint=fp_1,
            device_id="device-1",
            handler=lambda uow: _run_effect(uow, principal=actor_a, label="Đà Lạt ticket"),
        )
        assert first.replayed is False
        assert first.status_code == 201
        assert exec_count == 1

        # 2. Replay from device-2 with differently ordered equivalent JSON deduplicates cleanly.
        replay = await service.execute(
            principal=actor_a,
            authorizer=authorizer,
            authorization_request=req_a,
            operation_id=shared_op,
            fingerprint=fp_2,
            device_id="device-2",
            handler=lambda uow: _run_effect(uow, principal=actor_a, label="Đà Lạt ticket"),
        )
        assert replay.replayed is True
        assert replay.status_code == 201
        assert replay.response_payload == first.response_payload
        assert exec_count == 1

        # 3. Different actor reusing the same operation_id gets an independent scope.
        other_actor_res = await service.execute(
            principal=actor_b,
            authorizer=authorizer,
            authorization_request=req_b,
            operation_id=shared_op,
            fingerprint=fp_1,
            device_id="device-b",
            handler=lambda uow: _run_effect(uow, principal=actor_b, label="Đà Lạt ticket"),
        )
        assert other_actor_res.replayed is False
        assert other_actor_res.response_payload["effect_id"] != first.response_payload["effect_id"]
        assert exec_count == 2

        # 4. Different command_type, schema_version, rule_set_version, or payload -> 409 mismatch.
        mismatch_fps = [
            build_command_fingerprint(
                parse_and_validate_command_payload(_TestLedgerCommand, payload_json_1),
                command_type="test.other_command",
                schema_version="1",
                rule_set_version="r1",
            ),
            build_command_fingerprint(
                parse_and_validate_command_payload(_TestLedgerCommand, payload_json_1),
                command_type="test.create_effect",
                schema_version="2",
                rule_set_version="r1",
            ),
            build_command_fingerprint(
                parse_and_validate_command_payload(_TestLedgerCommand, payload_json_1),
                command_type="test.create_effect",
                schema_version="1",
                rule_set_version="r2",
            ),
            build_command_fingerprint(
                parse_and_validate_command_payload(
                    _TestLedgerCommand,
                    '{"currency":"VND","amount_minor":"150001","label":"Đà Lạt ticket"}',
                ),
                command_type="test.create_effect",
                schema_version="1",
                rule_set_version="r1",
            ),
        ]
        for bad_fp in mismatch_fps:
            with pytest.raises(AppError) as exc_info:
                await service.execute(
                    principal=actor_a,
                    authorizer=authorizer,
                    authorization_request=req_a,
                    operation_id=shared_op,
                    fingerprint=bad_fp,
                    handler=lambda uow: _run_effect(uow, principal=actor_a, label="never"),
                )
            assert exc_info.value.code == ErrorCode.IDEMPOTENCY_MISMATCH
        assert exec_count == 2

        # 5. Revoking authorization blocks replay and never leaks cached results.
        authorizer.allowed = False
        with pytest.raises(AppError) as revoked_exc:
            await service.execute(
                principal=actor_a,
                authorizer=authorizer,
                authorization_request=req_a,
                operation_id=shared_op,
                fingerprint=fp_1,
                handler=lambda uow: _run_effect(uow, principal=actor_a, label="never"),
            )
        assert revoked_exc.value.code == ErrorCode.FORBIDDEN

        # Verify 180-day retention persisted in PostgreSQL.
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            rec = (
                await uow.session.scalars(
                    select(IdempotencyRecordModel).where(
                        IdempotencyRecordModel.actor_id == actor_a.actor_key,
                        IdempotencyRecordModel.operation_id == shared_op,
                    )
                )
            ).one()
            assert rec.status == "COMPLETED"
            assert rec.expires_at >= rec.created_at + timedelta(days=180)
            assert rec.lock_token is None
    finally:
        try:
            try:
                async with migrator_engine.begin() as mig_conn:
                    await mig_conn.execute(
                        delete(IdempotencyRecordModel).where(
                            IdempotencyRecordModel.operation_id == shared_op
                        )
                    )
                    await mig_conn.execute(
                        delete(AuditEventModel).where(AuditEventModel.operation_id == shared_op)
                    )
            finally:
                async with migrator_engine.begin() as mig_conn:
                    await mig_conn.run_sync(metadata.drop_all)
        finally:
            await app_engine.dispose()
            await migrator_engine.dispose()


async def test_idempotency_real_postgres_races_crash_after_commit_and_stale_lease_fencing(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    migrator_engine = create_async_db_engine(
        migrator_db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    app_engine = create_async_db_engine(
        app_db_url, pool_size=8, max_overflow=0, connect_timeout_seconds=3.0
    )
    session_factory = create_session_factory(app_engine)

    scratch_name = f"_idem_race_{uuid4().hex[:12]}"
    metadata = MetaData()
    effects_table = Table(
        scratch_name,
        metadata,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("operation_id", String(128), nullable=False),
        Column("tag", String(64), nullable=False),
        schema="public",
    )

    clock = FixedClock(datetime(2026, 11, 2, 16, 0, tzinfo=UTC))
    service = IdempotencyService(
        session_factory,
        clock=clock,
        default_in_progress_ttl_seconds=10.0,
    )
    audit_writer = AuditWriter(clock)
    authorizer = _ToggleAuthorizer(allowed=True)
    actor = Principal(issuer="https://idp.example", subject=f"race-actor-{uuid4().hex[:8]}")
    auth_req = AuthorizationRequest(principal=actor, action="test.write", resource_type="effect")

    op_inflight = f"op-inflight-{uuid4().hex[:10]}"
    op_burst = f"op-burst-{uuid4().hex[:10]}"
    op_stale_fence = f"op-fence-{uuid4().hex[:10]}"
    op_lost_response = f"op-lost-{uuid4().hex[:10]}"
    all_ops = [op_inflight, op_burst, op_stale_fence, op_lost_response]

    fp_main = build_command_fingerprint(
        parse_and_validate_command_payload(
            _TestLedgerCommand,
            '{"label":"race","amount_minor":"1000","currency":"USD"}',
        ),
        command_type="test.race_effect",
        schema_version="1",
    )
    fp_other = build_command_fingerprint(
        parse_and_validate_command_payload(
            _TestLedgerCommand,
            '{"label":"different","amount_minor":"2000","currency":"USD"}',
        ),
        command_type="test.race_effect",
        schema_version="1",
    )

    try:
        async with migrator_engine.begin() as mig_conn:
            await mig_conn.run_sync(metadata.create_all)

        # Scenario 1: In-flight duplicate returns retryable 409 IDEMPOTENCY_IN_PROGRESS
        # with Retry-After, while conflicting in-flight payload returns 409 IDEMPOTENCY_MISMATCH.
        entered = asyncio.Event()
        release = asyncio.Event()
        inflight_calls = 0

        async def _blocking_handler(uow: SqlAlchemyUnitOfWork) -> CommandExecutionOutput:
            nonlocal inflight_calls
            inflight_calls += 1
            inserted_id = (
                await uow.session.execute(
                    insert(effects_table)
                    .values(operation_id=op_inflight, tag="primary")
                    .returning(effects_table.c.id)
                )
            ).scalar_one()
            await audit_writer.record(
                uow.session,
                build_audit_event_for_principal(
                    actor,
                    action="test.race.created",
                    target_type="test_effect",
                    target_id=str(inserted_id),
                    operation_id=op_inflight,
                ),
            )
            entered.set()
            await release.wait()
            return CommandExecutionOutput(status_code=201, response_payload={"id": inserted_id})

        primary_task = asyncio.create_task(
            service.execute(
                principal=actor,
                authorizer=authorizer,
                authorization_request=auth_req,
                operation_id=op_inflight,
                fingerprint=fp_main,
                handler=_blocking_handler,
            )
        )
        await entered.wait()

        # Concurrent duplicate with same fingerprint -> retryable IDEMPOTENCY_IN_PROGRESS.
        with pytest.raises(AppError) as in_prog_exc:
            await service.execute(
                principal=actor,
                authorizer=authorizer,
                authorization_request=auth_req,
                operation_id=op_inflight,
                fingerprint=fp_main,
                handler=_blocking_handler,
            )
        assert in_prog_exc.value.code == ErrorCode.IDEMPOTENCY_IN_PROGRESS
        assert in_prog_exc.value.headers == {"Retry-After": "1"}

        # Concurrent duplicate with different payload -> immediate IDEMPOTENCY_MISMATCH.
        with pytest.raises(AppError) as inflight_mismatch_exc:
            await service.execute(
                principal=actor,
                authorizer=authorizer,
                authorization_request=auth_req,
                operation_id=op_inflight,
                fingerprint=fp_other,
                handler=_blocking_handler,
            )
        assert inflight_mismatch_exc.value.code == ErrorCode.IDEMPOTENCY_MISMATCH
        assert inflight_calls == 1

        release.set()
        primary_result = await primary_task
        assert primary_result.replayed is False

        # Retry after primary commits returns exact canonical result without re-executing.
        after_commit_replay = await service.execute(
            principal=actor,
            authorizer=authorizer,
            authorization_request=auth_req,
            operation_id=op_inflight,
            fingerprint=fp_main,
            handler=_blocking_handler,
        )
        assert after_commit_replay.replayed is True
        assert after_commit_replay.response_payload == primary_result.response_payload
        assert inflight_calls == 1

        # Scenario 2: Uncoordinated 8-way concurrent burst -> exactly one business effect.
        burst_calls = 0

        async def _burst_handler(uow: SqlAlchemyUnitOfWork) -> CommandExecutionOutput:
            nonlocal burst_calls
            burst_calls += 1
            await asyncio.sleep(0.02)
            inserted_id = (
                await uow.session.execute(
                    insert(effects_table)
                    .values(operation_id=op_burst, tag="burst")
                    .returning(effects_table.c.id)
                )
            ).scalar_one()
            return CommandExecutionOutput(status_code=200, response_payload={"id": inserted_id})

        async def _burst_caller() -> dict[str, object]:
            for _ in range(10):
                try:
                    res = await service.execute(
                        principal=actor,
                        authorizer=authorizer,
                        authorization_request=auth_req,
                        operation_id=op_burst,
                        fingerprint=fp_main,
                        handler=_burst_handler,
                    )
                    return res.response_payload
                except AppError as exc:
                    if exc.code != ErrorCode.IDEMPOTENCY_IN_PROGRESS:
                        raise
                    await asyncio.sleep(0.01)
            raise AssertionError("Burst caller did not converge to canonical result.")

        burst_outcomes = await asyncio.gather(*(_burst_caller() for _ in range(8)))
        assert burst_calls == 1
        assert len({outcome["id"] for outcome in burst_outcomes}) == 1

        # Scenario 3: Stale lease fencing when attempt 1 stalls past lease_expires_at and attempt 2
        # reclaims and commits — attempt 1 must roll back with zero duplicate writes.
        stale_entered = asyncio.Event()
        stale_release = asyncio.Event()

        async def _stale_handler(uow: SqlAlchemyUnitOfWork) -> CommandExecutionOutput:
            inserted_id = (
                await uow.session.execute(
                    insert(effects_table)
                    .values(operation_id=op_stale_fence, tag="stale-attempt")
                    .returning(effects_table.c.id)
                )
            ).scalar_one()
            await audit_writer.record(
                uow.session,
                build_audit_event_for_principal(
                    actor,
                    action="test.stale.attempt",
                    target_type="test_effect",
                    target_id=str(inserted_id),
                    operation_id=op_stale_fence,
                ),
            )
            stale_entered.set()
            await stale_release.wait()
            return CommandExecutionOutput(status_code=200, response_payload={"id": inserted_id})

        async def _winner_handler(uow: SqlAlchemyUnitOfWork) -> CommandExecutionOutput:
            inserted_id = (
                await uow.session.execute(
                    insert(effects_table)
                    .values(operation_id=op_stale_fence, tag="reclaim-winner")
                    .returning(effects_table.c.id)
                )
            ).scalar_one()
            await audit_writer.record(
                uow.session,
                build_audit_event_for_principal(
                    actor,
                    action="test.reclaim.winner",
                    target_type="test_effect",
                    target_id=str(inserted_id),
                    operation_id=op_stale_fence,
                ),
            )
            return CommandExecutionOutput(status_code=200, response_payload={"id": inserted_id})

        stale_task = asyncio.create_task(
            service.execute(
                principal=actor,
                authorizer=authorizer,
                authorization_request=auth_req,
                operation_id=op_stale_fence,
                fingerprint=fp_main,
                in_progress_ttl_seconds=5.0,
                handler=_stale_handler,
            )
        )
        await stale_entered.wait()

        # Advance clock past the 5s in-progress lease so attempt 2 can reclaim cleanly.
        clock.advance(timedelta(seconds=6))
        winner_res = await service.execute(
            principal=actor,
            authorizer=authorizer,
            authorization_request=auth_req,
            operation_id=op_stale_fence,
            fingerprint=fp_main,
            handler=_winner_handler,
        )
        assert winner_res.replayed is False

        # Release the stalled attempt 1; its fenced UPDATE must match 0 rows and roll back.
        stale_release.set()
        with pytest.raises(AppError) as fence_exc:
            await stale_task
        assert fence_exc.value.code == ErrorCode.IDEMPOTENCY_IN_PROGRESS

        # Verify ONLY the reclaim winner's domain row and audit event exist in PostgreSQL.
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            fence_rows: list[str] = list(
                (
                    await uow.session.scalars(
                        select(effects_table.c.tag).where(
                            effects_table.c.operation_id == op_stale_fence
                        )
                    )
                ).all()
            )
            assert fence_rows == ["reclaim-winner"]

            fence_audits = (
                await uow.session.scalars(
                    select(AuditEventModel.action).where(
                        AuditEventModel.operation_id == op_stale_fence
                    )
                )
            ).all()
            assert fence_audits == ["test.reclaim.winner"]

            burst_count = await uow.session.scalar(
                select(func.count())
                .select_from(effects_table)
                .where(effects_table.c.operation_id == op_burst)
            )
            assert burst_count == 1

        # Scenario 4: Crash-after-commit (caller loses transport response after DB commit).
        lost_calls = 0

        async def _lost_response_handler(uow: SqlAlchemyUnitOfWork) -> CommandExecutionOutput:
            nonlocal lost_calls
            lost_calls += 1
            inserted_id = (
                await uow.session.execute(
                    insert(effects_table)
                    .values(operation_id=op_lost_response, tag="committed-once")
                    .returning(effects_table.c.id)
                )
            ).scalar_one()
            return CommandExecutionOutput(status_code=201, response_payload={"id": inserted_id})

        committed_res = await service.execute(
            principal=actor,
            authorizer=authorizer,
            authorization_request=auth_req,
            operation_id=op_lost_response,
            fingerprint=fp_main,
            handler=_lost_response_handler,
        )
        # Caller never received `committed_res` due to network drop and retries with the same key.
        recovered_res = await service.execute(
            principal=actor,
            authorizer=authorizer,
            authorization_request=auth_req,
            operation_id=op_lost_response,
            fingerprint=fp_main,
            handler=_lost_response_handler,
        )
        assert recovered_res.replayed is True
        assert recovered_res.response_payload == committed_res.response_payload
        assert lost_calls == 1
    finally:
        try:
            try:
                async with migrator_engine.begin() as mig_conn:
                    await mig_conn.execute(
                        delete(IdempotencyRecordModel).where(
                            IdempotencyRecordModel.operation_id.in_(all_ops)
                        )
                    )
                    await mig_conn.execute(
                        delete(AuditEventModel).where(AuditEventModel.operation_id.in_(all_ops))
                    )
                    await mig_conn.execute(
                        delete(OutboxMessageModel).where(
                            OutboxMessageModel.operation_id.in_(all_ops)
                        )
                    )
            finally:
                async with migrator_engine.begin() as mig_conn:
                    await mig_conn.run_sync(metadata.drop_all)
        finally:
            await app_engine.dispose()
            await migrator_engine.dispose()
