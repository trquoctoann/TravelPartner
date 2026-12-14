from __future__ import annotations

from travel_partner.core.auth import (
    AuthorizationDecision,
    AuthorizationRequest,
    DenyByDefaultAuthorizer,
    Principal,
)

_AUTHENTICATED_USER_ROLE = "authenticated"

R1_DOMAIN_SCOPES: frozenset[str] = frozenset(
    {
        "account:read",
        "account:write",
        "trips:read",
        "trips:write",
        "places:read",
        "places:write",
    }
)

_OWNER_SCOPED_ACTION_REQUIREMENTS: dict[tuple[str, str], str] = {
    ("account.read", "account"): "account:read",
    ("account.update", "account"): "account:write",
    ("account.sessions.list", "account_session"): "account:read",
    ("account.sessions.revoke", "account_session"): "account:write",
    ("trip.list", "trip"): "trips:read",
    ("trip.read", "trip"): "trips:read",
    ("trip.cancel.preview", "trip"): "trips:read",
    ("trip.boundaries.preview", "trip"): "trips:read",
    ("route.list", "trip"): "trips:read",
    ("route.compare", "trip"): "trips:read",
    ("route.structure.preview", "trip"): "trips:read",
    ("plan.read", "trip"): "trips:read",
    ("plan.structure.preview", "trip"): "trips:read",
    ("plan.dates.materialize.preview", "trip"): "trips:read",
    ("schedule.read", "trip"): "trips:read",
    ("bookings.read", "trip"): "trips:read",
    ("lodgings.read", "trip"): "trips:read",
    ("checklist.read", "trip"): "trips:read",
    ("conflicts.read", "trip"): "trips:read",
    ("today.read", "trip"): "trips:read",
    ("schedule.ripple_shift.preview", "trip"): "trips:read",
    ("schedule.disruption.preview", "trip"): "trips:read",
    ("schedule.transport.switch.preview", "trip"): "trips:read",
    ("budget.read", "trip"): "trips:read",
    ("places.search", "place"): "places:read",
    ("places.reverse", "place"): "places:read",
    ("routing.estimate", "routing"): "places:read",
    ("wishlist.list", "trip"): "places:read",
    ("sync.command.trip.create", "trip"): "trips:write",
    ("sync.command.trip.update", "trip"): "trips:write",
    ("sync.command.trip.delete", "trip"): "trips:write",
    ("sync.command.route.create", "trip"): "trips:write",
    ("sync.command.route.update_meta", "trip"): "trips:write",
    ("sync.command.route.set_anchor", "trip"): "trips:write",
    ("sync.command.route.stop.update_details", "trip"): "trips:write",
    ("sync.command.route.transit.upsert", "trip"): "trips:write",
    ("sync.command.route.day_trip.upsert", "trip"): "trips:write",
    ("sync.command.route.cost_line.upsert", "trip"): "trips:write",
    ("sync.command.route.cost_line.remove", "trip"): "trips:write",
    ("sync.command.route.structure.apply", "trip"): "trips:write",
    ("sync.command.route.delete", "trip"): "trips:write",
    ("sync.command.trip.finalize_route", "trip"): "trips:write",
    ("sync.command.trip.start_known_route", "trip"): "trips:write",
    ("sync.command.trip.return_to_exploring", "trip"): "trips:write",
    ("sync.command.plan.structure.apply", "trip"): "trips:write",
    ("sync.command.plan.dates.materialize", "trip"): "trips:write",
    ("sync.command.plan.transit.select_option", "trip"): "trips:write",
    ("sync.command.plan.boundary_transit.set", "trip"): "trips:write",
    ("sync.command.budget.confirm_initial_baseline", "trip"): "trips:write",
    ("sync.command.budget.estimate.upsert", "trip"): "trips:write",
    ("sync.command.place.create_manual", "trip"): "places:write",
    ("sync.command.wishlist.upsert", "trip"): "places:write",
    ("sync.command.wishlist.remove", "trip"): "places:write",
    ("sync.command.wishlist.override_hours", "trip"): "places:write",
    ("sync.command.schedule.item.create", "trip"): "trips:write",
    ("sync.command.schedule.item.update", "trip"): "trips:write",
    ("sync.command.schedule.item.delete", "trip"): "trips:write",
    ("sync.command.schedule.item.set_status", "trip"): "trips:write",
    ("sync.command.schedule.item.pin_toggle", "trip"): "trips:write",
    ("sync.command.schedule.ripple_shift.apply", "trip"): "trips:write",
    ("sync.command.schedule.disruption.apply", "trip"): "trips:write",
    ("sync.command.schedule.transport.switch", "trip"): "trips:write",
    ("sync.command.booking.upsert", "trip"): "trips:write",
    ("sync.command.booking.cancel", "trip"): "trips:write",
    ("sync.command.needs_review.resolve", "trip"): "trips:write",
    ("sync.command.lodging.upsert", "trip"): "trips:write",
    ("sync.command.lodging.delete", "trip"): "trips:write",
    ("sync.command.checklist.item.create", "trip"): "trips:write",
    ("sync.command.checklist.item.update", "trip"): "trips:write",
    ("sync.command.checklist.item.set_status", "trip"): "trips:write",
    ("sync.command.checklist.item.delete", "trip"): "trips:write",
    ("sync.command.trip.activate", "trip"): "trips:write",
    ("sync.command.trip.complete", "trip"): "trips:write",
    ("sync.command.trip.cancel", "trip"): "trips:write",
    ("sync.command.trip.archive", "trip"): "trips:write",
    ("sync.command.trip.restore", "trip"): "trips:write",
    ("sync.command.trip.update_boundaries", "trip"): "trips:write",
    ("sync.command.trip.settings.update", "trip"): "trips:write",
    ("sync.changes.read", "sync_feed"): "trips:read",
    ("sync.snapshot.read", "sync_feed"): "trips:read",
}


def resolve_effective_scopes(principal: Principal) -> frozenset[str]:
    """Deterministically resolve R1 domain scopes from verified JWT claims (fail-closed).

    Rule 1: Explicit R1 domain scopes always win (so narrowed tokens such as `trips:read`
            cannot escalate to writes even if `openid` or `role="authenticated"` is present).
    Rule 2: Standard authenticated user tokens (`token_role == "authenticated"` from ordinary
            Supabase Auth or `"openid"` in `scopes`) receive the full `R1_DOMAIN_SCOPES` set.
    Rule 3: All other tokens (empty scopes, `anon`, unrecognized machine tokens) receive an
            empty scope set and fail closed with 403 FORBIDDEN.
    """
    explicit = principal.scopes & R1_DOMAIN_SCOPES
    if explicit:
        return frozenset(explicit)
    if principal.token_role == _AUTHENTICATED_USER_ROLE or "openid" in principal.scopes:
        return R1_DOMAIN_SCOPES
    return frozenset()


class R1PolicyAuthorizer(DenyByDefaultAuthorizer):
    """Fail-closed R1 authorization policy enforcing effective scopes and strict account ownership.

    Subclasses DenyByDefaultAuthorizer so any unregistered (action, resource_type) delegates
    directly to deny-by-default rejection.
    """

    async def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        effective_scopes = resolve_effective_scopes(request.principal)

        if (request.action, request.resource_type) == ("account.bootstrap", "account"):
            if "account:write" not in effective_scopes:
                return AuthorizationDecision(
                    allowed=False,
                    reason="Missing required account:write scope for account bootstrap.",
                )
            if (
                request.owner_account_id is not None
                and request.principal.internal_account_id != request.owner_account_id
            ):
                return AuthorizationDecision(
                    allowed=False,
                    reason="Account bootstrap target does not match caller account.",
                )
            return AuthorizationDecision(
                allowed=True,
                reason="Authenticated caller is permitted to bootstrap their own account.",
            )

        required_scope = _OWNER_SCOPED_ACTION_REQUIREMENTS.get(
            (request.action, request.resource_type)
        )
        if required_scope is None:
            return await super().authorize(request)

        if required_scope not in effective_scopes:
            return AuthorizationDecision(
                allowed=False,
                reason=f"Missing required scope {required_scope!r}.",
            )

        caller_account_id = request.principal.internal_account_id
        if not caller_account_id:
            return AuthorizationDecision(
                allowed=False,
                reason="Verified caller has no mapped internal account.",
            )

        if request.owner_account_id is None or request.owner_account_id != caller_account_id:
            return AuthorizationDecision(
                allowed=False,
                reason="Caller does not own the requested resource.",
            )

        return AuthorizationDecision(
            allowed=True,
            reason="Verified owner with required scope is authorized.",
        )
