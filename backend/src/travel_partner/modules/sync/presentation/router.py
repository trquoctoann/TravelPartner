from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response, status

from travel_partner.api.dependencies import get_current_principal
from travel_partner.api.errors import PROBLEM_MEDIA_TYPE, ProblemDetails, resolve_request_id
from travel_partner.api.strict_json import StrictJsonRoute
from travel_partner.core.auth import Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.sync.application.service import (
    ExecuteSyncCommandInput,
    SyncService,
    SyncTripPayloadInput,
)
from travel_partner.modules.sync.domain.entities import (
    DEFAULT_SYNC_CHANGES_LIMIT,
    MAX_SYNC_CHANGES_LIMIT,
    SyncCommandType,
)
from travel_partner.modules.sync.presentation.schemas import (
    AuthorizedScopeResponse,
    EntitlementEventResponse,
    ExecuteSyncCommandRequest,
    SyncChangeResponse,
    SyncChangesResponse,
    SyncCommandResponse,
    SyncSnapshotResponse,
    TripTombstoneResponse,
)
from travel_partner.modules.trips.presentation.schemas import TripResponse


def _problem_response(description: str) -> dict[str, Any]:
    return {
        "description": description,
        "model": ProblemDetails,
        "content": {PROBLEM_MEDIA_TYPE: {}},
    }


def _get_sync_service(request: Request) -> SyncService:
    service: SyncService | None = getattr(request.app.state, "sync_service", None)
    if service is None:
        raise AppError(
            code=ErrorCode.DEPENDENCY_UNAVAILABLE,
            detail="Sync persistence service is unavailable.",
        )
    return service


def _get_correlation_id(request: Request) -> str | None:
    corr = getattr(request.state, "correlation_id", None)
    return corr if isinstance(corr, str) and corr else None


def create_sync_router() -> APIRouter:
    """Create R1.0 local-first sync protocol routes (commands, changes, snapshot)."""
    router = APIRouter(
        prefix="/api/v1/sync",
        tags=["Sync"],
        route_class=StrictJsonRoute,
    )

    @router.post(
        "/commands",
        operation_id="executeSyncCommand",
        summary="Execute or replay an idempotent Solo Trip sync command",
        description=(
            "Single authoritative write path for R1.0 Solo Trip mutations (`trip.create`, "
            "`trip.update`, `trip.delete`). Enforces signed session checks, active ownership, "
            "180-day UNIQUE(actor_id, operation_id) idempotency, 120-day offline age cutoff, "
            "optimistic base_version concurrency, and atomic domain/change-feed/audit commits."
        ),
        response_model=SyncCommandResponse,
        status_code=status.HTTP_200_OK,
        responses={
            201: {
                "description": "New Solo Trip created atomically with membership and sync log.",
                "model": SyncCommandResponse,
            },
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session, revoked scope, or scope."),
            404: _problem_response("Target trip does not exist or is not owned by the caller."),
            409: _problem_response(
                "Version conflict, idempotency mismatch, in-progress retry, or expired >120d op."
            ),
            422: _problem_response("Invalid JSON or command payload validation failure."),
            426: _problem_response("Unsupported sync_protocol_version."),
            503: _problem_response(
                "Authentication is not configured or a required dependency is unavailable."
            ),
        },
    )
    async def execute_sync_command(
        request: Request,
        response: Response,
        body: ExecuteSyncCommandRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[SyncService, Depends(_get_sync_service)],
    ) -> SyncCommandResponse:
        ack = await service.execute_sync_command(
            principal,
            ExecuteSyncCommandInput(
                operation_id=body.operation_id,
                device_id=body.device_id,
                sync_protocol_version=body.sync_protocol_version,
                command_type=SyncCommandType(body.command_type),
                entity_id=body.entity_id,
                base_version=body.base_version,
                client_created_at=body.client_created_at,
                payload=SyncTripPayloadInput(
                    title=body.payload.title,
                    destination_summary=body.payload.destination_summary,
                    notes=body.payload.notes,
                    base_currency=body.payload.base_currency,
                    expected_travelers=body.payload.expected_travelers,
                    start_timezone=body.payload.start_timezone,
                    end_timezone=body.payload.end_timezone,
                    start_at_utc=body.payload.start_at_utc,
                    end_at_utc=body.payload.end_at_utc,
                    provided_fields=frozenset(body.payload.model_fields_set),
                ),
            ),
            request_id=resolve_request_id(request),
            correlation_id=_get_correlation_id(request),
        )
        response.status_code = ack.status_code
        return SyncCommandResponse.from_ack(ack)

    @router.get(
        "/changes",
        operation_id="pullSyncChanges",
        summary="Pull commit-safe incremental sync changes and entitlement events",
        description=(
            "Executes inside REPEATABLE READ READ ONLY using pg_snapshot_xmin so reversed "
            "concurrent commits are never skipped. Returns 410 SYNC_CURSOR_EXPIRED with "
            "attached entitlement_events when cursor falls behind server retention."
        ),
        response_model=SyncChangesResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session, inactive account, or scope."),
            410: _problem_response(
                "Requested cursor expired below server compaction watermark; snapshot required."
            ),
            422: _problem_response("Invalid cursor, control_cursor, or limit query parameter."),
            426: _problem_response("Unsupported protocol_version."),
            503: _problem_response(
                "Authentication is not configured or a required dependency is unavailable."
            ),
        },
    )
    async def pull_sync_changes(
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[SyncService, Depends(_get_sync_service)],
        cursor: str = Query(
            default="0:0",
            description="Composite '<commit_xid>:<change_seq>' domain cursor.",
        ),
        control_cursor: str = Query(
            default="0:0",
            description="Composite '<commit_xid>:<control_seq>' entitlement control cursor.",
        ),
        limit: int = Query(
            default=DEFAULT_SYNC_CHANGES_LIMIT,
            ge=1,
            le=MAX_SYNC_CHANGES_LIMIT,
            description="Maximum number of domain changes to return (1..200).",
        ),
        protocol_version: int = Query(
            default=1,
            ge=0,
            description="Client sync protocol version.",
        ),
    ) -> SyncChangesResponse:
        page = await service.pull_sync_changes(
            principal,
            cursor=cursor,
            control_cursor=control_cursor,
            limit=limit,
            protocol_version=protocol_version,
        )
        return SyncChangesResponse(
            protocol_version=page.protocol_version,
            entitlement_events=[
                EntitlementEventResponse.from_domain(ev) for ev in page.entitlement_events
            ],
            next_control_cursor=page.next_control_cursor,
            changes=[SyncChangeResponse.from_domain(ch) for ch in page.changes],
            next_cursor=page.next_cursor,
            has_more=page.has_more,
            server_time=page.server_time,
        )

    @router.get(
        "/snapshot",
        operation_id="getSyncSnapshot",
        summary="Fetch consistent full resync snapshot with JCS SHA-256 checksum",
        description=(
            "Executes inside REPEATABLE READ READ ONLY anchored strictly below pg_snapshot_xmin, "
            "returning authorized scopes, active Solo Trips, minimal tombstones, and a canonical "
            "RFC 8785 JCS SHA-256 checksum."
        ),
        response_model=SyncSnapshotResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session, inactive account, or scope."),
            422: _problem_response("Invalid query parameter."),
            426: _problem_response("Unsupported protocol_version."),
            503: _problem_response(
                "Authentication is not configured or a required dependency is unavailable."
            ),
        },
    )
    async def get_sync_snapshot(
        principal: Annotated[Principal, Depends(get_current_principal)],
        service: Annotated[SyncService, Depends(_get_sync_service)],
        protocol_version: int = Query(
            default=1,
            ge=0,
            description="Client sync protocol version.",
        ),
    ) -> SyncSnapshotResponse:
        snap = await service.get_sync_snapshot(principal, protocol_version=protocol_version)
        tombstones: list[TripTombstoneResponse] = []
        for trip in snap.tombstones:
            if trip.deleted_at is None:
                continue
            tombstones.append(
                TripTombstoneResponse(
                    id=trip.id,
                    scope_id=trip.scope_id,
                    version=trip.version,
                    deleted_at=trip.deleted_at,
                    updated_at=trip.updated_at,
                )
            )
        return SyncSnapshotResponse(
            protocol_version=snap.protocol_version,
            snapshot_cursor=snap.snapshot_cursor,
            latest_control_cursor=snap.latest_control_cursor,
            authorized_scopes=[
                AuthorizedScopeResponse.from_domain(scope) for scope in snap.authorized_scopes
            ],
            items=[TripResponse.from_domain(trip) for trip in snap.items],
            tombstones=tombstones,
            checksum_sha256=snap.checksum_sha256,
            generated_at=snap.generated_at,
        )

    return router
