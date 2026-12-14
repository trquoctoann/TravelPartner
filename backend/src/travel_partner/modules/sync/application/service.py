from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from travel_partner.core.auth import (
    BEARER_CHALLENGE_HEADERS,
    AuthorizationRequest,
    Authorizer,
    Principal,
    derive_external_session_hash,
    require_authorized,
)
from travel_partner.core.canonical_json import CanonicalJsonError, compute_command_fingerprint
from travel_partner.core.clock import Clock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.ports import BookingRefProtector, RedactingBookingRefProtector
from travel_partner.core.preview_tokens import PreviewTokenSigner
from travel_partner.modules.accounts.application.service import (
    SESSION_LAST_SEEN_THROTTLE,
    resolve_authenticated_account_session,
)
from travel_partner.modules.accounts.domain.entities import SessionStatus
from travel_partner.modules.accounts.domain.validators import validate_device_id
from travel_partner.modules.exploration.domain.entities import ROUTE_RULE_SET_VERSION
from travel_partner.modules.itinerary.domain.execution_types import EXECUTION_RULE_SET_VERSION
from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    TIME_RULE_SET_VERSION,
    TzProvider,
)
from travel_partner.modules.sync.application.ports import (
    DuplicateTripIdentifierError,
    SyncIdempotencyCoordinator,
    SyncIdempotentOutput,
    SyncUnitOfWork,
    SyncUnitOfWorkFactory,
)
from travel_partner.modules.sync.application.r1_1_handlers import (
    CommandExecutionContext,
    execute_r1_1_sync_command,
    validate_and_canonicalize_r1_1_command,
)
from travel_partner.modules.sync.application.r1_2_b2_codec import (
    validate_and_canonicalize_b2_command,
)
from travel_partner.modules.sync.application.r1_2_b2_handlers import (
    execute_r1_2_b2_sync_command,
    resolve_b2_command_trip_id,
)
from travel_partner.modules.sync.application.r1_2_b3_codec import (
    parse_boundaries_preview_request,
    validate_and_canonicalize_b3_command,
)
from travel_partner.modules.sync.application.r1_2_b3_handlers import (
    build_trip_boundaries_preview,
    build_trip_cancel_preview,
    execute_r1_2_b3_sync_command,
)
from travel_partner.modules.sync.application.r1_2_b3_hooks import (
    reconcile_trip_lifecycle_outbox,
)
from travel_partner.modules.sync.domain.entities import (
    B3_SYNC_COMMAND_TYPES,
    DEFAULT_SYNC_CHANGES_LIMIT,
    IDEMPOTENCY_RESPONSE_RETENTION_DAYS,
    IDEMPOTENCY_RETENTION_DAYS,
    MAX_OFFLINE_COMMAND_AGE_DAYS,
    MAX_SYNC_CHANGES_LIMIT,
    V1_SYNC_COMMAND_TYPES,
    V3_SYNC_COMMAND_TYPES,
    ZERO_CURSOR,
    AffectedEntityAck,
    AuthorizedScopeState,
    SyncChangesResult,
    SyncChangeType,
    SyncCommandAck,
    SyncCommandType,
    SyncCursor,
    SyncSnapshotResult,
    compute_snapshot_checksum,
    compute_snapshot_checksum_v2,
    compute_snapshot_checksum_v3,
    ensure_command_protocol_version,
    ensure_supported_protocol_version,
)
from travel_partner.modules.trips.domain.entities import (
    LIFECYCLE_RULE_SET_VERSION,
    MembershipRole,
    MembershipStatus,
    Trip,
    TripMembership,
    TripMode,
    TripStatus,
    format_utc_iso,
    project_trip_sync_payload,
    trip_scope_id,
)
from travel_partner.modules.trips.domain.validators import (
    CURRENCY_REGISTRY_VERSION,
    DEFAULT_EXPECTED_TRAVELERS,
    MUTABLE_TRIP_STATUSES_R1,
    validate_base_currency,
    validate_destination_summary,
    validate_expected_travelers,
    validate_optional_trip_timezone,
    validate_trip_notes,
    validate_trip_time_boundaries,
    validate_trip_title,
)


def _validation_error(field: str, code: str, message: str) -> AppError:
    return AppError(
        code=ErrorCode.VALIDATION_ERROR,
        detail="Request validation failed.",
        validation_issues=({"field": field, "code": code, "message": message},),
    )


def _session_revoked() -> AppError:
    return AppError(
        code=ErrorCode.SESSION_REVOKED,
        detail="This authentication session has been revoked.",
        headers=BEARER_CHALLENGE_HEADERS,
        extensions={"session_revoked": True},
    )


def _validate_operation_id(value: str) -> str:
    if not value or value != value.strip() or len(value) > 128:
        raise _validation_error(
            "body.operation_id",
            "value_error",
            "Operation ID must be a non-empty canonical string.",
        )
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise _validation_error(
            "body.operation_id",
            "value_error",
            "Operation ID must not contain control characters.",
        )
    return value


@dataclass(frozen=True, slots=True)
class SyncTripPayloadInput:
    title: str | None = None
    destination_summary: str | None = None
    notes: str | None = None
    base_currency: str | None = None
    expected_travelers: int | None = None
    start_timezone: str | None = None
    end_timezone: str | None = None
    start_at_utc: datetime | None = None
    end_at_utc: datetime | None = None
    provided_fields: frozenset[str] = frozenset()


_V1_SYNC_ENTITY_TYPES: tuple[str, ...] = ("trip",)
_V2_SYNC_ENTITY_TYPES: tuple[str, ...] = (
    "trip",
    "candidate_route",
    "trip_plan",
    "trip_budget",
    "place",
    "wishlist_item",
)
_V3_SYNC_ENTITY_TYPES: tuple[str, ...] = (
    "trip",
    "candidate_route",
    "trip_plan",
    "trip_budget",
    "place",
    "wishlist_item",
    "booking",
    "schedule_item",
    "trip_lodging",
    "checklist_item",
)


@dataclass(frozen=True, slots=True)
class ExecuteSyncCommandInput:
    operation_id: str
    device_id: str
    sync_protocol_version: int
    command_type: SyncCommandType
    entity_id: UUID
    base_version: int | None
    client_created_at: datetime
    payload: SyncTripPayloadInput = SyncTripPayloadInput()
    raw_payload: dict[str, Any] | None = None


class SyncService:
    """Application service for authoritative sync commands, commit-safe changes, and snapshots."""

    def __init__(
        self,
        *,
        uow_factory: SyncUnitOfWorkFactory,
        idempotency_coordinator: SyncIdempotencyCoordinator,
        authorizer: Authorizer,
        clock: Clock,
        preview_token_signer: PreviewTokenSigner | None = None,
        booking_ref_protector: BookingRefProtector | None = None,
        route_rule_set_version: str = ROUTE_RULE_SET_VERSION,
        time_rule_set_version: str = TIME_RULE_SET_VERSION,
        execution_rule_set_version: str = EXECUTION_RULE_SET_VERSION,
        tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    ) -> None:
        self._uow_factory = uow_factory
        self._idempotency = idempotency_coordinator
        self._authorizer = authorizer
        self._clock = clock
        self._preview_signer = (
            preview_token_signer
            if preview_token_signer is not None
            else PreviewTokenSigner.generate()
        )
        self._booking_ref_protector: BookingRefProtector = (
            booking_ref_protector
            if booking_ref_protector is not None
            else RedactingBookingRefProtector()
        )
        self._route_rule_set_version = route_rule_set_version
        self._time_rule_set_version = time_rule_set_version
        self._execution_rule_set_version = execution_rule_set_version
        self._tz_provider = tz_provider

    async def execute_sync_command(
        self,
        principal: Principal,
        command: ExecuteSyncCommandInput,
        *,
        request_id: str | None = None,
        correlation_id: str | None = None,
    ) -> SyncCommandAck:
        ensure_command_protocol_version(command.command_type, command.sync_protocol_version)
        operation_id = _validate_operation_id(command.operation_id)
        device_id = validate_device_id(command.device_id, field="body.device_id")

        if command.client_created_at.tzinfo is None:
            raise _validation_error(
                "body.client_created_at",
                "datetime_parsing",
                "client_created_at must include a timezone offset.",
            )
        client_created_at_utc = command.client_created_at.astimezone(UTC)

        is_v1_trip_cmd = command.command_type in V1_SYNC_COMMAND_TYPES
        is_v3_b3_cmd = command.command_type in B3_SYNC_COMMAND_TYPES
        is_v3_b2_cmd = command.command_type in V3_SYNC_COMMAND_TYPES and not is_v3_b3_cmd
        if is_v1_trip_cmd:
            validated_payload, canonical_payload = self._validate_and_canonicalize_command(command)
            r1_1_canonical: dict[str, Any] | None = None
            rule_set_version = CURRENCY_REGISTRY_VERSION
        elif is_v3_b3_cmd:
            validated_payload = SyncTripPayloadInput()
            r1_1_canonical = validate_and_canonicalize_b3_command(
                command_type=command.command_type,
                entity_id=command.entity_id,
                base_version=command.base_version,
                raw_payload=command.raw_payload if command.raw_payload is not None else {},
            )
            canonical_payload = r1_1_canonical
            rule_set_version = str(
                r1_1_canonical.get("rule_set_version", LIFECYCLE_RULE_SET_VERSION)
            )
        elif is_v3_b2_cmd:
            validated_payload = SyncTripPayloadInput()
            r1_1_canonical = validate_and_canonicalize_b2_command(
                command_type=command.command_type,
                entity_id=command.entity_id,
                base_version=command.base_version,
                raw_payload=command.raw_payload if command.raw_payload is not None else {},
            )
            canonical_payload = r1_1_canonical
            rule_set_version = str(
                r1_1_canonical.get("rule_set_version", EXECUTION_RULE_SET_VERSION)
            )
        else:
            validated_payload = SyncTripPayloadInput()
            r1_1_canonical = validate_and_canonicalize_r1_1_command(
                command_type=command.command_type,
                entity_id=command.entity_id,
                base_version=command.base_version,
                raw_payload=command.raw_payload if command.raw_payload is not None else {},
            )
            canonical_payload = r1_1_canonical
            # Bind idempotency fingerprint to the submitted command's rule version (or stable
            # baseline constant) rather than the live upgraded server rule version so committed
            # commands replay cleanly across server rule-set upgrades, while uncommitted stale
            # intents fail closed with 409 REPREVIEW_REQUIRED inside the handler.
            rule_set_version = (
                str(r1_1_canonical["rule_set_version"])
                if "rule_set_version" in r1_1_canonical
                else ROUTE_RULE_SET_VERSION
            )

        # Pre-check ACTIVE account, ACTIVE signed session, and scope membership BEFORE claiming
        # or replaying any idempotency record (FND-06 + ADR-006 anti-bypass).
        async with self._uow_factory.open_for_principal(principal) as pre_uow:
            auth = await resolve_authenticated_account_session(pre_uow, principal)
            target_trip_id = await self._resolve_command_trip_id(
                pre_uow=pre_uow,
                command=command,
                r1_1_canonical=r1_1_canonical,
            )
            scope_id = trip_scope_id(target_trip_id)
            membership = await pre_uow.sync.get_membership(
                scope_id=scope_id,
                account_id=auth.account.id,
            )
            membership_status = membership.status if membership is not None else None

        if command.command_type != SyncCommandType.TRIP_CREATE and membership_status is None:
            raise AppError(
                code=ErrorCode.NOT_FOUND,
                detail="The requested trip was not found.",
            )

        authorized_owner_id: str | None
        if command.command_type == SyncCommandType.TRIP_CREATE:
            authorized_owner_id = (
                None if membership_status == MembershipStatus.REVOKED else str(auth.account.id)
            )
        else:
            authorized_owner_id = (
                str(auth.account.id) if membership_status == MembershipStatus.ACTIVE else None
            )

        auth_req = AuthorizationRequest(
            principal=auth.principal,
            action=f"sync.command.{command.command_type.value}",
            resource_type="trip",
            resource_id=str(target_trip_id),
            owner_account_id=authorized_owner_id,
        )

        try:
            fingerprint = compute_command_fingerprint(
                command_type=command.command_type.value,
                schema_version=str(command.sync_protocol_version),
                rule_set_version=rule_set_version,
                payload=canonical_payload,
            )
        except CanonicalJsonError as exc:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail="Command payload cannot be canonicalized safely.",
            ) from exc

        fresh_trip_holder: list[Trip] = []
        r1_1_ctx = CommandExecutionContext()
        session_id_claim = principal.session_id
        ext_session_hash = (
            derive_external_session_hash(principal.issuer, session_id_claim)
            if session_id_claim is not None
            else None
        )

        async def _apply_command(domain_uow: SyncUnitOfWork) -> SyncIdempotentOutput:
            now = self._clock.now()
            if (now - client_created_at_utc) > timedelta(days=MAX_OFFLINE_COMMAND_AGE_DAYS):
                raise AppError(
                    code=ErrorCode.SYNC_OPERATION_EXPIRED,
                    detail=(
                        f"Offline command age exceeds the {MAX_OFFLINE_COMMAND_AGE_DAYS}-day "
                        "maximum; perform a fresh snapshot sync."
                    ),
                    extensions={"max_offline_days": MAX_OFFLINE_COMMAND_AGE_DAYS},
                )

            # Re-verify session inside the atomic domain UoW and opportunistically throttle
            # last_seen_at updates (>= 5 min) without causing write amplification.
            if ext_session_hash is None:
                raise _session_revoked()
            live_session = await domain_uow.sessions.get_by_external_hash(
                account_id=auth.account.id,
                external_session_id_hash=ext_session_hash,
            )
            if live_session is None or live_session.status != SessionStatus.ACTIVE:
                raise _session_revoked()
            if (now - live_session.last_seen_at) >= SESSION_LAST_SEEN_THROTTLE:
                touched = await domain_uow.sessions.update_active_metadata(
                    account_id=auth.account.id,
                    session_id=live_session.id,
                    device_id=live_session.device_id,
                    device_label=live_session.device_label,
                    last_seen_at=now,
                    updated_at=now,
                )
                if touched is None:
                    raise _session_revoked()

            if command.command_type == SyncCommandType.TRIP_CREATE:
                return await self._apply_trip_create(
                    domain_uow=domain_uow,
                    auth_principal=auth.principal,
                    account_id=auth.account.id,
                    default_currency=auth.account.preferred_currency,
                    entity_id=command.entity_id,
                    scope_id=scope_id,
                    operation_id=operation_id,
                    device_id=device_id,
                    payload=validated_payload,
                    now=now,
                    request_id=request_id,
                    correlation_id=correlation_id,
                    fresh_trip_holder=fresh_trip_holder,
                )

            if command.command_type == SyncCommandType.TRIP_UPDATE:
                return await self._apply_trip_update(
                    domain_uow=domain_uow,
                    auth_principal=auth.principal,
                    entity_id=command.entity_id,
                    scope_id=scope_id,
                    base_version=command.base_version,
                    operation_id=operation_id,
                    device_id=device_id,
                    payload=validated_payload,
                    now=now,
                    request_id=request_id,
                    correlation_id=correlation_id,
                    fresh_trip_holder=fresh_trip_holder,
                )

            if command.command_type == SyncCommandType.TRIP_DELETE:
                return await self._apply_trip_delete(
                    domain_uow=domain_uow,
                    auth_principal=auth.principal,
                    entity_id=command.entity_id,
                    scope_id=scope_id,
                    base_version=command.base_version,
                    operation_id=operation_id,
                    device_id=device_id,
                    now=now,
                    request_id=request_id,
                    correlation_id=correlation_id,
                    fresh_trip_holder=fresh_trip_holder,
                )

            if r1_1_canonical is None:
                raise RuntimeError("Missing canonical payload for sync command.")
            if is_v3_b3_cmd:
                return await execute_r1_2_b3_sync_command(
                    domain_uow=domain_uow,
                    command_type=command.command_type,
                    auth_principal=auth.principal,
                    account_id=auth.account.id,
                    entity_id=command.entity_id,
                    base_version=command.base_version,
                    canonical=r1_1_canonical,
                    operation_id=operation_id,
                    device_id=device_id,
                    now=now,
                    request_id=request_id,
                    correlation_id=correlation_id,
                    ctx=r1_1_ctx,
                    preview_token_signer=self._preview_signer,
                    tz_provider=self._tz_provider,
                )
            if is_v3_b2_cmd:
                return await execute_r1_2_b2_sync_command(
                    domain_uow=domain_uow,
                    command_type=command.command_type,
                    auth_principal=auth.principal,
                    account_id=auth.account.id,
                    entity_id=command.entity_id,
                    target_trip_id=target_trip_id,
                    base_version=command.base_version,
                    canonical=r1_1_canonical,
                    operation_id=operation_id,
                    now=now,
                    request_id=request_id,
                    correlation_id=correlation_id,
                    ctx=r1_1_ctx,
                    preview_token_signer=self._preview_signer,
                    booking_ref_protector=self._booking_ref_protector,
                    execution_rule_set_version=self._execution_rule_set_version,
                    tz_provider=self._tz_provider,
                )
            return await execute_r1_1_sync_command(
                domain_uow=domain_uow,
                auth_principal=auth.principal,
                trip_id=target_trip_id,
                command_type=command.command_type,
                entity_id=command.entity_id,
                base_version=command.base_version,
                operation_id=operation_id,
                device_id=device_id,
                canonical_payload=r1_1_canonical,
                now=now,
                request_id=request_id,
                correlation_id=correlation_id,
                ctx=r1_1_ctx,
                preview_signer=self._preview_signer,
                route_rule_set_version=self._route_rule_set_version,
                time_rule_set_version=self._time_rule_set_version,
                tz_provider=self._tz_provider,
                sync_protocol_version=command.sync_protocol_version,
            )

        execution = await self._idempotency.execute(
            principal=auth.principal,
            authorizer=self._authorizer,
            authorization_request=auth_req,
            operation_id=operation_id,
            device_id=device_id,
            fingerprint=fingerprint,
            retention_days=IDEMPOTENCY_RETENTION_DAYS,
            response_retention_days=IDEMPOTENCY_RESPONSE_RETENTION_DAYS,
            handler=_apply_command,
        )

        ack_payload = execution.response_payload
        primary_entity_type = str(ack_payload.get("entity_type", "trip"))
        ack_trip_id = UUID(str(ack_payload.get("trip_id", ack_payload["entity_id"])))
        affected_entities: tuple[AffectedEntityAck, ...]

        if fresh_trip_holder:
            server_trip = fresh_trip_holder[0]
            trip_snapshot = (
                server_trip.to_tombstone_dto()
                if server_trip.deleted_at is not None
                else server_trip.to_sync_dto(protocol_version=command.sync_protocol_version)
            )
            affected_entities = (
                AffectedEntityAck(
                    entity_type="trip",
                    entity_id=server_trip.id,
                    scope_id=server_trip.scope_id,
                    committed_version=int(ack_payload["version"]),
                    change_seq=int(ack_payload["change_seq"]),
                    deleted_at=server_trip.deleted_at,
                    snapshot=trip_snapshot,
                ),
            )
        elif r1_1_ctx.trip is not None and r1_1_ctx.affected_entities is not None:
            server_trip = r1_1_ctx.trip
            affected_entities = tuple(r1_1_ctx.affected_entities)
        else:
            # On idempotent replay, load authoritative snapshots under tp_app RLS so
            # idempotency_records never stores user notes or PII while preserving exact
            # committed_version values for dependent-op rebasing.
            async with self._uow_factory.open_for_principal(auth.principal) as read_uow:
                loaded_trip = await read_uow.sync.get_trip_by_id(trip_id=ack_trip_id)
                if loaded_trip is None:
                    raise AppError(
                        code=ErrorCode.NOT_FOUND,
                        detail="The requested trip was not found.",
                    )
                server_trip = loaded_trip
                raw_affected = ack_payload.get("affected_entities")
                if isinstance(raw_affected, list) and raw_affected:
                    hydrated: list[AffectedEntityAck] = []
                    for meta in raw_affected:
                        ent_type = str(meta["entity_type"])
                        ent_id = UUID(str(meta["entity_id"]))
                        ch_seq = int(meta["change_seq"])
                        del_raw = meta.get("deleted_at")
                        del_dt = (
                            datetime.fromisoformat(str(del_raw)).astimezone(UTC)
                            if del_raw is not None
                            else None
                        )
                        snap = await self._hydrate_replayed_snapshot(
                            read_uow=read_uow,
                            entity_type=ent_type,
                            entity_id=ent_id,
                            change_seq=ch_seq,
                            fallback_trip=server_trip,
                            protocol_version=command.sync_protocol_version,
                        )
                        hydrated.append(
                            AffectedEntityAck(
                                entity_type=ent_type,
                                entity_id=ent_id,
                                scope_id=str(meta["scope_id"]),
                                committed_version=int(meta["committed_version"]),
                                change_seq=ch_seq,
                                deleted_at=del_dt,
                                snapshot=snap,
                            )
                        )
                    affected_entities = tuple(hydrated)
                else:
                    trip_snap = (
                        server_trip.to_tombstone_dto()
                        if server_trip.deleted_at is not None
                        else server_trip.to_sync_dto(protocol_version=command.sync_protocol_version)
                    )
                    affected_entities = (
                        AffectedEntityAck(
                            entity_type="trip",
                            entity_id=server_trip.id,
                            scope_id=server_trip.scope_id,
                            committed_version=int(ack_payload["version"]),
                            change_seq=int(ack_payload["change_seq"]),
                            deleted_at=server_trip.deleted_at,
                            snapshot=trip_snap,
                        ),
                    )

        deleted_at_raw = ack_payload.get("deleted_at")
        deleted_at = (
            datetime.fromisoformat(str(deleted_at_raw)).astimezone(UTC)
            if deleted_at_raw is not None
            else None
        )
        applied_at = datetime.fromisoformat(str(ack_payload["applied_at"])).astimezone(UTC)
        # Per plan §4.1: 201 on fresh create, 200 on update/delete/replay.
        http_status = 200 if execution.replayed else execution.status_code

        return SyncCommandAck(
            operation_id=str(ack_payload["operation_id"]),
            replayed=execution.replayed,
            status_code=http_status,
            entity_id=UUID(str(ack_payload["entity_id"])),
            scope_id=str(ack_payload["scope_id"]),
            version=int(ack_payload["version"]),
            change_seq=int(ack_payload["change_seq"]),
            deleted_at=deleted_at,
            server_trip=server_trip,
            applied_at=applied_at,
            entity_type=primary_entity_type,
            affected_entities=affected_entities,
        )

    async def _resolve_command_trip_id(
        self,
        *,
        pre_uow: SyncUnitOfWork,
        command: ExecuteSyncCommandInput,
        r1_1_canonical: dict[str, Any] | None,
    ) -> UUID:
        if command.command_type in B3_SYNC_COMMAND_TYPES:
            return command.entity_id
        if command.command_type in V3_SYNC_COMMAND_TYPES:
            if r1_1_canonical is None:
                raise RuntimeError("Missing canonical payload for R1.2-B2 sync command.")
            return await resolve_b2_command_trip_id(
                pre_uow,
                command_type=command.command_type,
                entity_id=command.entity_id,
                canonical=r1_1_canonical,
            )
        if command.command_type in {
            SyncCommandType.TRIP_CREATE,
            SyncCommandType.TRIP_UPDATE,
            SyncCommandType.TRIP_DELETE,
            SyncCommandType.TRIP_FINALIZE_ROUTE,
            SyncCommandType.TRIP_START_KNOWN_ROUTE,
            SyncCommandType.TRIP_RETURN_TO_EXPLORING,
        }:
            return command.entity_id
        if command.command_type == SyncCommandType.ROUTE_CREATE:
            if r1_1_canonical is None:
                raise RuntimeError("Missing canonical payload for route.create command.")
            return UUID(str(r1_1_canonical["trip_id"]))
        if command.command_type in {
            SyncCommandType.BUDGET_CONFIRM_INITIAL_BASELINE,
            SyncCommandType.BUDGET_ESTIMATE_UPSERT,
        }:
            budget = await pre_uow.finance.get_budget_state_by_id(budget_id=command.entity_id)
            if budget is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested trip budget state was not found.",
                )
            return budget.trip_id
        if command.command_type in {
            SyncCommandType.PLAN_STRUCTURE_APPLY,
            SyncCommandType.PLAN_DATES_MATERIALIZE,
            SyncCommandType.PLAN_TRANSIT_SELECT_OPTION,
            SyncCommandType.PLAN_BOUNDARY_TRANSIT_SET,
        }:
            plan = await pre_uow.itinerary.get_plan_by_id(plan_id=command.entity_id)
            if plan is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested trip plan was not found.",
                )
            return plan.trip_id
        if command.command_type == SyncCommandType.PLACE_CREATE_MANUAL:
            if r1_1_canonical is None:
                raise RuntimeError("Missing canonical payload for place.create_manual command.")
            return UUID(str(r1_1_canonical["trip_id"]))
        if command.command_type == SyncCommandType.WISHLIST_UPSERT:
            if command.base_version is None or command.base_version == 0:
                if r1_1_canonical is None:
                    raise RuntimeError("Missing canonical payload for wishlist.upsert create.")
                return UUID(str(r1_1_canonical["trip_id"]))
            wl_item = await pre_uow.places.get_wishlist_item_by_id(
                wishlist_item_id=command.entity_id
            )
            if wl_item is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested wishlist item was not found.",
                )
            return wl_item.trip_id
        if command.command_type in {
            SyncCommandType.WISHLIST_REMOVE,
            SyncCommandType.WISHLIST_OVERRIDE_HOURS,
        }:
            wl_item = await pre_uow.places.get_wishlist_item_by_id(
                wishlist_item_id=command.entity_id
            )
            if wl_item is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested wishlist item was not found.",
                )
            return wl_item.trip_id
        route = await pre_uow.exploration.get_route_by_id(route_id=command.entity_id)
        if route is None:
            raise AppError(
                code=ErrorCode.NOT_FOUND,
                detail="The requested candidate route was not found.",
            )
        return route.trip_id

    async def _hydrate_replayed_snapshot(
        self,
        *,
        read_uow: SyncUnitOfWork,
        entity_type: str,
        entity_id: UUID,
        change_seq: int,
        fallback_trip: Trip,
        protocol_version: int = 1,
    ) -> dict[str, Any]:
        change = await read_uow.sync.get_sync_change_by_seq(change_seq=change_seq)
        if change is not None:
            raw = dict(change.payload_json)
            if entity_type == "trip" and change.change_type == SyncChangeType.UPSERT:
                return project_trip_sync_payload(raw, protocol_version=protocol_version)
            return raw
        if entity_type == "trip":
            return (
                fallback_trip.to_tombstone_dto()
                if fallback_trip.deleted_at is not None
                else fallback_trip.to_sync_dto(protocol_version=protocol_version)
            )
        if entity_type == "candidate_route":
            route = await read_uow.exploration.get_route_by_id(route_id=entity_id)
            if route is not None:
                return (
                    route.to_tombstone_dto()
                    if route.deleted_at is not None
                    else route.to_sync_dto()
                )
        if entity_type == "trip_plan":
            plan = await read_uow.itinerary.get_plan_by_id(plan_id=entity_id)
            if plan is not None:
                return plan.to_sync_dto()
        if entity_type == "trip_budget":
            budget = await read_uow.finance.get_budget_state_by_id(budget_id=entity_id)
            if budget is not None:
                return budget.to_sync_dto()
        if entity_type == "place":
            place = await read_uow.places.get_place_by_id(place_id=entity_id)
            if place is not None:
                return (
                    place.to_tombstone_dto()
                    if place.deleted_at is not None
                    else place.to_sync_dto()
                )
        if entity_type == "wishlist_item":
            wl = await read_uow.places.get_wishlist_item_by_id(wishlist_item_id=entity_id)
            if wl is not None:
                return wl.to_tombstone_dto() if wl.deleted_at is not None else wl.to_sync_dto()
        if entity_type == "booking":
            bk = await read_uow.itinerary.get_booking_by_id(booking_id=entity_id)
            if bk is not None:
                return bk.to_tombstone_dto() if bk.deleted_at is not None else bk.to_sync_dto()
        if entity_type == "schedule_item":
            si = await read_uow.itinerary.get_schedule_item_by_id(item_id=entity_id)
            if si is not None:
                return si.to_tombstone_dto() if si.deleted_at is not None else si.to_sync_dto()
        if entity_type == "trip_lodging":
            lg = await read_uow.itinerary.get_lodging_by_id(lodging_id=entity_id)
            if lg is not None:
                return lg.to_tombstone_dto() if lg.deleted_at is not None else lg.to_sync_dto()
        if entity_type == "checklist_item":
            cl = await read_uow.execution.get_checklist_item_by_id(item_id=entity_id)
            if cl is not None:
                return cl.to_tombstone_dto() if cl.deleted_at is not None else cl.to_sync_dto()
        return {}

    async def preview_trip_cancel(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
    ) -> dict[str, Any]:
        """Execute a strictly read-only Phase-1 trip cancellation impact preview."""
        async with self._uow_factory.open_repeatable_read_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="trip.cancel.preview",
                    resource_type="trip",
                    resource_id=str(trip_id),
                    owner_account_id=str(auth.account.id),
                ),
            )
            membership = await uow.sync.get_membership(
                scope_id=trip_scope_id(trip_id),
                account_id=auth.account.id,
            )
            trip = await uow.sync.get_trip_by_id(trip_id=trip_id)
            if (
                trip is None
                or trip.deleted_at is not None
                or trip.owner_account_id != auth.account.id
                or membership is None
                or membership.status != MembershipStatus.ACTIVE
            ):
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested trip was not found.",
                )
            impact, token, expires_at = await build_trip_cancel_preview(
                uow,
                account_id=auth.account.id,
                trip=trip,
                now=self._clock.now(),
                preview_token_signer=self._preview_signer,
            )
            return impact.to_serialized_dict(preview_token=token, expires_at_utc=expires_at)

    async def preview_trip_boundaries(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
        raw_proposal: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute a strictly read-only Phase-1 trip boundary impact preview."""
        parsed_bounds, provided_fields = parse_boundaries_preview_request(
            raw_proposal, field="body"
        )
        async with self._uow_factory.open_repeatable_read_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="trip.boundaries.preview",
                    resource_type="trip",
                    resource_id=str(trip_id),
                    owner_account_id=str(auth.account.id),
                ),
            )
            membership = await uow.sync.get_membership(
                scope_id=trip_scope_id(trip_id),
                account_id=auth.account.id,
            )
            trip = await uow.sync.get_trip_by_id(trip_id=trip_id)
            if (
                trip is None
                or trip.deleted_at is not None
                or trip.owner_account_id != auth.account.id
                or membership is None
                or membership.status != MembershipStatus.ACTIVE
            ):
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested trip was not found.",
                )
            impact, token, expires_at = await build_trip_boundaries_preview(
                uow,
                account_id=auth.account.id,
                trip=trip,
                parsed_bounds=parsed_bounds,
                provided_fields=provided_fields,
                now=self._clock.now(),
                preview_token_signer=self._preview_signer,
                tz_provider=self._tz_provider,
            )
            return impact.to_serialized_dict(preview_token=token, expires_at_utc=expires_at)

    async def pull_sync_changes(
        self,
        principal: Principal,
        *,
        cursor: str = "0:0",
        control_cursor: str = "0:0",
        limit: int = DEFAULT_SYNC_CHANGES_LIMIT,
        protocol_version: int = 1,
    ) -> SyncChangesResult:
        ensure_supported_protocol_version(protocol_version)
        if isinstance(limit, bool) or not (1 <= limit <= MAX_SYNC_CHANGES_LIMIT):
            raise _validation_error(
                "query.limit",
                "value_error",
                "Limit must be between 1 and 200.",
            )
        req_cursor, is_foreign_upgrade_cursor = SyncCursor.parse_for_protocol(
            cursor,
            protocol_version=protocol_version,
            field_name="cursor",
        )
        req_control_cursor = SyncCursor.parse(control_cursor, field_name="control_cursor")
        entity_types = (
            _V1_SYNC_ENTITY_TYPES
            if protocol_version == 1
            else (_V2_SYNC_ENTITY_TYPES if protocol_version == 2 else _V3_SYNC_ENTITY_TYPES)
        )

        async with self._uow_factory.open_repeatable_read_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="sync.changes.read",
                    resource_type="sync_feed",
                    resource_id=str(auth.account.id),
                    owner_account_id=str(auth.account.id),
                ),
            )

            safe_xmin = await uow.sync.get_snapshot_xmin()
            control_rows = await uow.sync.list_entitlement_events_since(
                safe_xmin=safe_xmin,
                after_cursor=req_control_cursor,
            )
            next_control_cursor = (
                control_rows[-1].control_cursor if control_rows else req_control_cursor.format()
            )

            min_retained_cursor = await uow.sync.get_min_retained_cursor()
            if is_foreign_upgrade_cursor or req_cursor < min_retained_cursor:
                if is_foreign_upgrade_cursor:
                    detail = (
                        "Lower-version cursor cannot be reused on sync protocol "
                        f"v{protocol_version}; process entitlement_events and fetch a consistent "
                        f"v{protocol_version} snapshot."
                    )
                else:
                    detail = (
                        "Requested sync cursor is older than server change retention; "
                        "process entitlement_events and fetch a consistent snapshot."
                    )
                raise AppError(
                    code=ErrorCode.SYNC_CURSOR_EXPIRED,
                    detail=detail,
                    extensions={
                        "min_retained_cursor": min_retained_cursor.format_for_protocol(
                            protocol_version
                        ),
                        "resync_required": True,
                        "entitlement_events": [ev.to_wire_dict() for ev in control_rows],
                        "next_control_cursor": next_control_cursor,
                    },
                )

            change_rows = await uow.sync.list_sync_changes_since(
                safe_xmin=safe_xmin,
                after_cursor=req_cursor,
                limit=limit + 1,
                entity_types=entity_types,
            )

        has_more = len(change_rows) > limit
        page = change_rows[:limit]
        next_cursor = (
            page[-1].cursor_for_protocol(protocol_version)
            if page
            else req_cursor.format_for_protocol(protocol_version)
        )
        return SyncChangesResult(
            protocol_version=protocol_version,
            entitlement_events=control_rows,
            next_control_cursor=next_control_cursor,
            changes=page,
            next_cursor=next_cursor,
            has_more=has_more,
            server_time=self._clock.now(),
        )

    async def get_sync_snapshot(
        self,
        principal: Principal,
        *,
        protocol_version: int = 1,
    ) -> SyncSnapshotResult:
        ensure_supported_protocol_version(protocol_version)
        entity_types = (
            _V1_SYNC_ENTITY_TYPES
            if protocol_version == 1
            else (_V2_SYNC_ENTITY_TYPES if protocol_version == 2 else _V3_SYNC_ENTITY_TYPES)
        )

        async with self._uow_factory.open_repeatable_read_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="sync.snapshot.read",
                    resource_type="sync_feed",
                    resource_id=str(auth.account.id),
                    owner_account_id=str(auth.account.id),
                ),
            )

            safe_xmin = await uow.sync.get_snapshot_xmin()
            min_retained_cursor = await uow.sync.get_min_retained_cursor()
            visible_safe_cursor = await uow.sync.get_latest_safe_change_cursor(
                safe_xmin=safe_xmin,
                entity_types=entity_types,
            )
            effective_min_cursor = (
                min_retained_cursor if min_retained_cursor.xid < safe_xmin else ZERO_CURSOR
            )
            snapshot_cursor = max(visible_safe_cursor, effective_min_cursor).format_for_protocol(
                protocol_version
            )

            latest_control_cursor = (
                await uow.sync.get_latest_safe_control_cursor(safe_xmin=safe_xmin)
            ).format()

            memberships = await uow.sync.list_active_memberships(account_id=auth.account.id)
            authorized_scopes = [
                AuthorizedScopeState(
                    scope_id=m.scope_id,
                    scope_version=m.scope_version,
                    key_epoch=m.key_epoch,
                )
                for m in memberships
            ]

            all_trips = await uow.sync.list_visible_trips()
            items = [trip for trip in all_trips if trip.deleted_at is None]
            tombstones = [trip for trip in all_trips if trip.deleted_at is not None]

            if protocol_version >= 2:
                all_routes = await uow.exploration.list_visible_routes()
                active_routes = [r for r in all_routes if r.deleted_at is None]
                route_tombstones = [r for r in all_routes if r.deleted_at is not None]
                trip_plans = await uow.itinerary.list_visible_plans()
                trip_budgets = await uow.finance.list_visible_budget_states()
                all_places = await uow.places.list_visible_places()
                active_places = [p for p in all_places if p.deleted_at is None]
                all_wishlist = await uow.places.list_visible_wishlist_items()
                active_wishlist = [w for w in all_wishlist if w.deleted_at is None]
                wishlist_tombstones = [w for w in all_wishlist if w.deleted_at is not None]
            else:
                active_routes = None
                route_tombstones = None
                trip_plans = None
                trip_budgets = None
                active_places = None
                active_wishlist = None
                wishlist_tombstones = None

            if protocol_version >= 3:
                all_bookings = await uow.itinerary.list_visible_bookings()
                active_bookings = [bk for bk in all_bookings if bk.deleted_at is None]
                booking_tombstones = [bk for bk in all_bookings if bk.deleted_at is not None]
                all_schedule_items = await uow.itinerary.list_visible_schedule_items()
                active_schedule_items = [si for si in all_schedule_items if si.deleted_at is None]
                schedule_item_tombstones = [
                    si for si in all_schedule_items if si.deleted_at is not None
                ]
                all_lodgings = await uow.itinerary.list_visible_lodgings()
                active_lodgings = [lg for lg in all_lodgings if lg.deleted_at is None]
                lodging_tombstones = [lg for lg in all_lodgings if lg.deleted_at is not None]
                all_checklist = await uow.execution.list_visible_checklist_items()
                active_checklist = [cl for cl in all_checklist if cl.deleted_at is None]
                checklist_tombstones = [cl for cl in all_checklist if cl.deleted_at is not None]
            else:
                active_bookings = None
                booking_tombstones = None
                active_schedule_items = None
                schedule_item_tombstones = None
                active_lodgings = None
                lodging_tombstones = None
                active_checklist = None
                checklist_tombstones = None

        if protocol_version == 1:
            checksum = compute_snapshot_checksum(
                snapshot_cursor=snapshot_cursor,
                authorized_scopes=[scope.to_wire_dict() for scope in authorized_scopes],
                items=[trip.to_sync_dto() for trip in items],
                tombstones=[trip.to_tombstone_dto() for trip in tombstones],
            )
        elif protocol_version == 2:
            if (
                active_routes is None
                or route_tombstones is None
                or trip_plans is None
                or trip_budgets is None
                or active_places is None
                or active_wishlist is None
                or wishlist_tombstones is None
            ):
                raise RuntimeError("Missing v2 entity collections for snapshot checksum.")
            checksum = compute_snapshot_checksum_v2(
                snapshot_cursor=snapshot_cursor,
                authorized_scopes=[scope.to_wire_dict() for scope in authorized_scopes],
                items=[trip.to_sync_dto() for trip in items],
                tombstones=[trip.to_tombstone_dto() for trip in tombstones],
                candidate_routes=[r.to_sync_dto() for r in active_routes],
                candidate_route_tombstones=[r.to_tombstone_dto() for r in route_tombstones],
                trip_plans=[p.to_sync_dto() for p in trip_plans],
                trip_budgets=[b.to_sync_dto() for b in trip_budgets],
                places=[p.to_sync_dto() for p in active_places],
                wishlist_items=[w.to_sync_dto() for w in active_wishlist],
                wishlist_item_tombstones=[w.to_tombstone_dto() for w in wishlist_tombstones],
            )
        else:
            if (
                active_routes is None
                or route_tombstones is None
                or trip_plans is None
                or trip_budgets is None
                or active_places is None
                or active_wishlist is None
                or wishlist_tombstones is None
                or active_bookings is None
                or booking_tombstones is None
                or active_schedule_items is None
                or schedule_item_tombstones is None
                or active_lodgings is None
                or lodging_tombstones is None
                or active_checklist is None
                or checklist_tombstones is None
            ):
                raise RuntimeError("Missing v3 entity collections for snapshot checksum.")
            checksum = compute_snapshot_checksum_v3(
                snapshot_cursor=snapshot_cursor,
                authorized_scopes=[scope.to_wire_dict() for scope in authorized_scopes],
                items=[trip.to_v3_sync_dto() for trip in items],
                tombstones=[trip.to_tombstone_dto() for trip in tombstones],
                candidate_routes=[r.to_sync_dto() for r in active_routes],
                candidate_route_tombstones=[r.to_tombstone_dto() for r in route_tombstones],
                trip_plans=[p.to_sync_dto() for p in trip_plans],
                trip_budgets=[b.to_sync_dto() for b in trip_budgets],
                places=[p.to_sync_dto() for p in active_places],
                wishlist_items=[w.to_sync_dto() for w in active_wishlist],
                wishlist_item_tombstones=[w.to_tombstone_dto() for w in wishlist_tombstones],
                bookings=[bk.to_sync_dto() for bk in active_bookings],
                booking_tombstones=[bk.to_tombstone_dto() for bk in booking_tombstones],
                schedule_items=[si.to_sync_dto() for si in active_schedule_items],
                schedule_item_tombstones=[si.to_tombstone_dto() for si in schedule_item_tombstones],
                trip_lodgings=[lg.to_sync_dto() for lg in active_lodgings],
                trip_lodging_tombstones=[lg.to_tombstone_dto() for lg in lodging_tombstones],
                checklist_items=[cl.to_sync_dto() for cl in active_checklist],
                checklist_item_tombstones=[cl.to_tombstone_dto() for cl in checklist_tombstones],
            )

        return SyncSnapshotResult(
            protocol_version=protocol_version,
            snapshot_cursor=snapshot_cursor,
            latest_control_cursor=latest_control_cursor,
            authorized_scopes=authorized_scopes,
            items=items,
            tombstones=tombstones,
            checksum_sha256=checksum,
            generated_at=self._clock.now(),
            candidate_routes=active_routes,
            candidate_route_tombstones=route_tombstones,
            trip_plans=trip_plans,
            trip_budgets=trip_budgets,
            places=active_places,
            wishlist_items=active_wishlist,
            wishlist_item_tombstones=wishlist_tombstones,
            bookings=active_bookings,
            booking_tombstones=booking_tombstones,
            schedule_items=active_schedule_items,
            schedule_item_tombstones=schedule_item_tombstones,
            trip_lodgings=active_lodgings,
            trip_lodging_tombstones=lodging_tombstones,
            checklist_items=active_checklist,
            checklist_item_tombstones=checklist_tombstones,
        )

    def _validate_and_canonicalize_command(
        self,
        command: ExecuteSyncCommandInput,
    ) -> tuple[SyncTripPayloadInput, dict[str, Any]]:
        payload = command.payload
        if command.command_type == SyncCommandType.TRIP_DELETE:
            if command.base_version is None or command.base_version < 1:
                raise _validation_error(
                    "body.base_version",
                    "greater_than_equal",
                    "base_version >= 1 is required for trip.delete.",
                )
            if payload.provided_fields:
                raise _validation_error(
                    "body.payload",
                    "extra_forbidden",
                    "trip.delete must not supply trip mutation fields.",
                )
            return payload, {
                "base_version": command.base_version,
                "entity_id": str(command.entity_id),
            }

        if command.command_type == SyncCommandType.TRIP_CREATE:
            if command.base_version is not None and command.base_version != 0:
                raise _validation_error(
                    "body.base_version",
                    "value_error",
                    "trip.create must omit base_version or set it to 0.",
                )
            if payload.title is None:
                raise _validation_error("body.payload.title", "missing", "Field is required.")
            if payload.destination_summary is None:
                raise _validation_error(
                    "body.payload.destination_summary",
                    "missing",
                    "Field is required.",
                )
            title = validate_trip_title(payload.title)
            destination_summary = validate_destination_summary(payload.destination_summary)
            notes = validate_trip_notes(payload.notes if payload.notes is not None else "")
            base_currency = (
                validate_base_currency(payload.base_currency)
                if payload.base_currency is not None
                else None
            )
            expected_travelers = (
                validate_expected_travelers(payload.expected_travelers)
                if payload.expected_travelers is not None
                else DEFAULT_EXPECTED_TRAVELERS
            )
            start_tz = validate_optional_trip_timezone(
                payload.start_timezone,
                field="body.payload.start_timezone",
            )
            end_tz = validate_optional_trip_timezone(
                payload.end_timezone,
                field="body.payload.end_timezone",
            )
            start_at_utc, end_at_utc = validate_trip_time_boundaries(
                payload.start_at_utc,
                payload.end_at_utc,
            )
            validated = SyncTripPayloadInput(
                title=title,
                destination_summary=destination_summary,
                notes=notes,
                base_currency=base_currency,
                expected_travelers=expected_travelers,
                start_timezone=start_tz,
                end_timezone=end_tz,
                start_at_utc=start_at_utc,
                end_at_utc=end_at_utc,
                provided_fields=payload.provided_fields,
            )
            return validated, {
                "base_currency": base_currency,
                "base_version": command.base_version,
                "destination_summary": destination_summary,
                "end_at_utc": format_utc_iso(end_at_utc) if end_at_utc is not None else None,
                "end_timezone": end_tz,
                "entity_id": str(command.entity_id),
                "expected_travelers": expected_travelers,
                "notes": notes,
                "start_at_utc": format_utc_iso(start_at_utc) if start_at_utc is not None else None,
                "start_timezone": start_tz,
                "title": title,
            }

        # SyncCommandType.TRIP_UPDATE
        if command.base_version is None or command.base_version < 1:
            raise _validation_error(
                "body.base_version",
                "greater_than_equal",
                "base_version >= 1 is required for trip.update.",
            )
        if not payload.provided_fields:
            raise _validation_error(
                "body.payload",
                "value_error",
                "At least one updatable trip field must be provided.",
            )

        canonical: dict[str, Any] = {
            "base_version": command.base_version,
            "entity_id": str(command.entity_id),
        }
        title_opt: str | None = None
        if "title" in payload.provided_fields:
            if payload.title is None:
                raise _validation_error(
                    "body.payload.title", "string_type", "Value must be a string."
                )
            title_opt = validate_trip_title(payload.title)
            canonical["title"] = title_opt

        dest_opt: str | None = None
        if "destination_summary" in payload.provided_fields:
            if payload.destination_summary is None:
                raise _validation_error(
                    "body.payload.destination_summary",
                    "string_type",
                    "Value must be a string.",
                )
            dest_opt = validate_destination_summary(payload.destination_summary)
            canonical["destination_summary"] = dest_opt

        notes_opt: str | None = None
        if "notes" in payload.provided_fields:
            if payload.notes is None:
                raise _validation_error(
                    "body.payload.notes", "string_type", "Value must be a string."
                )
            notes_opt = validate_trip_notes(payload.notes)
            canonical["notes"] = notes_opt

        ccy_opt: str | None = None
        if "base_currency" in payload.provided_fields:
            if payload.base_currency is None:
                raise _validation_error(
                    "body.payload.base_currency",
                    "string_type",
                    "Value must be a string.",
                )
            ccy_opt = validate_base_currency(payload.base_currency)
            canonical["base_currency"] = ccy_opt

        travelers_opt: int | None = None
        if "expected_travelers" in payload.provided_fields:
            if payload.expected_travelers is None:
                raise _validation_error(
                    "body.payload.expected_travelers",
                    "int_type",
                    "Value must be an integer.",
                )
            travelers_opt = validate_expected_travelers(payload.expected_travelers)
            canonical["expected_travelers"] = travelers_opt

        start_tz_opt: str | None = None
        if "start_timezone" in payload.provided_fields:
            start_tz_opt = validate_optional_trip_timezone(
                payload.start_timezone,
                field="body.payload.start_timezone",
            )
            canonical["start_timezone"] = start_tz_opt

        end_tz_opt: str | None = None
        if "end_timezone" in payload.provided_fields:
            end_tz_opt = validate_optional_trip_timezone(
                payload.end_timezone,
                field="body.payload.end_timezone",
            )
            canonical["end_timezone"] = end_tz_opt

        start_at_opt: datetime | None = None
        if "start_at_utc" in payload.provided_fields:
            start_at_opt, _ = validate_trip_time_boundaries(payload.start_at_utc, None)
            canonical["start_at_utc"] = (
                format_utc_iso(start_at_opt) if start_at_opt is not None else None
            )

        end_at_opt: datetime | None = None
        if "end_at_utc" in payload.provided_fields:
            _, end_at_opt = validate_trip_time_boundaries(None, payload.end_at_utc)
            canonical["end_at_utc"] = format_utc_iso(end_at_opt) if end_at_opt is not None else None

        if "start_at_utc" in payload.provided_fields and "end_at_utc" in payload.provided_fields:
            validate_trip_time_boundaries(start_at_opt, end_at_opt)

        validated = SyncTripPayloadInput(
            title=title_opt,
            destination_summary=dest_opt,
            notes=notes_opt,
            base_currency=ccy_opt,
            expected_travelers=travelers_opt,
            start_timezone=start_tz_opt,
            end_timezone=end_tz_opt,
            start_at_utc=start_at_opt,
            end_at_utc=end_at_opt,
            provided_fields=payload.provided_fields,
        )
        return validated, canonical

    async def _apply_trip_create(
        self,
        *,
        domain_uow: SyncUnitOfWork,
        auth_principal: Principal,
        account_id: UUID,
        default_currency: str,
        entity_id: UUID,
        scope_id: str,
        operation_id: str,
        device_id: str,
        payload: SyncTripPayloadInput,
        now: datetime,
        request_id: str | None,
        correlation_id: str | None,
        fresh_trip_holder: list[Trip],
    ) -> SyncIdempotentOutput:
        existing = await domain_uow.sync.get_trip_for_update(trip_id=entity_id)
        if existing is not None:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip already exists on the server.",
                extensions={
                    "server_version": existing.version,
                    "server_snapshot": existing.to_sync_dto(),
                },
            )

        effective_currency = (
            payload.base_currency if payload.base_currency is not None else default_currency
        )
        new_trip = Trip(
            id=entity_id,
            owner_account_id=account_id,
            scope_id=scope_id,
            mode=TripMode.SOLO,
            status=TripStatus.EXPLORING,
            title=payload.title or "",
            destination_summary=payload.destination_summary or "",
            notes=payload.notes if payload.notes is not None else "",
            base_currency=effective_currency,
            currency_registry_version=CURRENCY_REGISTRY_VERSION,
            expected_travelers=(
                payload.expected_travelers
                if payload.expected_travelers is not None
                else DEFAULT_EXPECTED_TRAVELERS
            ),
            start_timezone=payload.start_timezone,
            end_timezone=payload.end_timezone,
            start_at_utc=payload.start_at_utc,
            end_at_utc=payload.end_at_utc,
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )
        new_membership = TripMembership(
            scope_id=scope_id,
            account_id=account_id,
            trip_id=entity_id,
            role=MembershipRole.OWNER,
            status=MembershipStatus.ACTIVE,
            scope_version=1,
            key_epoch=1,
            created_at=now,
            updated_at=now,
        )

        # Strict topological insert order satisfying composite ownership FK & acyclic RLS DAG:
        # 1. trips (INSERT ... RETURNING) -> 2. trip_memberships -> 3. entitlement_events
        # -> 4. sync_changes -> 5. audit_events -> 6. idempotency_records COMPLETED.
        try:
            created_trip = await domain_uow.sync.create_trip(new_trip)
            await domain_uow.sync.create_membership(new_membership)
        except DuplicateTripIdentifierError as exc:
            # Cross-account UUID collision: return opaque 409 with zero foreign snapshot.
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Target trip identifier is unavailable.",
            ) from exc

        await domain_uow.sync.append_entitlement_event(
            target_account_id=account_id,
            scope_id=scope_id,
            scope_version=1,
            key_epoch=1,
            status=MembershipStatus.ACTIVE.value,
            occurred_at=now,
        )
        change = await domain_uow.sync.append_sync_change(
            scope_id=scope_id,
            entity_type="trip",
            entity_id=created_trip.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=created_trip.version,
            origin_operation_id=operation_id,
            payload_json=created_trip.to_v3_sync_dto(),
            occurred_at=now,
        )
        await reconcile_trip_lifecycle_outbox(
            domain_uow,
            trip=created_trip,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="TRIP_CREATED",
            target_type="trip",
            target_id=str(created_trip.id),
            before_version=None,
            after_version=created_trip.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "command_type": SyncCommandType.TRIP_CREATE.value,
                "device_id": device_id,
                "outcome": "created",
            },
        )
        fresh_trip_holder.append(created_trip)
        return SyncIdempotentOutput(
            status_code=201,
            response_payload={
                "operation_id": operation_id,
                "entity_id": str(created_trip.id),
                "scope_id": scope_id,
                "version": created_trip.version,
                "change_seq": change.change_seq,
                "deleted_at": None,
                "applied_at": format_utc_iso(now),
            },
        )

    async def _apply_trip_update(
        self,
        *,
        domain_uow: SyncUnitOfWork,
        auth_principal: Principal,
        entity_id: UUID,
        scope_id: str,
        base_version: int | None,
        operation_id: str,
        device_id: str,
        payload: SyncTripPayloadInput,
        now: datetime,
        request_id: str | None,
        correlation_id: str | None,
        fresh_trip_holder: list[Trip],
    ) -> SyncIdempotentOutput:
        existing = await domain_uow.sync.get_trip_for_update(trip_id=entity_id)
        if existing is None:
            raise AppError(
                code=ErrorCode.NOT_FOUND,
                detail="The requested trip was not found.",
            )
        if existing.deleted_at is not None:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip has already been deleted on the server.",
                extensions={
                    "server_version": existing.version,
                    "server_snapshot": existing.to_sync_dto(),
                },
            )
        if existing.status not in MUTABLE_TRIP_STATUSES_R1:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip cannot be updated in its current lifecycle status.",
                extensions={
                    "server_version": existing.version,
                    "server_snapshot": existing.to_sync_dto(),
                },
            )
        if existing.version != base_version:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip version does not match the current server version.",
                extensions={
                    "server_version": existing.version,
                    "server_snapshot": existing.to_sync_dto(),
                },
            )

        next_start_at = (
            payload.start_at_utc
            if "start_at_utc" in payload.provided_fields
            else existing.start_at_utc
        )
        next_end_at = (
            payload.end_at_utc if "end_at_utc" in payload.provided_fields else existing.end_at_utc
        )
        next_start_at, next_end_at = validate_trip_time_boundaries(next_start_at, next_end_at)

        next_base_currency = (
            payload.base_currency
            if "base_currency" in payload.provided_fields and payload.base_currency is not None
            else existing.base_currency
        )
        if next_base_currency != existing.base_currency:
            await self._ensure_base_currency_change_allowed(domain_uow, trip=existing)

        updated_candidate = replace(
            existing,
            title=(
                payload.title
                if "title" in payload.provided_fields and payload.title is not None
                else existing.title
            ),
            destination_summary=(
                payload.destination_summary
                if "destination_summary" in payload.provided_fields
                and payload.destination_summary is not None
                else existing.destination_summary
            ),
            notes=(
                payload.notes
                if "notes" in payload.provided_fields and payload.notes is not None
                else existing.notes
            ),
            base_currency=next_base_currency,
            expected_travelers=(
                payload.expected_travelers
                if "expected_travelers" in payload.provided_fields
                and payload.expected_travelers is not None
                else existing.expected_travelers
            ),
            start_timezone=(
                payload.start_timezone
                if "start_timezone" in payload.provided_fields
                else existing.start_timezone
            ),
            end_timezone=(
                payload.end_timezone
                if "end_timezone" in payload.provided_fields
                else existing.end_timezone
            ),
            start_at_utc=next_start_at,
            end_at_utc=next_end_at,
            version=existing.version + 1,
            updated_at=now,
        )

        updated_trip = await domain_uow.sync.update_trip(updated_candidate)
        change = await domain_uow.sync.append_sync_change(
            scope_id=scope_id,
            entity_type="trip",
            entity_id=updated_trip.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=updated_trip.version,
            origin_operation_id=operation_id,
            payload_json=updated_trip.to_v3_sync_dto(),
            occurred_at=now,
        )
        await reconcile_trip_lifecycle_outbox(
            domain_uow,
            trip=updated_trip,
            now=now,
            previous_status=existing.status,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="TRIP_UPDATED",
            target_type="trip",
            target_id=str(updated_trip.id),
            before_version=existing.version,
            after_version=updated_trip.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "command_type": SyncCommandType.TRIP_UPDATE.value,
                "changed_fields": sorted(payload.provided_fields),
                "device_id": device_id,
                "outcome": "updated",
            },
        )
        fresh_trip_holder.append(updated_trip)
        return SyncIdempotentOutput(
            status_code=200,
            response_payload={
                "operation_id": operation_id,
                "entity_id": str(updated_trip.id),
                "scope_id": scope_id,
                "version": updated_trip.version,
                "change_seq": change.change_seq,
                "deleted_at": None,
                "applied_at": format_utc_iso(now),
            },
        )

    async def _ensure_base_currency_change_allowed(
        self,
        domain_uow: SyncUnitOfWork,
        *,
        trip: Trip,
    ) -> None:
        """Fail closed when changing Trip.base_currency would invalidate priced R1.1 entities."""
        blocking: list[str] = []
        if trip.status != TripStatus.EXPLORING:
            blocking.append("BASE_CURRENCY_CHANGE_BLOCKED_BY_TRIP_STATE")
        existing_plan = await domain_uow.itinerary.get_plan_by_trip_id(trip_id=trip.id)
        if existing_plan is not None:
            blocking.append("BASE_CURRENCY_CHANGE_BLOCKED_BY_EXISTING_PLAN")
        existing_budget = await domain_uow.finance.get_budget_state_by_trip_id(trip_id=trip.id)
        if existing_budget is not None:
            blocking.append("BASE_CURRENCY_CHANGE_BLOCKED_BY_EXISTING_BUDGET")
        fx_snapshots = await domain_uow.finance.list_fx_snapshots_for_trip(trip_id=trip.id)
        if fx_snapshots:
            blocking.append("BASE_CURRENCY_CHANGE_BLOCKED_BY_FX_SNAPSHOTS")
        routes = await domain_uow.exploration.list_routes_for_trip(
            trip_id=trip.id, include_deleted=False
        )
        has_priced_route = any(
            bool(route.cost_lines)
            or any(
                s.estimated_minor is not None or s.overlap_lodging_minor > 0
                for s in route.main_stops
            )
            or any(
                tr.estimated_minor is not None
                or any(opt.estimated_minor is not None for opt in tr.options)
                for tr in route.transits
            )
            or any(dt.estimated_minor is not None for dt in route.day_trips)
            for route in routes
        )
        if has_priced_route:
            blocking.append("BASE_CURRENCY_CHANGE_BLOCKED_BY_PRICED_ROUTES")
        if blocking:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail=(
                    "Trip base_currency cannot be changed while priced routes, FX snapshots, "
                    "a trip plan, or a trip budget exist."
                ),
                validation_issues=(
                    {
                        "field": "body.payload.base_currency",
                        "code": "value_error",
                        "message": (
                            "Cannot change base_currency once priced routes, FX snapshots, "
                            "or a budget exist on this trip."
                        ),
                    },
                ),
                extensions={"blocking_reasons": blocking},
            )

    async def _apply_trip_delete(
        self,
        *,
        domain_uow: SyncUnitOfWork,
        auth_principal: Principal,
        entity_id: UUID,
        scope_id: str,
        base_version: int | None,
        operation_id: str,
        device_id: str,
        now: datetime,
        request_id: str | None,
        correlation_id: str | None,
        fresh_trip_holder: list[Trip],
    ) -> SyncIdempotentOutput:
        existing = await domain_uow.sync.get_trip_for_update(trip_id=entity_id)
        if existing is None:
            raise AppError(
                code=ErrorCode.NOT_FOUND,
                detail="The requested trip was not found.",
            )
        if existing.deleted_at is not None:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip has already been deleted on the server.",
                extensions={
                    "server_version": existing.version,
                    "server_snapshot": existing.to_sync_dto(),
                },
            )
        if existing.status == TripStatus.ACTIVE:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Active trips cannot be soft-deleted.",
                extensions={
                    "server_version": existing.version,
                    "server_snapshot": existing.to_sync_dto(),
                },
            )
        if existing.version != base_version:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Trip version does not match the current server version.",
                extensions={
                    "server_version": existing.version,
                    "server_snapshot": existing.to_sync_dto(),
                },
            )

        tombstoned_candidate = replace(
            existing,
            deleted_at=now,
            version=existing.version + 1,
            updated_at=now,
        )
        tombstoned_trip = await domain_uow.sync.update_trip(tombstoned_candidate)
        change = await domain_uow.sync.append_sync_change(
            scope_id=scope_id,
            entity_type="trip",
            entity_id=tombstoned_trip.id,
            change_type=SyncChangeType.TOMBSTONE.value,
            entity_version=tombstoned_trip.version,
            origin_operation_id=operation_id,
            payload_json=tombstoned_trip.to_tombstone_dto(),
            occurred_at=now,
        )
        await reconcile_trip_lifecycle_outbox(
            domain_uow,
            trip=tombstoned_trip,
            now=now,
            previous_status=existing.status,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="TRIP_DELETED",
            target_type="trip",
            target_id=str(tombstoned_trip.id),
            before_version=existing.version,
            after_version=tombstoned_trip.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "command_type": SyncCommandType.TRIP_DELETE.value,
                "device_id": device_id,
                "outcome": "tombstoned",
            },
        )
        fresh_trip_holder.append(tombstoned_trip)
        return SyncIdempotentOutput(
            status_code=200,
            response_payload={
                "operation_id": operation_id,
                "entity_id": str(tombstoned_trip.id),
                "scope_id": scope_id,
                "version": tombstoned_trip.version,
                "change_seq": change.change_seq,
                "deleted_at": format_utc_iso(now),
                "applied_at": format_utc_iso(now),
            },
        )
