from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response, status
from pydantic import ValidationError

from travel_partner.api.dependencies import get_current_principal
from travel_partner.api.errors import (
    PROBLEM_MEDIA_TYPE,
    ProblemDetails,
    resolve_request_id,
    sanitize_validation_errors,
)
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
    V1_SYNC_COMMAND_TYPES,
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
    SyncTripCommandPayload,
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


def _coerce_trip_payload(raw_payload: dict[str, Any]) -> SyncTripPayloadInput:
    try:
        parsed = SyncTripCommandPayload.model_validate(raw_payload)
    except ValidationError as exc:
        sanitized = sanitize_validation_errors(exc.errors())
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            detail="Request validation failed.",
            validation_issues=tuple(
                {
                    "field": f"body.payload.{issue.field}"
                    if not issue.field.startswith("body.")
                    else issue.field,
                    "code": issue.code,
                    "message": issue.message,
                }
                for issue in sanitized
            ),
        ) from exc
    return SyncTripPayloadInput(
        title=parsed.title,
        destination_summary=parsed.destination_summary,
        notes=parsed.notes,
        base_currency=parsed.base_currency,
        expected_travelers=parsed.expected_travelers,
        start_timezone=parsed.start_timezone,
        end_timezone=parsed.end_timezone,
        start_at_utc=parsed.start_at_utc,
        end_at_utc=parsed.end_at_utc,
        provided_fields=frozenset(parsed.model_fields_set),
    )


def create_sync_router() -> APIRouter:
    """Create R1.0 (v1), R1.1 (v2), and R1.2-B2 (v3) local-first sync protocol routes."""
    router = APIRouter(
        prefix="/api/v1/sync",
        tags=["Sync"],
        route_class=StrictJsonRoute,
    )

    @router.post(
        "/commands",
        operation_id="executeSyncCommand",
        summary="Execute or replay an idempotent sync command (v1, v2, and v3)",
        description=(
            "Single authoritative write path for Solo Trip (v1), CandidateRoute/Plan/Budget/Places "
            "(v2), and Execution Schedule/Booking/Lodging/Checklist (v3) commands. Enforces signed "
            "session checks, active ownership, 180-day UNIQUE(actor_id, operation_id) idempotency, "
            "120-day offline age cutoff, optimistic base_version concurrency, and atomic "
            "multi-entity commits."
        ),
        response_model=SyncCommandResponse,
        status_code=status.HTTP_200_OK,
        responses={
            201: {
                "description": (
                    "New synced entity (Trip, CandidateRoute, Place, WishlistItem, ScheduleItem, "
                    "Booking, TripLodging, or ChecklistItem) created atomically with sync log."
                ),
                "model": SyncCommandResponse,
            },
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session, revoked scope, or scope."),
            404: _problem_response("Target entity does not exist or is not owned by the caller."),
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
        cmd_type = SyncCommandType(body.command_type)
        raw_payload_dict = body.payload.model_dump(exclude_unset=True)
        if cmd_type in V1_SYNC_COMMAND_TYPES:
            trip_payload = _coerce_trip_payload(raw_payload_dict)
            raw_dict: dict[str, Any] | None = None
        else:
            trip_payload = SyncTripPayloadInput()
            raw_dict = raw_payload_dict
        ack = await service.execute_sync_command(
            principal,
            ExecuteSyncCommandInput(
                operation_id=body.operation_id,
                device_id=body.device_id,
                sync_protocol_version=body.sync_protocol_version,
                command_type=cmd_type,
                entity_id=body.entity_id,
                base_version=body.base_version,
                client_created_at=body.client_created_at,
                payload=trip_payload,
                raw_payload=raw_dict,
            ),
            request_id=resolve_request_id(request),
            correlation_id=_get_correlation_id(request),
        )
        response.status_code = ack.status_code
        return SyncCommandResponse.from_ack(ack)

    @router.get(
        "/changes",
        operation_id="pullSyncChanges",
        summary="Pull commit-safe incremental sync changes and entitlement events (v1, v2, and v3)",
        description=(
            "Executes inside REPEATABLE READ READ ONLY using pg_snapshot_xmin so reversed "
            "concurrent commits are never skipped. Returns 410 SYNC_CURSOR_EXPIRED with "
            "attached entitlement_events when cursor falls behind retention or when a non-zero "
            "lower-version cursor (bare v1 on v2/v3 or v2: on v3) is passed."
        ),
        response_model=SyncChangesResponse,
        responses={
            401: _problem_response("Unauthenticated or revoked session."),
            403: _problem_response("Unbootstrapped account/session, inactive account, or scope."),
            410: _problem_response(
                "Requested cursor expired or lower-version cursor used on v2/v3; snapshot required."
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
            description=(
                "Composite '<commit_xid>:<change_seq>' (v1), 'v2:<xid>:<seq>' (v2), "
                "or 'v3:<xid>:<seq>' (v3)."
            ),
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
            description="Client sync protocol version (1, 2, or 3).",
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
            changes=[
                SyncChangeResponse.from_domain(ch, protocol_version=page.protocol_version)
                for ch in page.changes
            ],
            next_cursor=page.next_cursor,
            has_more=page.has_more,
            server_time=page.server_time,
        )

    @router.get(
        "/snapshot",
        operation_id="getSyncSnapshot",
        summary="Fetch consistent full resync snapshot with JCS SHA-256 checksum (v1, v2, and v3)",
        description=(
            "Executes inside REPEATABLE READ READ ONLY anchored strictly below pg_snapshot_xmin, "
            "returning authorized scopes, active Trips (plus R1.1 collections when "
            "protocol_version>=2 and R1.2-B2 bookings, schedule_items, trip_lodgings, and "
            "checklist_items when protocol_version=3), minimal tombstones, and a canonical "
            "RFC 8785 JCS SHA-256 checksum."
        ),
        response_model=SyncSnapshotResponse,
        response_model_exclude_unset=True,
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
            description="Client sync protocol version (1, 2, or 3).",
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
        route_tombstones: list[TripTombstoneResponse] | None = None
        if snap.candidate_route_tombstones is not None:
            route_tombstones = [
                TripTombstoneResponse(
                    id=r.id,
                    scope_id=r.scope_id,
                    version=r.version,
                    deleted_at=r.deleted_at,
                    updated_at=r.updated_at,
                )
                for r in snap.candidate_route_tombstones
                if r.deleted_at is not None
            ]
        wishlist_tombstones: list[TripTombstoneResponse] | None = None
        if snap.wishlist_item_tombstones is not None:
            wishlist_tombstones = [
                TripTombstoneResponse(
                    id=w.id,
                    scope_id=w.scope_id,
                    version=w.version,
                    deleted_at=w.deleted_at,
                    updated_at=w.updated_at,
                )
                for w in snap.wishlist_item_tombstones
                if w.deleted_at is not None
            ]
        booking_tombstones: list[TripTombstoneResponse] | None = None
        if snap.booking_tombstones is not None:
            booking_tombstones = [
                TripTombstoneResponse(
                    id=bk.id,
                    scope_id=bk.scope_id,
                    version=bk.version,
                    deleted_at=bk.deleted_at,
                    updated_at=bk.updated_at,
                )
                for bk in snap.booking_tombstones
                if bk.deleted_at is not None
            ]
        schedule_item_tombstones: list[TripTombstoneResponse] | None = None
        if snap.schedule_item_tombstones is not None:
            schedule_item_tombstones = [
                TripTombstoneResponse(
                    id=si.id,
                    scope_id=si.scope_id,
                    version=si.version,
                    deleted_at=si.deleted_at,
                    updated_at=si.updated_at,
                )
                for si in snap.schedule_item_tombstones
                if si.deleted_at is not None
            ]
        lodging_tombstones: list[TripTombstoneResponse] | None = None
        if snap.trip_lodging_tombstones is not None:
            lodging_tombstones = [
                TripTombstoneResponse(
                    id=lg.id,
                    scope_id=lg.scope_id,
                    version=lg.version,
                    deleted_at=lg.deleted_at,
                    updated_at=lg.updated_at,
                )
                for lg in snap.trip_lodging_tombstones
                if lg.deleted_at is not None
            ]
        checklist_tombstones: list[TripTombstoneResponse] | None = None
        if snap.checklist_item_tombstones is not None:
            checklist_tombstones = [
                TripTombstoneResponse(
                    id=cl.id,
                    scope_id=cl.scope_id,
                    version=cl.version,
                    deleted_at=cl.deleted_at,
                    updated_at=cl.updated_at,
                )
                for cl in snap.checklist_item_tombstones
                if cl.deleted_at is not None
            ]
        return SyncSnapshotResponse(
            protocol_version=snap.protocol_version,
            snapshot_cursor=snap.snapshot_cursor,
            latest_control_cursor=snap.latest_control_cursor,
            authorized_scopes=[
                AuthorizedScopeResponse.from_domain(scope) for scope in snap.authorized_scopes
            ],
            items=[
                TripResponse.from_domain(trip, include_v3_fields=(snap.protocol_version >= 3))
                for trip in snap.items
            ],
            tombstones=tombstones,
            candidate_routes=(
                [r.to_sync_dto() for r in snap.candidate_routes]
                if snap.candidate_routes is not None
                else None
            ),
            candidate_route_tombstones=route_tombstones,
            trip_plans=(
                [p.to_sync_dto() for p in snap.trip_plans] if snap.trip_plans is not None else None
            ),
            trip_budgets=(
                [b.to_sync_dto() for b in snap.trip_budgets]
                if snap.trip_budgets is not None
                else None
            ),
            places=([p.to_sync_dto() for p in snap.places] if snap.places is not None else None),
            wishlist_items=(
                [w.to_sync_dto() for w in snap.wishlist_items]
                if snap.wishlist_items is not None
                else None
            ),
            wishlist_item_tombstones=wishlist_tombstones,
            bookings=(
                [bk.to_sync_dto() for bk in snap.bookings] if snap.bookings is not None else None
            ),
            booking_tombstones=booking_tombstones,
            schedule_items=(
                [si.to_sync_dto() for si in snap.schedule_items]
                if snap.schedule_items is not None
                else None
            ),
            schedule_item_tombstones=schedule_item_tombstones,
            trip_lodgings=(
                [lg.to_sync_dto() for lg in snap.trip_lodgings]
                if snap.trip_lodgings is not None
                else None
            ),
            trip_lodging_tombstones=lodging_tombstones,
            checklist_items=(
                [cl.to_sync_dto() for cl in snap.checklist_items]
                if snap.checklist_items is not None
                else None
            ),
            checklist_item_tombstones=checklist_tombstones,
            checksum_sha256=snap.checksum_sha256,
            generated_at=snap.generated_at,
        )

    return router
