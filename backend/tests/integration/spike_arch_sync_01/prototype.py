from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    SmallInteger,
    String,
    UniqueConstraint,
    bindparam,
    cast,
    select,
    text,
    tuple_,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.types import UserDefinedType

from travel_partner.api.dependencies import get_authorizer, get_current_principal
from travel_partner.api.errors import (
    PROBLEM_INSTANCE_PREFIX,
    PROBLEM_MEDIA_TYPE,
    problem_type_uri,
    resolve_request_id,
)
from travel_partner.core.auth import (
    AuthorizationDecision,
    AuthorizationRequest,
    Authorizer,
    Principal,
    derive_external_identity_hash,
    require_authorized,
)
from travel_partner.core.canonical_json import canonicalize_jcs, compute_command_fingerprint
from travel_partner.core.clock import Clock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.platform.audit import AuditWriter, build_audit_event_for_principal
from travel_partner.platform.idempotency import CommandExecutionOutput, IdempotencyService
from travel_partner.platform.models import NAMING_CONVENTION
from travel_partner.platform.observability import get_correlation_id
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork

SUPPORTED_SYNC_PROTOCOL_VERSIONS: frozenset[int] = frozenset({1})
MAX_OFFLINE_COMMAND_AGE_DAYS = 120
_CURSOR_RE = re.compile(r"^(0|[1-9][0-9]{0,19}):(0|[1-9][0-9]{0,19})$")
_MAX_XID8 = (2**64) - 1
_MAX_INT64 = (2**63) - 1


@dataclass(frozen=True, order=True, slots=True)
class SyncCursor:
    """Commit-safe opaque composite cursor `(xid8, identity_seq)` formatted as `'<xid>:<seq>'`."""

    xid: int
    seq: int

    def format(self) -> str:
        return f"{self.xid}:{self.seq}"

    @classmethod
    def parse(cls, raw: str, *, field_name: str = "cursor") -> SyncCursor:
        match = _CURSOR_RE.fullmatch(raw.strip())
        if match is None:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail=f"{field_name} must be a canonical '<xid>:<seq>' cursor token.",
            )
        xid = int(match.group(1))
        seq = int(match.group(2))
        if xid > _MAX_XID8 or seq > _MAX_INT64:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail=f"{field_name} exceeds supported cursor bounds.",
            )
        return cls(xid=xid, seq=seq)


ZERO_CURSOR = SyncCursor(xid=0, seq=0)


class Xid8Type(UserDefinedType[int]):
    """PostgreSQL 64-bit monotonic transaction ID (`xid8`) mapped cleanly to Python int."""

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        _ = kw
        return "xid8"

    def bind_expression(self, bindvalue: Any) -> ColumnElement[Any]:
        return cast(bindvalue, self)

    def column_expression(self, col: Any) -> ColumnElement[Any]:
        return cast(col, String)

    def bind_processor(self, dialect: Any) -> Any:
        _ = dialect

        def _process(value: int | str | None) -> str | None:
            if value is None:
                return None
            parsed = int(value)
            if parsed < 0 or parsed > _MAX_XID8:
                raise ValueError("xid8 value out of 64-bit unsigned range.")
            return str(parsed)

        return _process

    def result_processor(self, dialect: Any, coltype: Any) -> Any:
        _ = (dialect, coltype)

        def _process(value: int | str | None) -> int | None:
            if value is None:
                return None
            return int(value)

        return _process


def trip_scope_id(trip_id: UUID) -> str:
    return f"trip:{trip_id}"


class SpikeSyncBase(DeclarativeBase):
    """Isolated SQLAlchemy metadata for disposable ARCH-01/SYNC-01 prototype tables."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class SpikeSyncAccountModel(SpikeSyncBase):
    __tablename__ = "spike_sync_accounts"
    __table_args__ = (
        UniqueConstraint("issuer", "external_subject", name="uq_spike_sync_accounts_external"),
        CheckConstraint("btrim(display_label) <> ''", name="display_label_non_empty"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    issuer: Mapped[str] = mapped_column(String(255), nullable=False)
    external_subject: Mapped[str] = mapped_column(String(255), nullable=False)
    external_identity_hash: Mapped[str] = mapped_column(String(75), nullable=False, unique=True)
    display_label: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SpikeSyncMembershipModel(SpikeSyncBase):
    __tablename__ = "spike_sync_memberships"
    __table_args__ = (
        CheckConstraint("role IN ('OWNER', 'EDITOR')", name="role_valid"),
        CheckConstraint("status IN ('ACTIVE', 'REVOKED')", name="status_valid"),
        CheckConstraint("scope_version >= 1", name="scope_version_positive"),
        CheckConstraint("key_epoch >= 1", name="key_epoch_positive"),
        Index("ix_spike_sync_memberships_account_status", "account_id", "status"),
    )

    scope_id: Mapped[str] = mapped_column(String(96), primary_key=True)
    account_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("spike_sync_accounts.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    key_epoch: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SpikeSyncTripModel(SpikeSyncBase):
    __tablename__ = "spike_sync_trips"
    __table_args__ = (
        CheckConstraint("btrim(title) <> ''", name="title_non_empty"),
        CheckConstraint("btrim(destination) <> ''", name="destination_non_empty"),
        CheckConstraint("version >= 1", name="version_positive"),
        Index("ix_spike_sync_trips_owner_id", "owner_account_id"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    owner_account_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("spike_sync_accounts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False, unique=True)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    destination: Mapped[str] = mapped_column(String(160), nullable=False)
    notes: Mapped[str] = mapped_column(String(500), nullable=False, server_default="")
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SpikeSyncChangeModel(SpikeSyncBase):
    __tablename__ = "spike_sync_changes"
    __table_args__ = (
        CheckConstraint("entity_type = 'trip'", name="entity_type_trip"),
        CheckConstraint("change_type IN ('UPSERT', 'TOMBSTONE')", name="change_type_valid"),
        CheckConstraint("entity_version >= 1", name="entity_version_positive"),
        Index("ix_spike_sync_changes_scope_seq", "scope_id", "change_seq"),
        Index("ix_spike_sync_changes_xid_seq", "commit_xid", "change_seq"),
    )

    change_seq: Mapped[int] = mapped_column(
        BigInteger,
        Identity(always=True),
        primary_key=True,
    )
    commit_xid: Mapped[int] = mapped_column(
        Xid8Type(),
        nullable=False,
        server_default=text("pg_current_xact_id()"),
    )
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    change_type: Mapped[str] = mapped_column(String(16), nullable=False)
    entity_version: Mapped[int] = mapped_column(Integer, nullable=False)
    origin_operation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SpikeEntitlementEventModel(SpikeSyncBase):
    __tablename__ = "spike_entitlement_events"
    __table_args__ = (
        CheckConstraint("status IN ('ACTIVE', 'REVOKED')", name="status_valid"),
        CheckConstraint("scope_version >= 1", name="scope_version_positive"),
        CheckConstraint("key_epoch >= 1", name="key_epoch_positive"),
        Index("ix_spike_entitlement_events_target_seq", "target_account_id", "control_seq"),
        Index(
            "ix_spike_entitlement_events_target_xid_seq",
            "target_account_id",
            "commit_xid",
            "control_seq",
        ),
    )

    control_seq: Mapped[int] = mapped_column(
        BigInteger,
        Identity(always=True),
        primary_key=True,
    )
    commit_xid: Mapped[int] = mapped_column(
        Xid8Type(),
        nullable=False,
        server_default=text("pg_current_xact_id()"),
    )
    target_account_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "spike_sync_accounts.id",
            name="fk_spike_entitlement_target_acct",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    scope_id: Mapped[str] = mapped_column(String(96), nullable=False)
    scope_version: Mapped[int] = mapped_column(Integer, nullable=False)
    key_epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SpikeSyncWatermarkModel(SpikeSyncBase):
    __tablename__ = "spike_sync_watermarks"
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("min_retained_seq >= 0", name="non_negative"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    min_retained_xid: Mapped[int] = mapped_column(
        Xid8Type(),
        nullable=False,
        server_default=text("'0'::xid8"),
    )
    min_retained_seq: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


def serialize_trip_dto(trip: SpikeSyncTripModel) -> dict[str, Any]:
    return {
        "id": str(trip.id),
        "scope_id": trip.scope_id,
        "title": trip.title,
        "destination": trip.destination,
        "notes": trip.notes,
        "version": trip.version,
        "deleted_at": trip.deleted_at.astimezone(UTC).isoformat() if trip.deleted_at else None,
        "updated_at": trip.updated_at.astimezone(UTC).isoformat(),
    }


def serialize_tombstone_dto(trip: SpikeSyncTripModel) -> dict[str, Any]:
    """Minimal non-sensitive deletion marker preserving deletion version against stale replay."""
    if trip.deleted_at is None:
        raise ValueError("Cannot serialize an active trip as a tombstone.")
    return {
        "id": str(trip.id),
        "scope_id": trip.scope_id,
        "version": int(trip.version),
        "deleted_at": trip.deleted_at.astimezone(UTC).isoformat(),
        "updated_at": trip.updated_at.astimezone(UTC).isoformat(),
    }


def serialize_entitlement_event(event: SpikeEntitlementEventModel) -> dict[str, Any]:
    return {
        "control_seq": int(event.control_seq),
        "control_cursor": SyncCursor(int(event.commit_xid), int(event.control_seq)).format(),
        "scope_id": event.scope_id,
        "scope_version": int(event.scope_version),
        "key_epoch": int(event.key_epoch),
        "status": event.status,
        "occurred_at": event.occurred_at.astimezone(UTC).isoformat(),
    }


def serialize_change_event(change: SpikeSyncChangeModel) -> dict[str, Any]:
    return {
        "change_seq": int(change.change_seq),
        "cursor": SyncCursor(int(change.commit_xid), int(change.change_seq)).format(),
        "scope_id": change.scope_id,
        "entity_type": change.entity_type,
        "entity_id": str(change.entity_id),
        "change_type": change.change_type,
        "entity_version": int(change.entity_version),
        "origin_operation_id": change.origin_operation_id,
        "payload": dict(change.payload_json),
        "occurred_at": change.occurred_at.astimezone(UTC).isoformat(),
    }


def compute_snapshot_checksum(
    *,
    snapshot_cursor: str,
    authorized_scopes: list[dict[str, Any]],
    items: list[dict[str, Any]],
    tombstones: list[dict[str, Any]] | None = None,
) -> str:
    canonical = canonicalize_jcs(
        {
            "authorized_scopes": authorized_scopes,
            "items": items,
            "snapshot_cursor": snapshot_cursor,
            "tombstones": tombstones if tombstones is not None else [],
        }
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class SyncVersionConflictError(Exception):
    detail: str
    server_version: int | None
    server_snapshot: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class SyncOperationExpiredError(Exception):
    detail: str
    max_offline_days: int


class SyncCommandAuthorizer(Authorizer):
    """Deny-by-default authorizer for disposable ARCH-01/SYNC-01 endpoints."""

    _WRITE_ACTIONS: frozenset[str] = frozenset(
        {"sync.command.trip.create", "sync.command.trip.update", "sync.command.trip.delete"}
    )
    _READ_ACTIONS: frozenset[str] = frozenset({"sync.feed.read", "sync.snapshot.read"})

    async def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        account_id = request.principal.internal_account_id
        if not account_id:
            return AuthorizationDecision(
                allowed=False,
                reason="Internal account context is required.",
            )

        if request.action in self._READ_ACTIONS:
            scopes = request.principal.scopes
            if "trips:read" in scopes or "trips:write" in scopes:
                return AuthorizationDecision(allowed=True, reason="Authorized sync read access.")
            return AuthorizationDecision(
                allowed=False,
                reason="Missing required sync read scope.",
            )

        if request.action in self._WRITE_ACTIONS:
            if "trips:write" not in request.principal.scopes:
                return AuthorizationDecision(
                    allowed=False,
                    reason="Missing required trips:write scope.",
                )
            if request.owner_account_id == account_id:
                return AuthorizationDecision(
                    allowed=True,
                    reason="Authorized active trip scope mutation.",
                )
            return AuthorizationDecision(
                allowed=False,
                reason="Active scope membership is required for mutation.",
            )

        return AuthorizationDecision(allowed=False, reason="Denied by default sync policy.")


class TripPayloadInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=160)
    destination: str | None = Field(default=None, min_length=1, max_length=160)
    notes: str | None = Field(default="", max_length=500)


class SyncCommandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: str = Field(min_length=1, max_length=128)
    device_id: str = Field(min_length=1, max_length=128)
    sync_protocol_version: int = Field(ge=0)
    command_type: Literal["trip.create", "trip.update", "trip.delete"]
    entity_id: UUID
    base_version: int | None = Field(default=None, ge=0)
    client_created_at: datetime
    payload: TripPayloadInput = Field(default_factory=TripPayloadInput)


class SyncCommandResponse(BaseModel):
    operation_id: str
    replayed: bool
    entity_id: UUID
    scope_id: str
    version: int
    change_seq: int
    deleted_at: datetime | None
    server_trip: dict[str, Any]
    applied_at: datetime


class SpikeSyncRepository:
    """Repository flushing sync state inside an active UoW (never commits)."""

    async def find_account(
        self,
        session: AsyncSession,
        *,
        issuer: str,
        external_subject: str,
    ) -> SpikeSyncAccountModel | None:
        ext_hash = derive_external_identity_hash(issuer, external_subject)
        return (
            await session.scalars(
                select(SpikeSyncAccountModel).where(
                    SpikeSyncAccountModel.external_identity_hash == ext_hash,
                    SpikeSyncAccountModel.issuer == issuer,
                    SpikeSyncAccountModel.external_subject == external_subject,
                )
            )
        ).one_or_none()

    async def get_membership(
        self,
        session: AsyncSession,
        *,
        scope_id: str,
        account_id: UUID,
    ) -> SpikeSyncMembershipModel | None:
        return (
            await session.scalars(
                select(SpikeSyncMembershipModel).where(
                    SpikeSyncMembershipModel.scope_id == scope_id,
                    SpikeSyncMembershipModel.account_id == account_id,
                )
            )
        ).one_or_none()

    async def get_trip_for_update(
        self,
        session: AsyncSession,
        *,
        trip_id: UUID,
    ) -> SpikeSyncTripModel | None:
        return (
            await session.scalars(
                select(SpikeSyncTripModel).where(SpikeSyncTripModel.id == trip_id).with_for_update()
            )
        ).one_or_none()

    async def get_min_retained_cursor(self, session: AsyncSession) -> SyncCursor:
        row = (
            await session.execute(
                select(
                    SpikeSyncWatermarkModel.min_retained_xid,
                    SpikeSyncWatermarkModel.min_retained_seq,
                ).where(SpikeSyncWatermarkModel.id == 1)
            )
        ).one_or_none()
        if row is None:
            return ZERO_CURSOR
        return SyncCursor(xid=int(row[0]), seq=int(row[1]))

    async def get_snapshot_xmin(self, session: AsyncSession) -> int:
        raw = await session.scalar(text("SELECT pg_snapshot_xmin(pg_current_snapshot())::text"))
        if raw is None:
            raise RuntimeError("PostgreSQL did not return a snapshot xmin.")
        return int(raw)


def _custom_problem_response(
    request: Request,
    *,
    status_code: int,
    code: str,
    title: str,
    detail: str,
    extensions: dict[str, Any] | None = None,
) -> JSONResponse:
    request_id = resolve_request_id(request)
    body: dict[str, Any] = {
        "type": problem_type_uri(code),
        "title": title,
        "status": status_code,
        "detail": detail,
        "instance": f"{PROBLEM_INSTANCE_PREFIX}{request_id}",
        "code": code,
        "request_id": request_id,
    }
    if extensions:
        body.update(extensions)
    return JSONResponse(status_code=status_code, content=body, media_type=PROBLEM_MEDIA_TYPE)


def create_spike_sync_router(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    clock: Clock,
) -> APIRouter:
    router = APIRouter(prefix="/_spike/sync", tags=["spike-sync"])
    repo = SpikeSyncRepository()
    idempotency = IdempotencyService(session_factory=session_factory, clock=clock)
    audit_writer = AuditWriter(clock=clock)

    async def _resolve_account_principal(
        principal: Principal,
    ) -> tuple[Principal, DbActorContext, UUID]:
        external_ctx = DbActorContext.from_principal(principal)
        async with SqlAlchemyUnitOfWork(session_factory, actor_context=external_ctx) as uow:
            account = await repo.find_account(
                uow.session,
                issuer=principal.issuer,
                external_subject=principal.subject,
            )
            account_id = account.id if account is not None else None
        if account_id is None:
            raise AppError(
                code=ErrorCode.FORBIDDEN,
                detail="Authenticated principal is not provisioned in spike_sync_accounts.",
            )
        resolved = Principal(
            issuer=principal.issuer,
            subject=principal.subject,
            scopes=principal.scopes,
            internal_account_id=str(account_id),
        )
        return resolved, DbActorContext.from_principal(resolved), account_id

    def _validate_protocol_version(
        request: Request,
        protocol_version: int,
    ) -> JSONResponse | None:
        if protocol_version not in SUPPORTED_SYNC_PROTOCOL_VERSIONS:
            return _custom_problem_response(
                request,
                status_code=426,
                code="SYNC_PROTOCOL_UNSUPPORTED",
                title="Sync Protocol Upgrade Required",
                detail=(
                    f"Sync protocol version {protocol_version} is not supported by this server."
                ),
                extensions={"supported_versions": sorted(SUPPORTED_SYNC_PROTOCOL_VERSIONS)},
            )
        return None

    @router.post("/commands", response_model=SyncCommandResponse)
    async def upload_sync_command(
        body: SyncCommandRequest,
        request: Request,
        response: Response,
        principal: Annotated[Principal, Depends(get_current_principal)],
        authorizer: Annotated[Authorizer, Depends(get_authorizer)],
    ) -> SyncCommandResponse | JSONResponse:
        unsupported = _validate_protocol_version(request, body.sync_protocol_version)
        if unsupported is not None:
            return unsupported

        if body.client_created_at.tzinfo is None:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail="client_created_at must include a timezone offset.",
            )

        resolved_principal, actor_ctx, account_id = await _resolve_account_principal(principal)
        scope_id = trip_scope_id(body.entity_id)

        async with SqlAlchemyUnitOfWork(session_factory, actor_context=actor_ctx) as read_uow:
            membership = await repo.get_membership(
                read_uow.session,
                scope_id=scope_id,
                account_id=account_id,
            )
            membership_status = membership.status if membership is not None else None

        if body.command_type in {"trip.update", "trip.delete"} and membership_status is None:
            raise AppError(
                code=ErrorCode.NOT_FOUND,
                detail="The requested trip was not found.",
            )

        authorized_owner_id: str | None
        if body.command_type == "trip.create":
            authorized_owner_id = None if membership_status == "REVOKED" else str(account_id)
        else:
            authorized_owner_id = str(account_id) if membership_status == "ACTIVE" else None

        auth_req = AuthorizationRequest(
            principal=resolved_principal,
            action=f"sync.command.{body.command_type}",
            resource_type="trip",
            resource_id=str(body.entity_id),
            owner_account_id=authorized_owner_id,
        )

        # Build canonical fingerprint covering payload + base_version so mutated retries conflict.
        payload_dict: dict[str, Any]
        if body.command_type == "trip.delete":
            payload_dict = {
                "base_version": body.base_version,
                "entity_id": str(body.entity_id),
            }
        else:
            title = (body.payload.title or "").strip()
            destination = (body.payload.destination or "").strip()
            notes = body.payload.notes or ""
            if not title or not destination:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    detail="Trip title and destination must be non-empty.",
                )
            payload_dict = {
                "base_version": body.base_version,
                "destination": destination,
                "entity_id": str(body.entity_id),
                "notes": notes,
                "title": title,
            }

        fingerprint = compute_command_fingerprint(
            command_type=body.command_type,
            schema_version=str(body.sync_protocol_version),
            payload=payload_dict,
        )
        request_id = resolve_request_id(request)
        correlation_id = get_correlation_id()

        async def _apply_command(domain_uow: SqlAlchemyUnitOfWork) -> CommandExecutionOutput:
            now = clock.now()
            age = now - body.client_created_at.astimezone(UTC)
            if age > timedelta(days=MAX_OFFLINE_COMMAND_AGE_DAYS):
                raise SyncOperationExpiredError(
                    detail=(
                        f"Offline command age exceeds the {MAX_OFFLINE_COMMAND_AGE_DAYS}-day "
                        "maximum; perform a fresh snapshot sync."
                    ),
                    max_offline_days=MAX_OFFLINE_COMMAND_AGE_DAYS,
                )

            if body.command_type == "trip.create":
                existing = await repo.get_trip_for_update(
                    domain_uow.session,
                    trip_id=body.entity_id,
                )
                if existing is not None:
                    raise SyncVersionConflictError(
                        detail="Trip already exists on the server.",
                        server_version=existing.version,
                        server_snapshot=serialize_trip_dto(existing),
                    )
                new_membership = SpikeSyncMembershipModel(
                    scope_id=scope_id,
                    account_id=account_id,
                    role="OWNER",
                    status="ACTIVE",
                    scope_version=1,
                    key_epoch=1,
                    updated_at=now,
                )
                entitlement_event = SpikeEntitlementEventModel(
                    target_account_id=account_id,
                    scope_id=scope_id,
                    scope_version=1,
                    key_epoch=1,
                    status="ACTIVE",
                    occurred_at=now,
                )
                trip = SpikeSyncTripModel(
                    id=body.entity_id,
                    owner_account_id=account_id,
                    scope_id=scope_id,
                    title=payload_dict["title"],
                    destination=payload_dict["destination"],
                    notes=payload_dict["notes"],
                    version=1,
                    deleted_at=None,
                    created_at=now,
                    updated_at=now,
                )
                try:
                    domain_uow.session.add(new_membership)
                    domain_uow.session.add(entitlement_event)
                    await domain_uow.session.flush()
                    domain_uow.session.add(trip)
                    await domain_uow.session.flush()
                except IntegrityError as exc:
                    raise SyncVersionConflictError(
                        detail="Target trip identifier is unavailable.",
                        server_version=None,
                        server_snapshot=None,
                    ) from exc

                trip_dto = serialize_trip_dto(trip)
                change = SpikeSyncChangeModel(
                    scope_id=scope_id,
                    entity_type="trip",
                    entity_id=trip.id,
                    change_type="UPSERT",
                    entity_version=trip.version,
                    origin_operation_id=body.operation_id,
                    payload_json=trip_dto,
                    occurred_at=now,
                )
                domain_uow.session.add(change)
                await domain_uow.session.flush()
                await audit_writer.record(
                    domain_uow.session,
                    build_audit_event_for_principal(
                        resolved_principal,
                        action="spike.sync.trip.create",
                        target_type="trip",
                        target_id=str(trip.id),
                        before_version=None,
                        after_version=trip.version,
                        request_id=request_id,
                        correlation_id=correlation_id,
                        operation_id=body.operation_id,
                        metadata={
                            "command_type": body.command_type,
                            "device_id": body.device_id,
                            "outcome": "created",
                        },
                    ),
                )
                return CommandExecutionOutput(
                    status_code=status.HTTP_201_CREATED,
                    response_payload={
                        "operation_id": body.operation_id,
                        "entity_id": str(trip.id),
                        "scope_id": scope_id,
                        "version": trip.version,
                        "change_seq": int(change.change_seq),
                        "deleted_at": None,
                        "server_trip": trip_dto,
                        "applied_at": now.astimezone(UTC).isoformat(),
                    },
                )

            # trip.update or trip.delete
            if body.base_version is None or body.base_version < 1:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    detail="base_version >= 1 is required for trip.update and trip.delete.",
                )

            existing_trip = await repo.get_trip_for_update(
                domain_uow.session,
                trip_id=body.entity_id,
            )
            if existing_trip is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested trip was not found.",
                )

            if existing_trip.deleted_at is not None:
                raise SyncVersionConflictError(
                    detail="Trip has already been deleted on the server.",
                    server_version=existing_trip.version,
                    server_snapshot=serialize_trip_dto(existing_trip),
                )

            if existing_trip.version != body.base_version:
                raise SyncVersionConflictError(
                    detail=(
                        f"Optimistic concurrency conflict: expected base_version "
                        f"{body.base_version}, current server version is {existing_trip.version}."
                    ),
                    server_version=existing_trip.version,
                    server_snapshot=serialize_trip_dto(existing_trip),
                )

            before_version = existing_trip.version
            if body.command_type == "trip.update":
                existing_trip.title = payload_dict["title"]
                existing_trip.destination = payload_dict["destination"]
                existing_trip.notes = payload_dict["notes"]
                existing_trip.version = before_version + 1
                existing_trip.updated_at = now
                change_type = "UPSERT"
                trip_dto = serialize_trip_dto(existing_trip)
                change_payload = trip_dto
                outcome = "updated"
            else:
                existing_trip.deleted_at = now
                existing_trip.version = before_version + 1
                existing_trip.updated_at = now
                change_type = "TOMBSTONE"
                trip_dto = serialize_trip_dto(existing_trip)
                change_payload = {
                    "id": str(existing_trip.id),
                    "scope_id": scope_id,
                    "version": existing_trip.version,
                    "deleted_at": now.astimezone(UTC).isoformat(),
                }
                outcome = "tombstoned"

            await domain_uow.session.flush()
            change = SpikeSyncChangeModel(
                scope_id=scope_id,
                entity_type="trip",
                entity_id=existing_trip.id,
                change_type=change_type,
                entity_version=existing_trip.version,
                origin_operation_id=body.operation_id,
                payload_json=change_payload,
                occurred_at=now,
            )
            domain_uow.session.add(change)
            await domain_uow.session.flush()
            await audit_writer.record(
                domain_uow.session,
                build_audit_event_for_principal(
                    resolved_principal,
                    action=f"spike.sync.{body.command_type}",
                    target_type="trip",
                    target_id=str(existing_trip.id),
                    before_version=before_version,
                    after_version=existing_trip.version,
                    request_id=request_id,
                    correlation_id=correlation_id,
                    operation_id=body.operation_id,
                    metadata={
                        "command_type": body.command_type,
                        "device_id": body.device_id,
                        "outcome": outcome,
                    },
                ),
            )
            return CommandExecutionOutput(
                status_code=status.HTTP_200_OK,
                response_payload={
                    "operation_id": body.operation_id,
                    "entity_id": str(existing_trip.id),
                    "scope_id": scope_id,
                    "version": existing_trip.version,
                    "change_seq": int(change.change_seq),
                    "deleted_at": (
                        existing_trip.deleted_at.astimezone(UTC).isoformat()
                        if existing_trip.deleted_at
                        else None
                    ),
                    "server_trip": trip_dto,
                    "applied_at": now.astimezone(UTC).isoformat(),
                },
            )

        try:
            execution = await idempotency.execute(
                principal=resolved_principal,
                authorizer=authorizer,
                authorization_request=auth_req,
                operation_id=body.operation_id,
                device_id=body.device_id,
                actor_context=actor_ctx,
                fingerprint=fingerprint,
                handler=_apply_command,
            )
        except SyncVersionConflictError as conflict:
            return _custom_problem_response(
                request,
                status_code=status.HTTP_409_CONFLICT,
                code=ErrorCode.VERSION_CONFLICT.value,
                title="Version Conflict",
                detail=conflict.detail,
                extensions={
                    "server_version": conflict.server_version,
                    "server_snapshot": conflict.server_snapshot,
                },
            )
        except SyncOperationExpiredError as expired:
            return _custom_problem_response(
                request,
                status_code=status.HTTP_409_CONFLICT,
                code="SYNC_OPERATION_EXPIRED",
                title="Offline Operation Expired",
                detail=expired.detail,
                extensions={"max_offline_days": expired.max_offline_days},
            )

        response.status_code = execution.status_code
        payload = execution.response_payload
        return SyncCommandResponse(
            operation_id=str(payload["operation_id"]),
            replayed=execution.replayed,
            entity_id=UUID(str(payload["entity_id"])),
            scope_id=str(payload["scope_id"]),
            version=int(payload["version"]),
            change_seq=int(payload["change_seq"]),
            deleted_at=(
                datetime.fromisoformat(str(payload["deleted_at"]))
                if payload.get("deleted_at") is not None
                else None
            ),
            server_trip=dict(payload["server_trip"]),
            applied_at=datetime.fromisoformat(str(payload["applied_at"])),
        )

    @router.get("/changes")
    async def pull_sync_changes(
        request: Request,
        principal: Annotated[Principal, Depends(get_current_principal)],
        authorizer: Annotated[Authorizer, Depends(get_authorizer)],
        cursor: str = Query(default="0:0"),
        control_cursor: str = Query(default="0:0"),
        limit: int = Query(default=50, ge=1, le=200),
        protocol_version: int = Query(default=1, ge=0),
    ) -> JSONResponse:
        unsupported = _validate_protocol_version(request, protocol_version)
        if unsupported is not None:
            return unsupported

        req_cursor = SyncCursor.parse(cursor, field_name="cursor")
        req_control_cursor = SyncCursor.parse(control_cursor, field_name="control_cursor")

        resolved_principal, actor_ctx, _ = await _resolve_account_principal(principal)
        await require_authorized(
            authorizer,
            AuthorizationRequest(
                principal=resolved_principal,
                action="sync.feed.read",
                resource_type="sync_feed",
                resource_id=resolved_principal.internal_account_id,
            ),
        )

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await uow.session.execute(
                text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            )
            await uow.bind_actor_context(actor_ctx)

            # Publish strictly below PostgreSQL's MVCC snapshot xmin so an in-flight earlier
            # transaction can never be permanently skipped by a faster concurrent commit.
            safe_xmin = await repo.get_snapshot_xmin(uow.session)
            safe_xmin_param = bindparam("safe_xmin", value=safe_xmin, type_=Xid8Type())

            control_rows = (
                await uow.session.scalars(
                    select(SpikeEntitlementEventModel)
                    .where(
                        SpikeEntitlementEventModel.commit_xid < safe_xmin_param,
                        tuple_(
                            SpikeEntitlementEventModel.commit_xid,
                            SpikeEntitlementEventModel.control_seq,
                        )
                        > tuple_(
                            bindparam(
                                "ctrl_xid",
                                value=req_control_cursor.xid,
                                type_=Xid8Type(),
                            ),
                            req_control_cursor.seq,
                        ),
                    )
                    .order_by(
                        SpikeEntitlementEventModel.commit_xid.asc(),
                        SpikeEntitlementEventModel.control_seq.asc(),
                    )
                )
            ).all()
            entitlement_events = [serialize_entitlement_event(row) for row in control_rows]
            next_control_cursor = (
                SyncCursor(
                    xid=int(control_rows[-1].commit_xid),
                    seq=int(control_rows[-1].control_seq),
                ).format()
                if control_rows
                else req_control_cursor.format()
            )

            min_retained_cursor = await repo.get_min_retained_cursor(uow.session)
            if req_cursor < min_retained_cursor:
                return _custom_problem_response(
                    request,
                    status_code=status.HTTP_410_GONE,
                    code="SYNC_CURSOR_EXPIRED",
                    title="Sync Cursor Expired",
                    detail=(
                        "Requested sync cursor is older than server change retention; "
                        "fetch a consistent snapshot before resuming incremental sync."
                    ),
                    extensions={
                        "min_retained_cursor": min_retained_cursor.format(),
                        "resync_required": True,
                        "entitlement_events": entitlement_events,
                        "next_control_cursor": next_control_cursor,
                    },
                )

            change_rows = (
                await uow.session.scalars(
                    select(SpikeSyncChangeModel)
                    .where(
                        SpikeSyncChangeModel.commit_xid < safe_xmin_param,
                        tuple_(
                            SpikeSyncChangeModel.commit_xid,
                            SpikeSyncChangeModel.change_seq,
                        )
                        > tuple_(
                            bindparam("cur_xid", value=req_cursor.xid, type_=Xid8Type()),
                            req_cursor.seq,
                        ),
                    )
                    .order_by(
                        SpikeSyncChangeModel.commit_xid.asc(),
                        SpikeSyncChangeModel.change_seq.asc(),
                    )
                    .limit(limit + 1)
                )
            ).all()
            has_more = len(change_rows) > limit
            page = change_rows[:limit]
            next_cursor = (
                SyncCursor(
                    xid=int(page[-1].commit_xid),
                    seq=int(page[-1].change_seq),
                ).format()
                if page
                else req_cursor.format()
            )
            serialized_changes = [serialize_change_event(row) for row in page]

        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "protocol_version": protocol_version,
                "entitlement_events": entitlement_events,
                "next_control_cursor": next_control_cursor,
                "changes": serialized_changes,
                "next_cursor": next_cursor,
                "has_more": has_more,
                "server_time": clock.now().astimezone(UTC).isoformat(),
            },
        )

    @router.get("/snapshot")
    async def fetch_sync_snapshot(
        request: Request,
        principal: Annotated[Principal, Depends(get_current_principal)],
        authorizer: Annotated[Authorizer, Depends(get_authorizer)],
        protocol_version: int = Query(default=1, ge=0),
    ) -> JSONResponse:
        unsupported = _validate_protocol_version(request, protocol_version)
        if unsupported is not None:
            return unsupported

        resolved_principal, actor_ctx, _ = await _resolve_account_principal(principal)
        await require_authorized(
            authorizer,
            AuthorizationRequest(
                principal=resolved_principal,
                action="sync.snapshot.read",
                resource_type="sync_snapshot",
                resource_id=resolved_principal.internal_account_id,
            ),
        )

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await uow.session.execute(
                text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            )
            await uow.bind_actor_context(actor_ctx)

            safe_xmin = await repo.get_snapshot_xmin(uow.session)
            safe_xmin_param = bindparam("safe_xmin", value=safe_xmin, type_=Xid8Type())
            min_retained_cursor = await repo.get_min_retained_cursor(uow.session)

            # Anchor both snapshot cursors strictly below snapshot xmin so any earlier in-flight
            # transaction committing later is guaranteed to arrive during incremental catch-up.
            safe_change_row = (
                await uow.session.execute(
                    select(SpikeSyncChangeModel.commit_xid, SpikeSyncChangeModel.change_seq)
                    .where(SpikeSyncChangeModel.commit_xid < safe_xmin_param)
                    .order_by(
                        SpikeSyncChangeModel.commit_xid.desc(),
                        SpikeSyncChangeModel.change_seq.desc(),
                    )
                    .limit(1)
                )
            ).one_or_none()
            visible_safe_cursor = (
                SyncCursor(xid=int(safe_change_row[0]), seq=int(safe_change_row[1]))
                if safe_change_row is not None
                else ZERO_CURSOR
            )
            effective_min_cursor = (
                min_retained_cursor if min_retained_cursor.xid < safe_xmin else ZERO_CURSOR
            )
            snapshot_cursor = max(visible_safe_cursor, effective_min_cursor).format()

            safe_ctrl_row = (
                await uow.session.execute(
                    select(
                        SpikeEntitlementEventModel.commit_xid,
                        SpikeEntitlementEventModel.control_seq,
                    )
                    .where(SpikeEntitlementEventModel.commit_xid < safe_xmin_param)
                    .order_by(
                        SpikeEntitlementEventModel.commit_xid.desc(),
                        SpikeEntitlementEventModel.control_seq.desc(),
                    )
                    .limit(1)
                )
            ).one_or_none()
            latest_control_cursor = (
                SyncCursor(xid=int(safe_ctrl_row[0]), seq=int(safe_ctrl_row[1])).format()
                if safe_ctrl_row is not None
                else ZERO_CURSOR.format()
            )

            memberships = (
                await uow.session.scalars(
                    select(SpikeSyncMembershipModel)
                    .where(SpikeSyncMembershipModel.status == "ACTIVE")
                    .order_by(SpikeSyncMembershipModel.scope_id.asc())
                )
            ).all()
            authorized_scopes = [
                {
                    "key_epoch": int(m.key_epoch),
                    "scope_id": m.scope_id,
                    "scope_version": int(m.scope_version),
                }
                for m in memberships
            ]

            all_trips = (
                await uow.session.scalars(
                    select(SpikeSyncTripModel).order_by(SpikeSyncTripModel.id.asc())
                )
            ).all()
            items = [serialize_trip_dto(trip) for trip in all_trips if trip.deleted_at is None]
            tombstones = [
                serialize_tombstone_dto(trip) for trip in all_trips if trip.deleted_at is not None
            ]

        checksum = compute_snapshot_checksum(
            snapshot_cursor=snapshot_cursor,
            authorized_scopes=authorized_scopes,
            items=items,
            tombstones=tombstones,
        )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "protocol_version": protocol_version,
                "snapshot_cursor": snapshot_cursor,
                "latest_control_cursor": latest_control_cursor,
                "authorized_scopes": authorized_scopes,
                "items": items,
                "tombstones": tombstones,
                "checksum_sha256": checksum,
                "generated_at": clock.now().astimezone(UTC).isoformat(),
            },
        )

    return router
