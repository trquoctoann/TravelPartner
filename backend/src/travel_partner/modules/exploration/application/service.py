from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from travel_partner.core.auth import AuthorizationRequest, Authorizer, Principal, require_authorized
from travel_partner.core.clock import Clock, SystemUtcClock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.preview_tokens import (
    DEFAULT_PREVIEW_TTL_SECONDS,
    PreviewTokenClaims,
    PreviewTokenSigner,
)
from travel_partner.modules.accounts.application.service import (
    resolve_authenticated_account_session,
)
from travel_partner.modules.exploration.application.ports import ExplorationReadUnitOfWorkFactory
from travel_partner.modules.exploration.application.structure_codec import (
    parse_and_canonicalize_candidate_structure_command,
    serialize_candidate_preview,
)
from travel_partner.modules.exploration.domain.entities import (
    ROUTE_RULE_SET_VERSION,
    CandidateRouteValidation,
    RouteInvariantError,
)
from travel_partner.modules.exploration.domain.records import StoredCandidateRoute
from travel_partner.modules.exploration.domain.structure import (
    CandidateRouteImpactPreview,
    preview_candidate_route_structure_change,
)
from travel_partner.modules.finance.domain.budget import (
    RouteComparisonEntry,
    RouteCostRollupResult,
    compare_candidate_routes,
)
from travel_partner.modules.trips.domain.entities import (
    MembershipStatus,
    Trip,
    TripStatus,
    format_utc_iso,
)


@dataclass(frozen=True, slots=True)
class CandidateRouteSummaryItem:
    route: StoredCandidateRoute
    validation: CandidateRouteValidation
    rollup: RouteCostRollupResult


@dataclass(frozen=True, slots=True)
class CandidateRouteListResult:
    trip: Trip
    items: tuple[CandidateRouteSummaryItem, ...]


@dataclass(frozen=True, slots=True)
class CandidateRouteComparisonRow:
    route: StoredCandidateRoute
    validation: CandidateRouteValidation
    comparison: RouteComparisonEntry
    fx_observed_dates_utc: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CandidateRouteComparisonResult:
    trip: Trip
    anchor_route_id: UUID | None
    entries: tuple[CandidateRouteComparisonRow, ...]


@dataclass(frozen=True, slots=True)
class CandidateRouteStructurePreviewResult:
    preview: CandidateRouteImpactPreview
    signed_preview_token: str
    serialized: dict[str, Any]


class ExplorationService:
    """Read-only application service for Exploring CandidateRoutes, Comparison, and Previews."""

    def __init__(
        self,
        *,
        uow_factory: ExplorationReadUnitOfWorkFactory,
        authorizer: Authorizer,
        clock: Clock | None = None,
        preview_token_signer: PreviewTokenSigner | None = None,
        route_rule_set_version: str = ROUTE_RULE_SET_VERSION,
    ) -> None:
        self._uow_factory = uow_factory
        self._authorizer = authorizer
        self._clock = clock if clock is not None else SystemUtcClock()
        self._preview_signer = (
            preview_token_signer
            if preview_token_signer is not None
            else PreviewTokenSigner.generate()
        )
        self._route_rule_set_version = route_rule_set_version

    async def list_candidate_routes(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
    ) -> CandidateRouteListResult:
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="route.list",
                    resource_type="trip",
                    resource_id=str(trip_id),
                    owner_account_id=str(auth.account.id),
                ),
            )
            found = await uow.trips.get_active_by_id(
                owner_account_id=auth.account.id,
                trip_id=trip_id,
            )
            if found is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested trip was not found.",
                )
            trip, membership = found
            if (
                trip.deleted_at is not None
                or trip.owner_account_id != auth.account.id
                or membership.status != MembershipStatus.ACTIVE
            ):
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested trip was not found.",
                )
            routes = await uow.exploration.list_routes_for_trip(trip_id=trip.id)

        items = tuple(
            CandidateRouteSummaryItem(
                route=route,
                validation=route.validate(trip_currency=trip.base_currency),
                rollup=route.rollup_cost(trip_currency=trip.base_currency),
            )
            for route in routes
        )
        return CandidateRouteListResult(trip=trip, items=items)

    async def compare_candidate_routes(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
    ) -> CandidateRouteComparisonResult:
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="route.compare",
                    resource_type="trip",
                    resource_id=str(trip_id),
                    owner_account_id=str(auth.account.id),
                ),
            )
            found = await uow.trips.get_active_by_id(
                owner_account_id=auth.account.id,
                trip_id=trip_id,
            )
            if found is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested trip was not found.",
                )
            trip, membership = found
            if (
                trip.deleted_at is not None
                or trip.owner_account_id != auth.account.id
                or membership.status != MembershipStatus.ACTIVE
            ):
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested trip was not found.",
                )
            routes = await uow.exploration.list_routes_for_trip(trip_id=trip.id)

        if not routes:
            return CandidateRouteComparisonResult(trip=trip, anchor_route_id=None, entries=())

        anchor = next((r for r in routes if r.is_anchor), routes[0])
        others = [r for r in routes if r.id != anchor.id]
        route_by_id = {str(r.id): r for r in routes}

        compared = compare_candidate_routes(
            anchor.to_cost_input(trip_currency=trip.base_currency),
            [other.to_cost_input(trip_currency=trip.base_currency) for other in others],
        )

        rows: list[CandidateRouteComparisonRow] = []
        for entry in compared:
            route = route_by_id[entry.route_id]
            fx_dates = tuple(
                sorted(
                    {format_utc_iso(line.fx_snapshot.observed_at_utc) for line in route.cost_lines}
                )
            )
            rows.append(
                CandidateRouteComparisonRow(
                    route=route,
                    validation=route.validate(trip_currency=trip.base_currency),
                    comparison=entry,
                    fx_observed_dates_utc=fx_dates,
                )
            )
        return CandidateRouteComparisonResult(
            trip=trip,
            anchor_route_id=anchor.id,
            entries=tuple(rows),
        )

    async def preview_route_structure_change(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
        route_id: UUID,
        raw_command: Any,
    ) -> CandidateRouteStructurePreviewResult:
        """Pure, non-mutating Phase-1 impact preview for Exploring CandidateRoute edits."""
        _, domain_cmd, _ = parse_and_canonicalize_candidate_structure_command(
            raw_command, field="body.command"
        )
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="route.structure.preview",
                    resource_type="trip",
                    resource_id=str(trip_id),
                    owner_account_id=str(auth.account.id),
                ),
            )
            found = await uow.trips.get_active_by_id(
                owner_account_id=auth.account.id,
                trip_id=trip_id,
            )
            if found is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested trip was not found.",
                )
            trip, membership = found
            if (
                trip.deleted_at is not None
                or trip.owner_account_id != auth.account.id
                or membership.status != MembershipStatus.ACTIVE
            ):
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested trip was not found.",
                )
            if trip.status != TripStatus.EXPLORING:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    detail="Candidate route structure preview requires an EXPLORING trip.",
                    validation_issues=(
                        {
                            "field": "path.trip_id",
                            "code": "value_error",
                            "message": "Trip must be in EXPLORING state.",
                        },
                    ),
                    extensions={"blocking_reasons": ["TRIP_NOT_IN_EXPLORING_STATE"]},
                )
            route = await uow.exploration.get_route_by_id(route_id=route_id)
            if route is None or route.trip_id != trip.id or route.deleted_at is not None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="Candidate route was not found.",
                )

        now = self._clock.now()
        try:
            domain_route = route.to_domain(trip_currency=trip.base_currency)
            preview = preview_candidate_route_structure_change(
                domain_route,
                domain_cmd,
                now_utc=now,
                rule_set_version=self._route_rule_set_version,
                token_ttl_seconds=DEFAULT_PREVIEW_TTL_SECONDS,
            )
        except RouteInvariantError as exc:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail=exc.message,
                validation_issues=(
                    {
                        "field": "body.command",
                        "code": "value_error",
                        "message": exc.message,
                    },
                ),
                extensions={"blocking_reasons": [exc.code]},
            ) from exc

        signed_token = self._preview_signer.sign(
            PreviewTokenClaims(
                kind="candidate_route",
                account_id=str(auth.account.id),
                trip_id=str(trip.id),
                entity_id=str(route.id),
                base_revision=preview.base_route_revision,
                rule_set_version=preview.rule_set_version,
                preview_input_hash=preview.preview_input_hash,
                expires_at_utc=preview.expires_at_utc,
                domain_token=preview.preview_token,
            )
        )
        serialized = serialize_candidate_preview(preview, signed_preview_token=signed_token)
        return CandidateRouteStructurePreviewResult(
            preview=preview,
            signed_preview_token=signed_token,
            serialized=serialized,
        )
