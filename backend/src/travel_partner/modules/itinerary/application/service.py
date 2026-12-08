from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal, cast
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
from travel_partner.modules.exploration.domain.entities import (
    ROUTE_RULE_SET_VERSION,
    RouteInvariantError,
    TripState,
    UnsupportedCommandError,
)
from travel_partner.modules.itinerary.application.ports import ItineraryReadUnitOfWorkFactory
from travel_partner.modules.itinerary.application.structure_codec import (
    compute_plan_materialization_input_hash,
    evaluate_preserved_hard_booking_placements,
    merge_persisted_materialization_resolutions,
    parse_and_canonicalize_materialize_resolutions,
    parse_and_canonicalize_plan_structure_command,
    parse_iso_calendar_date,
    partition_plan_temporal_inputs,
    serialize_materialization_preview,
    serialize_plan_preview,
)
from travel_partner.modules.itinerary.domain.records import StoredTripPlan
from travel_partner.modules.itinerary.domain.structure import (
    StructureImpactPreview,
    preview_structure_change,
)
from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    TIME_RULE_SET_VERSION,
    MaterializationPreview,
    TimeDomainError,
    TzProvider,
    preview_materialize_trip_dates,
)
from travel_partner.modules.trips.domain.entities import MembershipStatus, Trip, TripStatus


@dataclass(frozen=True, slots=True)
class TripPlanReadResult:
    trip: Trip
    plan: StoredTripPlan


@dataclass(frozen=True, slots=True)
class PlanStructurePreviewResult:
    preview: StructureImpactPreview
    signed_preview_token: str
    serialized: dict[str, Any]


@dataclass(frozen=True, slots=True)
class PlanDateMaterializationPreviewResult:
    preview: MaterializationPreview
    preview_input_hash: str
    signed_preview_token: str
    serialized: dict[str, Any]


class ItineraryService:
    """Read-only application service for TripPlan reads, structural previews, and date previews."""

    def __init__(
        self,
        *,
        uow_factory: ItineraryReadUnitOfWorkFactory,
        authorizer: Authorizer,
        clock: Clock | None = None,
        preview_token_signer: PreviewTokenSigner | None = None,
        route_rule_set_version: str = ROUTE_RULE_SET_VERSION,
        time_rule_set_version: str = TIME_RULE_SET_VERSION,
        tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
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
        self._time_rule_set_version = time_rule_set_version
        self._tz_provider = tz_provider

    async def get_trip_plan(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
    ) -> TripPlanReadResult:
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="plan.read",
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
            plan = await uow.itinerary.get_plan_by_trip_id(trip_id=trip.id)
            if plan is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="No finalized plan exists for this trip yet.",
                )
        return TripPlanReadResult(trip=trip, plan=plan)

    async def preview_structure_change(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
        raw_command: Any,
    ) -> PlanStructurePreviewResult:
        """Pure, non-mutating Phase-1 impact preview for Planning/Active TripPlan edits."""
        _, domain_cmd = parse_and_canonicalize_plan_structure_command(
            raw_command, field="body.command"
        )
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="plan.structure.preview",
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
            if trip.status not in {TripStatus.PLANNING, TripStatus.ACTIVE}:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    detail="TripPlan structural preview requires a PLANNING or ACTIVE trip.",
                    validation_issues=(
                        {
                            "field": "path.trip_id",
                            "code": "value_error",
                            "message": "Trip must be in PLANNING or ACTIVE state.",
                        },
                    ),
                    extensions={"blocking_reasons": ["TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE"]},
                )
            plan = await uow.itinerary.get_plan_by_trip_id(trip_id=trip.id)
            if plan is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="No finalized plan exists for this trip yet.",
                )

        now = self._clock.now()
        trip_state = cast(
            TripState,
            cast(Literal["PLANNING", "ACTIVE"], trip.status.value),
        )
        try:
            domain_plan = plan.to_domain(trip_state=trip_state)
            preview = preview_structure_change(
                domain_plan,
                domain_cmd,
                now_utc=now,
                rule_set_version=self._route_rule_set_version,
                token_ttl_seconds=DEFAULT_PREVIEW_TTL_SECONDS,
            )
        except (UnsupportedCommandError, RouteInvariantError) as exc:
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
                kind="trip_plan",
                account_id=str(auth.account.id),
                trip_id=str(trip.id),
                entity_id=str(plan.id),
                base_revision=preview.base_plan_revision,
                rule_set_version=preview.rule_set_version,
                preview_input_hash=preview.preview_input_hash,
                expires_at_utc=preview.expires_at_utc,
                domain_token=preview.preview_token,
            )
        )
        serialized = serialize_plan_preview(
            preview,
            plan_id=plan.id,
            signed_preview_token=signed_token,
        )
        return PlanStructurePreviewResult(
            preview=preview,
            signed_preview_token=signed_token,
            serialized=serialized,
        )

    async def preview_materialize_trip_dates(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
        raw_trip_start_date: Any,
        raw_resolutions: Any = None,
    ) -> PlanDateMaterializationPreviewResult:
        """Pure Phase-1 preview of RELATIVE_DAY -> FIXED_LOCAL/FIXED_INSTANT materialization."""
        start_date = parse_iso_calendar_date(raw_trip_start_date, "body.trip_start_date")
        _, resolutions = parse_and_canonicalize_materialize_resolutions(
            raw_resolutions, field="body.resolutions"
        )
        async with self._uow_factory.open_for_principal(principal) as uow:
            auth = await resolve_authenticated_account_session(uow, principal)
            await require_authorized(
                self._authorizer,
                AuthorizationRequest(
                    principal=auth.principal,
                    action="plan.dates.materialize.preview",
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
            if trip.status not in {TripStatus.PLANNING, TripStatus.ACTIVE}:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    detail="Date materialization preview requires a PLANNING or ACTIVE trip.",
                    validation_issues=(
                        {
                            "field": "path.trip_id",
                            "code": "value_error",
                            "message": "Trip must be in PLANNING or ACTIVE state.",
                        },
                    ),
                    extensions={"blocking_reasons": ["TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE"]},
                )
            plan = await uow.itinerary.get_plan_by_trip_id(trip_id=trip.id)
            if plan is None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="No finalized plan exists for this trip yet.",
                )

        now = self._clock.now()
        expires_at = now + timedelta(seconds=DEFAULT_PREVIEW_TTL_SECONDS)
        temporal_inputs = partition_plan_temporal_inputs(
            plan,
            trip_start_date=start_date,
            explicit_resolutions=resolutions,
        )
        effective_resolutions = merge_persisted_materialization_resolutions(
            plan,
            trip_start_date=start_date,
            relative_items=temporal_inputs.relative_items,
            explicit_resolutions=resolutions,
            tz_provider=self._tz_provider,
        )
        try:
            mat_preview = preview_materialize_trip_dates(
                trip_start_date=start_date,
                total_days=plan.total_days,
                relative_items=temporal_inputs.relative_items,
                existing_hard_bookings=temporal_inputs.existing_hard_bookings,
                resolutions=effective_resolutions,
                tz_provider=self._tz_provider,
                rule_set_version=self._time_rule_set_version,
            )
        except TimeDomainError as exc:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail=exc.message,
                validation_issues=(
                    {
                        "field": "body.trip_start_date",
                        "code": "value_error",
                        "message": exc.message,
                    },
                ),
                extensions={"blocking_reasons": [exc.code]},
            ) from exc

        _, placement_conflicts = evaluate_preserved_hard_booking_placements(
            plan,
            preserved_events=temporal_inputs.preserved_hard_booking_events,
            trip_start_date=start_date,
        )
        preview_input_hash = compute_plan_materialization_input_hash(
            plan_id=plan.id,
            base_plan_revision=plan.plan_revision,
            preview=mat_preview,
            placement_conflict_ids=placement_conflicts,
        )
        signed_token = self._preview_signer.sign(
            PreviewTokenClaims(
                kind="materialize_dates",
                account_id=str(auth.account.id),
                trip_id=str(trip.id),
                entity_id=str(plan.id),
                base_revision=plan.plan_revision,
                rule_set_version=mat_preview.rule_set_version,
                preview_input_hash=preview_input_hash,
                expires_at_utc=expires_at,
                domain_token=mat_preview.preview_hash,
            )
        )
        serialized = serialize_materialization_preview(
            mat_preview,
            plan_id=plan.id,
            base_plan_revision=plan.plan_revision,
            preview_input_hash=preview_input_hash,
            signed_preview_token=signed_token,
            expires_at_utc=expires_at,
            placement_conflict_ids=placement_conflicts,
        )
        return PlanDateMaterializationPreviewResult(
            preview=mat_preview,
            preview_input_hash=preview_input_hash,
            signed_preview_token=signed_token,
            serialized=serialized,
        )
