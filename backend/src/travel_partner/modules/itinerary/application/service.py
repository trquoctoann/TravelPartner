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
from travel_partner.modules.itinerary.application.execution_adapter import (
    apply_day_trip_return_window_to_preview,
    build_authoritative_execution_context,
    find_day_trip_return_window_violations,
    map_execution_domain_error,
    parse_disruption_recovery_request,
    parse_manual_opening_overrides,
    parse_manual_place_availabilities,
    parse_manual_travel_estimates,
    parse_ripple_shift_request,
    parse_transport_switch_request,
    validate_day_trip_scope_for_plan,
)
from travel_partner.modules.itinerary.application.ports import (
    ItineraryReadUnitOfWork,
    ItineraryReadUnitOfWorkFactory,
)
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
from travel_partner.modules.itinerary.domain.execution_conflicts import (
    ScheduleConflictEvaluation,
    evaluate_schedule_conflicts,
)
from travel_partner.modules.itinerary.domain.execution_transforms import (
    DisruptionRecoveryPreview,
    RippleShiftPreview,
    TransportSwitchPreview,
    preview_disruption_recovery_with_context,
    preview_ripple_shift_with_context,
    preview_transport_switch_with_context,
)
from travel_partner.modules.itinerary.domain.execution_types import (
    EXECUTION_RULE_SET_VERSION,
    ExecutionDomainError,
    SourceRevisions,
)
from travel_partner.modules.itinerary.domain.records import (
    StoredBooking,
    StoredScheduleItem,
    StoredTripLodging,
    StoredTripPlan,
)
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
from travel_partner.modules.trips.domain.entities import (
    MembershipStatus,
    Trip,
    TripStatus,
    format_utc_iso,
)


@dataclass(frozen=True, slots=True)
class TripPlanReadResult:
    trip: Trip
    plan: StoredTripPlan


@dataclass(frozen=True, slots=True)
class TripScheduleReadResult:
    trip: Trip
    plan: StoredTripPlan
    items: tuple[StoredScheduleItem, ...]
    source_revisions: SourceRevisions


@dataclass(frozen=True, slots=True)
class TripBookingsReadResult:
    trip: Trip
    plan: StoredTripPlan
    bookings: tuple[StoredBooking, ...]


@dataclass(frozen=True, slots=True)
class TripLodgingsReadResult:
    trip: Trip
    plan: StoredTripPlan
    lodgings: tuple[StoredTripLodging, ...]


@dataclass(frozen=True, slots=True)
class TripConflictsReadResult:
    trip: Trip
    plan: StoredTripPlan
    source_revisions: SourceRevisions
    evaluation: ScheduleConflictEvaluation


@dataclass(frozen=True, slots=True)
class ExecutionPreviewResult:
    preview: RippleShiftPreview | DisruptionRecoveryPreview | TransportSwitchPreview
    signed_preview_token: str
    serialized: dict[str, Any]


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
    """Read-only application service for TripPlan, execution reads, and non-mutating previews."""

    def __init__(
        self,
        *,
        uow_factory: ItineraryReadUnitOfWorkFactory,
        authorizer: Authorizer,
        clock: Clock | None = None,
        preview_token_signer: PreviewTokenSigner | None = None,
        route_rule_set_version: str = ROUTE_RULE_SET_VERSION,
        time_rule_set_version: str = TIME_RULE_SET_VERSION,
        execution_rule_set_version: str = EXECUTION_RULE_SET_VERSION,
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
        self._execution_rule_set_version = execution_rule_set_version
        self._tz_provider = tz_provider

    async def _load_authorized_trip_and_plan(
        self,
        uow: ItineraryReadUnitOfWork,
        principal: Principal,
        *,
        trip_id: UUID,
        action: str,
        require_planning_or_active: bool = False,
        state_error_detail: str = "Operation requires a PLANNING or ACTIVE trip.",
    ) -> tuple[UUID, Trip, StoredTripPlan]:
        auth = await resolve_authenticated_account_session(uow, principal)
        await require_authorized(
            self._authorizer,
            AuthorizationRequest(
                principal=auth.principal,
                action=action,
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
        if require_planning_or_active and trip.status not in {
            TripStatus.PLANNING,
            TripStatus.ACTIVE,
        }:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail=state_error_detail,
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
        return auth.account.id, trip, plan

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

    async def get_trip_schedule(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
    ) -> TripScheduleReadResult:
        """Read normalized active schedule items and authoritative SourceRevisions."""
        async with self._uow_factory.open_for_principal(principal) as uow:
            _, trip, plan = await self._load_authorized_trip_and_plan(
                uow, principal, trip_id=trip_id, action="schedule.read"
            )
            items = await uow.itinerary.list_schedule_items_for_plan(plan_id=plan.id)
            bookings = await uow.itinerary.list_bookings_for_plan(plan_id=plan.id)
            places = await uow.places.list_visible_places()
            wishlist = await uow.places.list_wishlist_items_for_trip(trip_id=trip.id)

        ctx = build_authoritative_execution_context(
            trip=trip,
            plan=plan,
            bookings=bookings,
            schedule_items=items,
            places=places,
            wishlist_items=wishlist,
            tz_provider=self._tz_provider,
        )
        return TripScheduleReadResult(
            trip=trip,
            plan=plan,
            items=tuple(items),
            source_revisions=ctx.source_revisions,
        )

    async def get_trip_bookings(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
    ) -> TripBookingsReadResult:
        """Read normalized bookings (redacted confirmation refs only) and needs_review entries."""
        async with self._uow_factory.open_for_principal(principal) as uow:
            _, trip, plan = await self._load_authorized_trip_and_plan(
                uow, principal, trip_id=trip_id, action="bookings.read"
            )
            bookings = await uow.itinerary.list_bookings_for_plan(plan_id=plan.id)
        return TripBookingsReadResult(
            trip=trip,
            plan=plan,
            bookings=tuple(bookings),
        )

    async def get_trip_lodgings(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
    ) -> TripLodgingsReadResult:
        """Read normalized active trip lodgings."""
        async with self._uow_factory.open_for_principal(principal) as uow:
            _, trip, plan = await self._load_authorized_trip_and_plan(
                uow, principal, trip_id=trip_id, action="lodgings.read"
            )
            lodgings = await uow.itinerary.list_lodgings_for_plan(plan_id=plan.id)
        return TripLodgingsReadResult(
            trip=trip,
            plan=plan,
            lodgings=tuple(lodgings),
        )

    async def get_trip_conflicts(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
        device_timezone: str = "UTC",
    ) -> TripConflictsReadResult:
        """Evaluate live B1 schedule conflicts over current authoritative DB state."""
        async with self._uow_factory.open_for_principal(principal) as uow:
            _, trip, plan = await self._load_authorized_trip_and_plan(
                uow, principal, trip_id=trip_id, action="conflicts.read"
            )
            items = await uow.itinerary.list_schedule_items_for_plan(plan_id=plan.id)
            bookings = await uow.itinerary.list_bookings_for_plan(plan_id=plan.id)
            places = await uow.places.list_visible_places()
            wishlist = await uow.places.list_wishlist_items_for_trip(trip_id=trip.id)

        try:
            ctx = build_authoritative_execution_context(
                trip=trip,
                plan=plan,
                bookings=bookings,
                schedule_items=items,
                places=places,
                wishlist_items=wishlist,
                device_timezone=device_timezone,
                tz_provider=self._tz_provider,
            )
            evaluation = evaluate_schedule_conflicts(ctx, tz_provider=self._tz_provider)
        except ExecutionDomainError as exc:
            raise map_execution_domain_error(exc, field="query.device_timezone") from exc
        return TripConflictsReadResult(
            trip=trip,
            plan=plan,
            source_revisions=ctx.source_revisions,
            evaluation=evaluation,
        )

    async def preview_ripple_shift(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
        raw_request: Any,
        raw_manual_travel_estimates: Any = None,
        raw_manual_place_availabilities: Any = None,
        raw_manual_opening_overrides: Any = None,
        device_timezone: str = "UTC",
    ) -> ExecutionPreviewResult:
        """Pure, non-mutating Phase-1 preview for Ripple Shift."""
        _, domain_req = parse_ripple_shift_request(raw_request, field="body.request")
        _, manual_travel = parse_manual_travel_estimates(
            raw_manual_travel_estimates, field="body.manual_travel_estimates"
        )
        _, manual_avail = parse_manual_place_availabilities(
            raw_manual_place_availabilities, field="body.manual_place_availabilities"
        )
        _, manual_overrides = parse_manual_opening_overrides(
            raw_manual_opening_overrides, field="body.manual_opening_overrides"
        )
        async with self._uow_factory.open_for_principal(principal) as uow:
            account_id, trip, plan = await self._load_authorized_trip_and_plan(
                uow,
                principal,
                trip_id=trip_id,
                action="schedule.ripple_shift.preview",
                require_planning_or_active=True,
                state_error_detail="Ripple Shift preview requires a PLANNING or ACTIVE trip.",
            )
            items = await uow.itinerary.list_schedule_items_for_plan(plan_id=plan.id)
            bookings = await uow.itinerary.list_bookings_for_plan(plan_id=plan.id)
            places = await uow.places.list_visible_places()
            wishlist = await uow.places.list_wishlist_items_for_trip(trip_id=trip.id)

        if domain_req.scope_day_trip_id is not None:
            validate_day_trip_scope_for_plan(
                plan=plan,
                leg_key=domain_req.scope_leg_id,
                day_index=domain_req.scope_day_index,
                day_trip_key=domain_req.scope_day_trip_id,
                field_prefix="body.request",
                day_trip_field="scope_day_trip_id",
            )

        try:
            ctx = build_authoritative_execution_context(
                trip=trip,
                plan=plan,
                bookings=bookings,
                schedule_items=items,
                places=places,
                wishlist_items=wishlist,
                manual_travel_estimates=manual_travel,
                manual_place_availabilities=manual_avail,
                manual_opening_overrides=manual_overrides,
                device_timezone=device_timezone,
                tz_provider=self._tz_provider,
            )
            preview, proposed_ctx = preview_ripple_shift_with_context(
                ctx, domain_req, tz_provider=self._tz_provider
            )
            dt_violations, dt_unresolved = find_day_trip_return_window_violations(
                trip=trip,
                plan=plan,
                existing_items=items,
                before_context=ctx,
                proposed_context=proposed_ctx,
                tz_provider=self._tz_provider,
            )
            preview = apply_day_trip_return_window_to_preview(preview, dt_violations, dt_unresolved)
        except ExecutionDomainError as exc:
            raise map_execution_domain_error(exc, field="body.request") from exc

        now = self._clock.now()
        expires_at = now + timedelta(seconds=DEFAULT_PREVIEW_TTL_SECONDS)
        signed_token = self._preview_signer.sign(
            PreviewTokenClaims(
                kind="ripple_shift",
                account_id=str(account_id),
                trip_id=str(trip.id),
                entity_id=str(plan.id),
                base_revision=plan.plan_revision,
                rule_set_version=self._execution_rule_set_version,
                preview_input_hash=preview.preview_input_hash,
                expires_at_utc=expires_at,
            )
        )
        serialized = preview.to_canonical_dict()
        serialized["rule_set_version"] = self._execution_rule_set_version
        serialized["preview_token"] = signed_token
        serialized["expires_at_utc"] = format_utc_iso(expires_at)
        return ExecutionPreviewResult(
            preview=preview,
            signed_preview_token=signed_token,
            serialized=serialized,
        )

    async def preview_disruption_recovery(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
        raw_request: Any,
        raw_manual_travel_estimates: Any = None,
        raw_manual_place_availabilities: Any = None,
        raw_manual_opening_overrides: Any = None,
        device_timezone: str = "UTC",
    ) -> ExecutionPreviewResult:
        """Pure, non-mutating Phase-1 preview for Disruption Recovery."""
        _, domain_req = parse_disruption_recovery_request(raw_request, field="body.request")
        _, manual_travel = parse_manual_travel_estimates(
            raw_manual_travel_estimates, field="body.manual_travel_estimates"
        )
        _, manual_avail = parse_manual_place_availabilities(
            raw_manual_place_availabilities, field="body.manual_place_availabilities"
        )
        _, manual_overrides = parse_manual_opening_overrides(
            raw_manual_opening_overrides, field="body.manual_opening_overrides"
        )
        async with self._uow_factory.open_for_principal(principal) as uow:
            account_id, trip, plan = await self._load_authorized_trip_and_plan(
                uow,
                principal,
                trip_id=trip_id,
                action="schedule.disruption.preview",
                require_planning_or_active=True,
                state_error_detail="Disruption preview requires a PLANNING or ACTIVE trip.",
            )
            items = await uow.itinerary.list_schedule_items_for_plan(plan_id=plan.id)
            bookings = await uow.itinerary.list_bookings_for_plan(plan_id=plan.id)
            places = await uow.places.list_visible_places()
            wishlist = await uow.places.list_wishlist_items_for_trip(trip_id=trip.id)

        if domain_req.scope_day_trip_id is not None:
            validate_day_trip_scope_for_plan(
                plan=plan,
                leg_key=domain_req.scope_leg_id,
                day_index=domain_req.scope_day_index,
                day_trip_key=domain_req.scope_day_trip_id,
                field_prefix="body.request",
                day_trip_field="scope_day_trip_id",
            )

        try:
            ctx = build_authoritative_execution_context(
                trip=trip,
                plan=plan,
                bookings=bookings,
                schedule_items=items,
                places=places,
                wishlist_items=wishlist,
                manual_travel_estimates=manual_travel,
                manual_place_availabilities=manual_avail,
                manual_opening_overrides=manual_overrides,
                preferred_scope_leg_id=domain_req.scope_leg_id,
                device_timezone=device_timezone,
                tz_provider=self._tz_provider,
            )
            preview, proposed_ctx = preview_disruption_recovery_with_context(
                ctx, domain_req, tz_provider=self._tz_provider
            )
            dt_violations, dt_unresolved = find_day_trip_return_window_violations(
                trip=trip,
                plan=plan,
                existing_items=items,
                before_context=ctx,
                proposed_context=proposed_ctx,
                tz_provider=self._tz_provider,
            )
            preview = apply_day_trip_return_window_to_preview(preview, dt_violations, dt_unresolved)
        except ExecutionDomainError as exc:
            raise map_execution_domain_error(exc, field="body.request") from exc

        now = self._clock.now()
        expires_at = now + timedelta(seconds=DEFAULT_PREVIEW_TTL_SECONDS)
        signed_token = self._preview_signer.sign(
            PreviewTokenClaims(
                kind="disruption_recovery",
                account_id=str(account_id),
                trip_id=str(trip.id),
                entity_id=str(plan.id),
                base_revision=plan.plan_revision,
                rule_set_version=self._execution_rule_set_version,
                preview_input_hash=preview.preview_input_hash,
                expires_at_utc=expires_at,
            )
        )
        serialized = preview.to_canonical_dict()
        serialized["rule_set_version"] = self._execution_rule_set_version
        serialized["preview_token"] = signed_token
        serialized["expires_at_utc"] = format_utc_iso(expires_at)
        return ExecutionPreviewResult(
            preview=preview,
            signed_preview_token=signed_token,
            serialized=serialized,
        )

    async def preview_transport_switch(
        self,
        principal: Principal,
        *,
        trip_id: UUID,
        raw_request: Any,
        raw_manual_travel_estimates: Any = None,
        raw_manual_place_availabilities: Any = None,
        raw_manual_opening_overrides: Any = None,
        device_timezone: str = "UTC",
    ) -> ExecutionPreviewResult:
        """Pure, non-mutating Phase-1 preview for Live Transport Switch."""
        _, domain_req = parse_transport_switch_request(raw_request, field="body.request")
        _, manual_travel = parse_manual_travel_estimates(
            raw_manual_travel_estimates, field="body.manual_travel_estimates"
        )
        _, manual_avail = parse_manual_place_availabilities(
            raw_manual_place_availabilities, field="body.manual_place_availabilities"
        )
        _, manual_overrides = parse_manual_opening_overrides(
            raw_manual_opening_overrides, field="body.manual_opening_overrides"
        )
        async with self._uow_factory.open_for_principal(principal) as uow:
            account_id, trip, plan = await self._load_authorized_trip_and_plan(
                uow,
                principal,
                trip_id=trip_id,
                action="schedule.transport.switch.preview",
                require_planning_or_active=True,
                state_error_detail="Transport switch preview requires a PLANNING or ACTIVE trip.",
            )
            items = await uow.itinerary.list_schedule_items_for_plan(plan_id=plan.id)
            bookings = await uow.itinerary.list_bookings_for_plan(plan_id=plan.id)
            places = await uow.places.list_visible_places()
            wishlist = await uow.places.list_wishlist_items_for_trip(trip_id=trip.id)

        try:
            ctx = build_authoritative_execution_context(
                trip=trip,
                plan=plan,
                bookings=bookings,
                schedule_items=items,
                places=places,
                wishlist_items=wishlist,
                manual_travel_estimates=manual_travel,
                manual_place_availabilities=manual_avail,
                manual_opening_overrides=manual_overrides,
                device_timezone=device_timezone,
                tz_provider=self._tz_provider,
            )
            preview, proposed_ctx = preview_transport_switch_with_context(
                ctx, domain_req, tz_provider=self._tz_provider
            )
            dt_violations, dt_unresolved = find_day_trip_return_window_violations(
                trip=trip,
                plan=plan,
                existing_items=items,
                before_context=ctx,
                proposed_context=proposed_ctx,
                tz_provider=self._tz_provider,
            )
            preview = apply_day_trip_return_window_to_preview(preview, dt_violations, dt_unresolved)
        except ExecutionDomainError as exc:
            raise map_execution_domain_error(exc, field="body.request") from exc

        now = self._clock.now()
        expires_at = now + timedelta(seconds=DEFAULT_PREVIEW_TTL_SECONDS)
        signed_token = self._preview_signer.sign(
            PreviewTokenClaims(
                kind="transport_switch",
                account_id=str(account_id),
                trip_id=str(trip.id),
                entity_id=str(plan.id),
                base_revision=plan.plan_revision,
                rule_set_version=self._execution_rule_set_version,
                preview_input_hash=preview.preview_input_hash,
                expires_at_utc=expires_at,
            )
        )
        serialized = preview.to_canonical_dict()
        serialized["rule_set_version"] = self._execution_rule_set_version
        serialized["preview_token"] = signed_token
        serialized["expires_at_utc"] = format_utc_iso(expires_at)
        return ExecutionPreviewResult(
            preview=preview,
            signed_preview_token=signed_token,
            serialized=serialized,
        )
