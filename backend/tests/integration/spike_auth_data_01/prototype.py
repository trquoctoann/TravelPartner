from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    UniqueConstraint,
    delete,
    func,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.types import UserDefinedType

from travel_partner.api.dependencies import get_authorizer, get_current_principal
from travel_partner.core.auth import (
    AuthorizationDecision,
    AuthorizationRequest,
    Authorizer,
    Principal,
    derive_external_identity_hash,
    require_authorized,
)
from travel_partner.core.clock import Clock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.platform.audit import AuditWriter, build_audit_event_for_principal
from travel_partner.platform.models import NAMING_CONVENTION
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork

_EWKT_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_EWKT_POINT_RE = re.compile(rf"^SRID=4326;POINT\(\s*({_EWKT_NUMBER})\s+({_EWKT_NUMBER})\s*\)$")
# PostGIS EWKB 2D Point type flag with embedded SRID bit (wkbPoint | wkbSRID = 0x20000001).
_EWKB_POINT_WITH_SRID = 0x20000001
_EWKB_POINT_SRID_LENGTH = 25
_WGS84_SRID = 4326


@dataclass(frozen=True, slots=True)
class GeoPoint:
    """Minimal WGS-84 point value object used solely by the DATA-01 spatial prototype."""

    longitude: float
    latitude: float

    def __post_init__(self) -> None:
        if not (math.isfinite(self.longitude) and math.isfinite(self.latitude)):
            raise ValueError("GeoPoint coordinates must be finite floating-point numbers.")

    def to_ewkt(self) -> str:
        return f"SRID=4326;POINT({self.longitude!r} {self.latitude!r})"

    @classmethod
    def from_ewkt(cls, raw: str) -> GeoPoint:
        match = _EWKT_POINT_RE.fullmatch(raw.strip())
        if match is None:
            raise ValueError(f"Unsupported EWKT point format: {raw!r}")
        return cls(longitude=float(match.group(1)), latitude=float(match.group(2)))

    def to_ewkb(self) -> bytes:
        """Encode as little-endian PostGIS EWKB 2D Point (SRID 4326) with lossless float64."""
        return struct.pack(
            "<BII2d",
            1,
            _EWKB_POINT_WITH_SRID,
            _WGS84_SRID,
            self.longitude,
            self.latitude,
        )

    @classmethod
    def from_ewkb(cls, raw: bytes | bytearray | memoryview) -> GeoPoint:
        """Decode little- or big-endian PostGIS EWKB 2D Point and verify SRID 4326."""
        data = bytes(raw)
        if len(data) != _EWKB_POINT_SRID_LENGTH:
            raise ValueError(
                f"Expected {_EWKB_POINT_SRID_LENGTH}-byte EWKB point, got {len(data)} bytes."
            )
        byte_order = data[0]
        if byte_order == 1:
            endian = "<"
        elif byte_order == 0:
            endian = ">"
        else:
            raise ValueError(f"Unsupported EWKB byte order marker: {byte_order!r}")
        geom_type, srid, lon, lat = struct.unpack(f"{endian}II2d", data[1:])
        if geom_type != _EWKB_POINT_WITH_SRID or srid != _WGS84_SRID:
            raise ValueError(
                f"Unsupported EWKB geometry type/SRID: type=0x{geom_type:08x}, srid={srid}"
            )
        return cls(longitude=lon, latitude=lat)


class GeometryPoint4326(UserDefinedType[GeoPoint]):
    """Thin SQLAlchemy PostGIS geometry(Point, 4326) type using structural EWKB round-trip."""

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        _ = kw
        return "geometry(Point, 4326)"

    def bind_expression(self, bindvalue: Any) -> ColumnElement[Any]:
        return func.ST_GeomFromEWKB(bindvalue)

    def column_expression(self, col: Any) -> ColumnElement[Any]:
        return func.ST_AsEWKB(col, type_=self)

    def bind_processor(self, dialect: Any) -> Any:
        _ = dialect

        def _process(value: GeoPoint | bytes | bytearray | memoryview | None) -> bytes | None:
            if value is None:
                return None
            if isinstance(value, GeoPoint):
                return value.to_ewkb()
            return bytes(value)

        return _process

    def result_processor(self, dialect: Any, coltype: Any) -> Any:
        _ = (dialect, coltype)

        def _process(value: bytes | bytearray | memoryview | str | None) -> GeoPoint | None:
            if value is None:
                return None
            if isinstance(value, str):
                return GeoPoint.from_ewkt(value)
            return GeoPoint.from_ewkb(value)

        return _process


class SpikeBase(DeclarativeBase):
    """Isolated SQLAlchemy metadata for disposable AUTH-01/DATA-01 spike tables."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class SpikeAccountModel(SpikeBase):
    """Minimal two-account mapping table proving issuer/subject uniqueness and self-only RLS."""

    __tablename__ = "spike_accounts"
    __table_args__ = (
        UniqueConstraint("issuer", "external_subject", name="uq_spike_accounts_external"),
        CheckConstraint("btrim(display_label) <> ''", name="display_label_non_empty"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    issuer: Mapped[str] = mapped_column(String(255), nullable=False)
    external_subject: Mapped[str] = mapped_column(String(255), nullable=False)
    external_identity_hash: Mapped[str] = mapped_column(String(75), nullable=False, unique=True)
    display_label: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SpikePrivateResourceModel(SpikeBase):
    """Minimal private resource proving ownership RLS, constraints, versioning, and PostGIS."""

    __tablename__ = "spike_private_resources"
    __table_args__ = (
        CheckConstraint("visibility = 'private'", name="visibility_private_only"),
        CheckConstraint("btrim(title) <> ''", name="title_non_empty"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(
            "location IS NULL OR ("
            "ST_SRID(location) = 4326 "
            "AND ST_X(location) BETWEEN -180 AND 180 "
            "AND ST_Y(location) BETWEEN -90 AND 90)",
            name="location_wgs84_bounds",
        ),
        Index("ix_spike_private_resources_owner_id", "owner_account_id"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    owner_account_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("spike_accounts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, server_default="private")
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    secret_note: Mapped[str] = mapped_column(String(500), nullable=False)
    location: Mapped[GeoPoint | None] = mapped_column(GeometryPoint4326(), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SpikeAccountRepository:
    """Repository flushing account queries within the caller's UoW (never commits)."""

    async def find_by_external_identity(
        self,
        session: AsyncSession,
        *,
        issuer: str,
        external_subject: str,
    ) -> SpikeAccountModel | None:
        ext_hash = derive_external_identity_hash(issuer, external_subject)
        return (
            await session.scalars(
                select(SpikeAccountModel).where(
                    SpikeAccountModel.external_identity_hash == ext_hash,
                    SpikeAccountModel.issuer == issuer,
                    SpikeAccountModel.external_subject == external_subject,
                )
            )
        ).one_or_none()


class SpikePrivateResourceRepository:
    """Repository flushing private resource persistence within UoW (never commits)."""

    async def add(
        self,
        session: AsyncSession,
        resource: SpikePrivateResourceModel,
    ) -> SpikePrivateResourceModel:
        session.add(resource)
        await session.flush()
        return resource

    async def list_for_owner(
        self,
        session: AsyncSession,
        *,
        owner_account_id: UUID,
    ) -> list[SpikePrivateResourceModel]:
        rows = (
            await session.scalars(
                select(SpikePrivateResourceModel)
                .where(SpikePrivateResourceModel.owner_account_id == owner_account_id)
                .order_by(SpikePrivateResourceModel.created_at.asc(), SpikePrivateResourceModel.id)
            )
        ).all()
        return list(rows)

    async def get_by_id(
        self,
        session: AsyncSession,
        *,
        resource_id: UUID,
    ) -> SpikePrivateResourceModel | None:
        return (
            await session.scalars(
                select(SpikePrivateResourceModel).where(SpikePrivateResourceModel.id == resource_id)
            )
        ).one_or_none()

    async def update_with_optimistic_version(
        self,
        session: AsyncSession,
        *,
        resource_id: UUID,
        owner_account_id: UUID,
        expected_version: int,
        title: str,
        secret_note: str,
        location: GeoPoint | None,
        updated_at: datetime,
    ) -> SpikePrivateResourceModel | None:
        updated = (
            await session.scalars(
                update(SpikePrivateResourceModel)
                .where(
                    SpikePrivateResourceModel.id == resource_id,
                    SpikePrivateResourceModel.owner_account_id == owner_account_id,
                    SpikePrivateResourceModel.version == expected_version,
                )
                .values(
                    title=title,
                    secret_note=secret_note,
                    location=location,
                    version=SpikePrivateResourceModel.version + 1,
                    updated_at=updated_at,
                )
                .returning(SpikePrivateResourceModel)
            )
        ).one_or_none()
        await session.flush()
        return updated

    async def delete_by_id(
        self,
        session: AsyncSession,
        *,
        resource_id: UUID,
        owner_account_id: UUID,
    ) -> bool:
        deleted_id = (
            await session.scalars(
                delete(SpikePrivateResourceModel)
                .where(
                    SpikePrivateResourceModel.id == resource_id,
                    SpikePrivateResourceModel.owner_account_id == owner_account_id,
                )
                .returning(SpikePrivateResourceModel.id)
            )
        ).one_or_none()
        await session.flush()
        return deleted_id is not None


class PrivateResourceOwnershipAuthorizer(Authorizer):
    """Deny-by-default authorizer enforcing strict single-owner access for R1 Private resources."""

    _ACCOUNT_SCOPED_ACTIONS: frozenset[str] = frozenset(
        {"private_resource.create", "private_resource.list"}
    )
    _OWNER_SCOPED_ACTIONS: frozenset[str] = frozenset(
        {"private_resource.read", "private_resource.update", "private_resource.delete"}
    )

    async def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        if request.resource_type != "private_resource":
            return AuthorizationDecision(
                allowed=False,
                reason="Access denied by default policy for unsupported resource type.",
            )
        caller_account_id = request.principal.internal_account_id
        if not caller_account_id:
            return AuthorizationDecision(
                allowed=False,
                reason="Verified caller has no mapped internal account.",
            )
        if request.action in self._ACCOUNT_SCOPED_ACTIONS:
            return AuthorizationDecision(
                allowed=True,
                reason="Authenticated account is permitted to manage its own private resources.",
            )
        if request.action in self._OWNER_SCOPED_ACTIONS:
            if (
                request.owner_account_id is not None
                and request.owner_account_id == caller_account_id
            ):
                return AuthorizationDecision(
                    allowed=True,
                    reason="Caller owns the private resource.",
                )
            return AuthorizationDecision(
                allowed=False,
                reason="Caller does not own the requested private resource.",
            )
        return AuthorizationDecision(
            allowed=False,
            reason="Access denied by default policy for unregistered action.",
        )


class GeoPointPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    longitude: float = Field(ge=-180.0, le=180.0)
    latitude: float = Field(ge=-90.0, le=90.0)


class CreatePrivateResourceRequest(BaseModel):
    # Strict extra="forbid" ensures client-supplied owner_account_id or role fields are rejected.
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=160)
    secret_note: str = Field(min_length=1, max_length=500)
    location: GeoPointPayload | None = None


class UpdatePrivateResourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=160)
    secret_note: str = Field(min_length=1, max_length=500)
    location: GeoPointPayload | None = None


class PrivateResourceResponse(BaseModel):
    id: UUID
    owner_account_id: UUID
    visibility: str
    title: str
    secret_note: str
    location: GeoPointPayload | None
    version: int


def _to_response(model: SpikePrivateResourceModel) -> PrivateResourceResponse:
    return PrivateResourceResponse(
        id=model.id,
        owner_account_id=model.owner_account_id,
        visibility=model.visibility,
        title=model.title,
        secret_note=model.secret_note,
        location=(
            GeoPointPayload(
                longitude=model.location.longitude,
                latitude=model.location.latitude,
            )
            if model.location is not None
            else None
        ),
        version=model.version,
    )


async def _resolve_account_principal_and_bind_rls(
    uow: SqlAlchemyUnitOfWork,
    account_repo: SpikeAccountRepository,
    principal: Principal,
) -> tuple[Principal, UUID]:
    """Bind external identity hash for self-only account lookup, then elevate UoW to account RLS."""
    await uow.bind_actor_context(DbActorContext.from_principal(principal))
    account = await account_repo.find_by_external_identity(
        uow.session,
        issuer=principal.issuer,
        external_subject=principal.subject,
    )
    if account is None:
        raise AppError(
            code=ErrorCode.FORBIDDEN,
            detail="You do not have permission to perform this action.",
        )
    mapped_principal = Principal(
        issuer=principal.issuer,
        subject=principal.subject,
        scopes=principal.scopes,
        token_id=principal.token_id,
        internal_account_id=str(account.id),
    )
    await uow.bind_actor_context(DbActorContext.from_principal(mapped_principal))
    return mapped_principal, account.id


def create_spike_private_resource_router(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    clock: Clock,
) -> APIRouter:
    """Test-only FastAPI router for AUTH-01/DATA-01; never mounted on the production app."""
    router = APIRouter(prefix="/_spike/private-resources", tags=["SpikeAuthData"])
    account_repo = SpikeAccountRepository()
    resource_repo = SpikePrivateResourceRepository()
    audit_writer = AuditWriter(clock=clock)

    @router.post(
        "",
        status_code=status.HTTP_201_CREATED,
        response_model=PrivateResourceResponse,
    )
    async def create_private_resource(
        request: Request,
        payload: CreatePrivateResourceRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        authorizer: Annotated[Authorizer, Depends(get_authorizer)],
    ) -> PrivateResourceResponse:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            mapped, account_id = await _resolve_account_principal_and_bind_rls(
                uow, account_repo, principal
            )
            await require_authorized(
                authorizer,
                AuthorizationRequest(
                    principal=mapped,
                    action="private_resource.create",
                    resource_type="private_resource",
                ),
            )
            now = clock.now()
            model = SpikePrivateResourceModel(
                id=uuid4(),
                owner_account_id=account_id,
                visibility="private",
                title=payload.title.strip(),
                secret_note=payload.secret_note,
                location=(
                    GeoPoint(payload.location.longitude, payload.location.latitude)
                    if payload.location is not None
                    else None
                ),
                version=1,
                created_at=now,
                updated_at=now,
            )
            created = await resource_repo.add(uow.session, model)
            await audit_writer.record(
                uow.session,
                build_audit_event_for_principal(
                    mapped,
                    action="spike.private_resource.created",
                    target_type="spike_private_resource",
                    target_id=str(created.id),
                    after_version=created.version,
                    request_id=getattr(request.state, "request_id", None),
                    metadata={"outcome": "created"},
                ),
            )
            await uow.commit()
            return _to_response(created)

    @router.get("", response_model=list[PrivateResourceResponse])
    async def list_private_resources(
        principal: Annotated[Principal, Depends(get_current_principal)],
        authorizer: Annotated[Authorizer, Depends(get_authorizer)],
    ) -> list[PrivateResourceResponse]:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            mapped, account_id = await _resolve_account_principal_and_bind_rls(
                uow, account_repo, principal
            )
            await require_authorized(
                authorizer,
                AuthorizationRequest(
                    principal=mapped,
                    action="private_resource.list",
                    resource_type="private_resource",
                ),
            )
            rows = await resource_repo.list_for_owner(uow.session, owner_account_id=account_id)
            return [_to_response(row) for row in rows]

    @router.get("/{resource_id}", response_model=PrivateResourceResponse)
    async def get_private_resource(
        resource_id: UUID,
        principal: Annotated[Principal, Depends(get_current_principal)],
        authorizer: Annotated[Authorizer, Depends(get_authorizer)],
    ) -> PrivateResourceResponse:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            mapped, _ = await _resolve_account_principal_and_bind_rls(uow, account_repo, principal)
            row = await resource_repo.get_by_id(uow.session, resource_id=resource_id)
            if row is None:
                # RLS hides non-owned rows as absent to avoid cross-account existence disclosure.
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested private resource was not found.",
                )
            await require_authorized(
                authorizer,
                AuthorizationRequest(
                    principal=mapped,
                    action="private_resource.read",
                    resource_type="private_resource",
                    resource_id=str(row.id),
                    owner_account_id=str(row.owner_account_id),
                ),
            )
            return _to_response(row)

    @router.patch("/{resource_id}", response_model=PrivateResourceResponse)
    async def update_private_resource(
        request: Request,
        resource_id: UUID,
        payload: UpdatePrivateResourceRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        authorizer: Annotated[Authorizer, Depends(get_authorizer)],
    ) -> PrivateResourceResponse:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            mapped, account_id = await _resolve_account_principal_and_bind_rls(
                uow, account_repo, principal
            )
            existing = await resource_repo.get_by_id(uow.session, resource_id=resource_id)
            if existing is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested private resource was not found.",
                )
            await require_authorized(
                authorizer,
                AuthorizationRequest(
                    principal=mapped,
                    action="private_resource.update",
                    resource_type="private_resource",
                    resource_id=str(existing.id),
                    owner_account_id=str(existing.owner_account_id),
                ),
            )
            previous_version = existing.version
            updated = await resource_repo.update_with_optimistic_version(
                uow.session,
                resource_id=resource_id,
                owner_account_id=account_id,
                expected_version=payload.expected_version,
                title=payload.title.strip(),
                secret_note=payload.secret_note,
                location=(
                    GeoPoint(payload.location.longitude, payload.location.latitude)
                    if payload.location is not None
                    else None
                ),
                updated_at=clock.now(),
            )
            if updated is None:
                raise AppError(
                    code=ErrorCode.VERSION_CONFLICT,
                    detail="The private resource was modified concurrently; refresh and retry.",
                )
            await audit_writer.record(
                uow.session,
                build_audit_event_for_principal(
                    mapped,
                    action="spike.private_resource.updated",
                    target_type="spike_private_resource",
                    target_id=str(updated.id),
                    before_version=previous_version,
                    after_version=updated.version,
                    request_id=getattr(request.state, "request_id", None),
                    metadata={"changed_fields": ["title", "secret_note", "location"]},
                ),
            )
            await uow.commit()
            return _to_response(updated)

    @router.delete("/{resource_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def delete_private_resource(
        request: Request,
        resource_id: UUID,
        principal: Annotated[Principal, Depends(get_current_principal)],
        authorizer: Annotated[Authorizer, Depends(get_authorizer)],
    ) -> Response:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            mapped, account_id = await _resolve_account_principal_and_bind_rls(
                uow, account_repo, principal
            )
            existing = await resource_repo.get_by_id(uow.session, resource_id=resource_id)
            if existing is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested private resource was not found.",
                )
            await require_authorized(
                authorizer,
                AuthorizationRequest(
                    principal=mapped,
                    action="private_resource.delete",
                    resource_type="private_resource",
                    resource_id=str(existing.id),
                    owner_account_id=str(existing.owner_account_id),
                ),
            )
            deleted = await resource_repo.delete_by_id(
                uow.session,
                resource_id=resource_id,
                owner_account_id=account_id,
            )
            if not deleted:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested private resource was not found.",
                )
            await audit_writer.record(
                uow.session,
                build_audit_event_for_principal(
                    mapped,
                    action="spike.private_resource.deleted",
                    target_type="spike_private_resource",
                    target_id=str(resource_id),
                    before_version=existing.version,
                    request_id=getattr(request.state, "request_id", None),
                    metadata={"outcome": "deleted"},
                ),
            )
            await uow.commit()
            return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.post("/_unregistered-action", status_code=status.HTTP_200_OK)
    async def unregistered_action_probe(
        principal: Annotated[Principal, Depends(get_current_principal)],
        authorizer: Annotated[Authorizer, Depends(get_authorizer)],
    ) -> dict[str, str]:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            mapped, _ = await _resolve_account_principal_and_bind_rls(uow, account_repo, principal)
            await require_authorized(
                authorizer,
                AuthorizationRequest(
                    principal=mapped,
                    action="private_resource.export_all",
                    resource_type="private_resource",
                ),
            )
            return {"status": "unexpected"}  # pragma: no cover

    return router
