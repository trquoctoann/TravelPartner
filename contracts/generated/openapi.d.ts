// GENERATED FILE — DO NOT EDIT MANUALLY.
// Source: contracts/openapi.json
// Regenerate via: pnpm --dir apps/mobile run generate:api
export type paths = {
    "/api/v1/account": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Return authenticated account profile
         * @description Returns the caller's canonical account profile, session_epoch, and current session UUID after verifying an ACTIVE account and ACTIVE signed session.
         */
        get: operations["getCurrentAccount"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        /**
         * Update authenticated account profile
         * @description Updates display_name, preferred_currency, home_timezone, and/or preferred_locale using required expected_version optimistic concurrency.
         */
        patch: operations["updateCurrentAccount"];
        trace?: never;
    };
    "/api/v1/account/bootstrap": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Resolve or provision internal account and trusted session
         * @description Idempotently resolves (issuer, subject) to an internal account and registers or refreshes the caller's trusted session bound strictly to the JWT's signed session_id/sid claim. Rejects revoked sessions with 401 SESSION_REVOKED.
         */
        post: operations["bootstrapAccount"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/account/session-status": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Check revocation status for an expired signed access token
         * @description Read-only, zero-PII endpoint verifying JWKS signature, issuer, audience, and signed session_id/iat (tolerating exp up to 180 days past expiry strictly on this route) to distinguish revoked sessions (401 SESSION_REVOKED) from natural expiry.
         */
        post: operations["checkAccountSessionStatus"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/account/sessions": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List caller's trusted account sessions
         * @description Returns registered sessions for the caller's account without exposing internal external_session_id_hash values.
         */
        get: operations["listAccountSessions"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/account/sessions/{session_id}/revoke": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Revoke one owned account session by UUID
         * @description Marks the targeted owned session REVOKED and emits an audit event. Non-owned or missing session UUIDs return 404 NOT_FOUND for RLS concealment.
         */
        post: operations["revokeAccountSession"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/account/sessions/current/revoke": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Revoke the caller's current signed session (logout)
         * @description Marks the caller's currently authenticated signed session REVOKED and emits a transactional LOGOUT audit event.
         */
        post: operations["revokeCurrentAccountSession"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/account/sessions/revoke-all": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Revoke all sessions for the authenticated account
         * @description Increments session_epoch, sets session_revoked_before_utc to the current server timestamp, marks all ACTIVE sessions REVOKED, and emits an audit event.
         */
        post: operations["revokeAllAccountSessions"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/me": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Return verified caller identity claims
         * @description Verifies the caller Bearer JWT against the trusted JWKS configuration and returns minimal identity claims without exposing account lifecycle or membership policies.
         */
        get: operations["getCurrentPrincipal"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/places/reverse": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Reverse-geocode WGS-84 pin coordinates with 100m owner-scoped duplicate hints
         * @description Proxies reverse geocoding through the configured PlaceSearchProvider with non-PII 24h caching, circuit breaking, and owner-scoped 100m duplicate hints.
         */
        post: operations["reverseGeocodePlace"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/places/search": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Search places via ADR-008 provider with 100m owner-scoped duplicate hints
         * @description Proxies place search through the configured PlaceSearchProvider with non-PII 24h caching, per-account rate limiting, circuit breaking, and owner-scoped 100m Vietnamese diacritic-insensitive duplicate hints. Never exposes vendor API keys.
         */
        get: operations["searchPlaces"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/routing/estimate": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Estimate transit distance and duration via ADR-008 provider or Haversine fallback
         * @description Computes numeric travel distance (km) and duration (minutes) using the configured RoutingEstimatorProvider for road/walk modes with automatic deterministic HAVERSINE_OFFLINE fallback on outage, disabled provider, or non-road modes.
         */
        post: operations["estimateTransitDuration"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sync/changes": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Pull commit-safe incremental sync changes and entitlement events (v1, v2, and v3)
         * @description Executes inside REPEATABLE READ READ ONLY using pg_snapshot_xmin so reversed concurrent commits are never skipped. Returns 410 SYNC_CURSOR_EXPIRED with attached entitlement_events when cursor falls behind retention or when a non-zero lower-version cursor (bare v1 on v2/v3 or v2: on v3) is passed.
         */
        get: operations["pullSyncChanges"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sync/commands": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Execute or replay an idempotent sync command (v1, v2, and v3)
         * @description Single authoritative write path for Solo Trip (v1), CandidateRoute/Plan/Budget/Places (v2), and Execution Schedule/Booking/Lodging/Checklist (v3) commands. Enforces signed session checks, active ownership, 180-day UNIQUE(actor_id, operation_id) idempotency, 120-day offline age cutoff, optimistic base_version concurrency, and atomic multi-entity commits.
         */
        post: operations["executeSyncCommand"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sync/snapshot": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Fetch consistent full resync snapshot with JCS SHA-256 checksum (v1, v2, and v3)
         * @description Executes inside REPEATABLE READ READ ONLY anchored strictly below pg_snapshot_xmin, returning authorized scopes, active Trips (plus R1.1 collections when protocol_version>=2 and R1.2-B2 bookings, schedule_items, trip_lodgings, and checklist_items when protocol_version=3), minimal tombstones, and a canonical RFC 8785 JCS SHA-256 checksum.
         */
        get: operations["getSyncSnapshot"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List caller-owned active Solo Trips
         * @description Returns a cursor-paginated list of the caller's non-deleted Solo Trips with active ownership membership, ordered by updated_at DESC, id ASC.
         */
        get: operations["listTrips"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Read one owned active Solo Trip
         * @description Returns a single caller-owned non-deleted Solo Trip. Missing, soft-deleted, revoked, or cross-account trip UUIDs return 404 NOT_FOUND for RLS concealment.
         */
        get: operations["getTrip"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/bookings": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Read normalized bookings and needs-review entries for an owned Trip
         * @description Returns active/needs-review/cancelled normalized bookings (redacted confirmation references only, never raw PNR) and TripPlan needs_review entries.
         */
        get: operations["getTripBookings"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/boundaries/preview": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Preview non-mutating boundary update impact for a Solo Trip (R1.2-B3)
         * @description Executes in a REPEATABLE READ READ ONLY transaction, evaluating ACTIVE start immutability, exact UTC HardBooking shortening protections (including parked Needs Review bookings and settled early-arrival/final-lodging windows), and signed preview credentials without mutating trip state.
         */
        post: operations["previewTripBoundaries"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/budget": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Read Three-View Trip Budget report for an owned Trip
         * @description Returns InitialTargetBaseline (UNSET|SET), CurrentForecast (forecast_revision + BudgetEstimateItems + revision history), and ActualSpending (strictly 0 in R1.1).
         */
        get: operations["getTripBudget"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/cancel/preview": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Preview non-mutating cancellation impact for a Solo Trip (R1.2-B3)
         * @description Executes in a REPEATABLE READ READ ONLY transaction, summarizing active bookings, redacted HardBookings, free-cancellation deadlines, confirmed commitments, and signed preview credentials without mutating trip state.
         */
        post: operations["previewTripCancel"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/checklist": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List active manual checklist items for an owned Trip
         * @description Returns active trip-scoped manual checklist items decoupled from TripPlan structural revision locking.
         */
        get: operations["listTripChecklist"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/conflicts": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Evaluate live B1 schedule conflicts for an owned Trip
         * @description Evaluates deterministic Red errors, Yellow warnings, dismissed warnings, and explicit unknown-data diagnostics over current authoritative DB state.
         */
        get: operations["getTripConflicts"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/dates/materialize/preview": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Preview RELATIVE_DAY -> FIXED_LOCAL/FIXED_INSTANT date materialization
         * @description Pure Phase-1 TIME-01 preview mapping TripPlan relative days onto real IANA calendar dates with DST gap/fold diagnostics, out-of-range checks, tzdb_version, JCS preview_hash, and a server-signed preview_token.
         */
        post: operations["previewMaterializeTripDates"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/lodgings": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Read normalized active trip lodgings for an owned Trip
         * @description Returns active normalized trip_lodgings anchored to TripLegs.
         */
        get: operations["getTripLodgings"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/plan": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Read active finalized TripPlan for an owned Trip
         * @description Returns the active structured TripPlan including ordered TripLegs, N-1 InterLegTransits, TripBoundaryTransits, DayTripDestinations, and NeedsReviewEntries.
         */
        get: operations["getTripPlan"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/routes": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List caller-owned CandidateRoutes for a Trip
         * @description Returns active CandidateRoutes for an owned Trip with structural/completeness validation and 4-level cost rollups in the Trip's base_currency.
         */
        get: operations["listCandidateRoutes"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/routes/{route_id}/structure/preview": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Preview a structural edit on an Exploring CandidateRoute
         * @description Pure, non-mutating Phase-1 impact preview for CandidateRoute structural edits (INSERT_STOP, REMOVE_STOP, REORDER_STOPS, REMOVE_DAY_TRIP, MERGE_ADJACENT_STOPS) returning broken transits with user data, reuse slots, orphaned Day-Trips, adjacent merge pairs, re-entry warnings, and a server-signed preview_token.
         */
        post: operations["previewCandidateRouteStructureChange"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/routes/comparison": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Compare active CandidateRoutes against the Trip Anchor route
         * @description Computes the side-by-side Comparison Matrix vs Anchor across Group, Per-Person, and Per-Person/Day totals with signed deltas, FX dates, re-entry warnings, and completeness status.
         */
        get: operations["compareCandidateRoutes"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/schedule": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Read normalized active schedule items for an owned Trip
         * @description Returns active normalized schedule_items alongside authoritative plan_revision and SourceRevisions without activating or mutating the trip.
         */
        get: operations["getTripSchedule"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/schedule/disruption/preview": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Preview a manual Disruption Recovery over scoped flexible items
         * @description Pure, non-mutating Phase-1 Disruption Recovery preview returning ranked Backup candidates, suggestions, conflicts, preview_input_hash, and signed preview_token.
         */
        post: operations["previewDisruptionRecovery"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/schedule/ripple-shift/preview": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Preview a Ripple Shift over scoped flexible schedule items
         * @description Pure, non-mutating Phase-1 Ripple Shift preview returning shifted item deltas, protected items, resulting conflicts, preview_input_hash, and signed preview_token.
         */
        post: operations["previewRippleShift"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/schedule/transport-switch/preview": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Preview a Live Transport Switch with duration/cost deltas and conflicts
         * @description Pure, non-mutating Phase-1 Live Transport Switch preview returning exact minor-unit cost deltas, HardBooking detach guard, conflicts, preview_input_hash, and token.
         */
        post: operations["previewTransportSwitch"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/structure/preview": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Preview a structural edit on a Planning/Active TripPlan
         * @description Pure, non-mutating Phase-1 impact preview for any TripPlan structural command (InsertTripLeg, RemoveTripLeg, MoveTripLeg, AddDayTrip, ScheduleDayTrip, RemoveDayTrip, PromoteDayTripToTripLeg, ApplyScheduleProposal, FullDaySwap) returning HardBooking/transit/Day-Trip impacts, blocking reasons, and a server-signed preview_token.
         */
        post: operations["previewStructureChange"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/today": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Read non-mutating Today projection for an owned Trip
         * @description Returns UTC-ordered schedule items, active leg context, timezone dividers, and effective trip state evaluated strictly by UTC boundary instants without mutating or activating the trip.
         */
        get: operations["getTripToday"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/trips/{trip_id}/wishlist": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Trip Wishlist items with city, leg, Day-Trip expansion, and priority filters
         * @description Returns active Trip Wishlist items enriched with owned Place metadata, provenance, shared repeated-city TripLeg matches, and effective opening hours.
         */
        get: operations["listTripWishlist"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/health/live": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Check API process liveness
         * @description Reports whether the API process is alive without checking external services.
         */
        get: operations["getLiveness"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/health/ready": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Check API dependency readiness
         * @description Reports whether database connectivity and build-manifest schema revision checks pass within the bounded timeout. Returns HTTP 503 with READINESS_UNWIRED when database checks are disabled.
         */
        get: operations["getReadiness"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
};
export type webhooks = Record<string, never>;
export type components = {
    schemas: {
        /**
         * AccountProfileResponse
         * @description Canonical profile representation for the authenticated account.
         */
        AccountProfileResponse: {
            /**
             * Account Id
             * Format: uuid
             * @description Immutable server-generated canonical account UUID.
             */
            account_id: string;
            /**
             * Created At
             * Format: date-time
             * @description UTC timestamp when the account was created.
             */
            created_at: string;
            /**
             * Current Session Id
             * Format: uuid
             * @description Server UUID of the caller's active session.
             */
            current_session_id: string;
            /**
             * Display Name
             * @description Trimmed Unicode account display name.
             */
            display_name: string;
            /**
             * Home Timezone
             * @description Canonical IANA home timezone identifier.
             */
            home_timezone: string;
            /**
             * Preferred Currency
             * @description Preferred ISO-4217 base currency code.
             */
            preferred_currency: string;
            /**
             * Preferred Locale
             * @description Preferred UI locale.
             */
            preferred_locale: string;
            /**
             * Session Epoch
             * @description Monotonic global revocation epoch.
             */
            session_epoch: number;
            /**
             * Status
             * @description Current account lifecycle status.
             * @enum {string}
             */
            status: "ACTIVE" | "DELETION_PENDING" | "DELETED";
            /**
             * Updated At
             * Format: date-time
             * @description UTC timestamp of the latest account update.
             */
            updated_at: string;
            /**
             * Version
             * @description Optimistic concurrency version for profile updates.
             */
            version: number;
        };
        /**
         * AccountSessionListResponse
         * @description List of trusted sessions registered to the authenticated account.
         */
        AccountSessionListResponse: {
            /**
             * Sessions
             * @description Registered sessions ordered deterministically newest first.
             */
            sessions: components["schemas"]["AccountSessionResponse"][];
        };
        /**
         * AccountSessionResponse
         * @description Public view of one registered trusted account session (never exposes session hash).
         */
        AccountSessionResponse: {
            /**
             * Created At
             * Format: date-time
             * @description UTC timestamp when this session was created.
             */
            created_at: string;
            /**
             * Device Id
             * @description Non-security client device installation identifier.
             */
            device_id: string;
            /**
             * Device Label
             * @description Non-security Unicode device display label.
             */
            device_label: string;
            /**
             * Id
             * Format: uuid
             * @description Server UUID identifying this session.
             */
            id: string;
            /**
             * Is Current
             * @description True if this row corresponds to the caller's JWT.
             */
            is_current: boolean;
            /**
             * Last Seen At
             * Format: date-time
             * @description UTC timestamp when this session was last seen.
             */
            last_seen_at: string;
            /**
             * Revoked At
             * @description UTC timestamp when this session was revoked, if applicable.
             */
            revoked_at?: string | null;
            /**
             * Status
             * @description Current session status.
             * @enum {string}
             */
            status: "ACTIVE" | "REVOKED";
        };
        /** ActualSpendingResponse */
        ActualSpendingResponse: {
            /** Active Expense Count */
            active_expense_count: number;
            /** Gross Expense Minor */
            gross_expense_minor: string;
            /** Total Amount */
            total_amount: string;
            /** Total Minor */
            total_minor: string;
            /** Total Refund Minor */
            total_refund_minor: string;
            /** Variance Vs Baseline Bps */
            variance_vs_baseline_bps?: number | null;
            /** Variance Vs Baseline Minor */
            variance_vs_baseline_minor?: string | null;
        };
        /**
         * AffectedEntityAckResponse
         * @description Per-entity committed version and snapshot in multi-entity SyncCommandResponse.
         */
        AffectedEntityAckResponse: {
            /**
             * Change Seq
             * @description Committed sync_changes identity sequence number.
             */
            change_seq: number;
            /**
             * Committed Version
             * @description Exact committed version for dependent-op rebasing (preserved on replay).
             */
            committed_version: number;
            /**
             * Deleted At
             * @description Tombstone timestamp if soft-deleted; null otherwise.
             */
            deleted_at?: string | null;
            /**
             * Entity Id
             * Format: uuid
             * @description Mutated domain entity UUID.
             */
            entity_id: string;
            /**
             * Entity Type
             * @description Mutated domain entity type.
             * @enum {string}
             */
            entity_type: "trip" | "candidate_route" | "trip_plan" | "trip_budget" | "place" | "wishlist_item" | "booking" | "schedule_item" | "trip_lodging" | "checklist_item";
            /**
             * Scope Id
             * @description Canonical scope identifier ('trip:<uuid>').
             */
            scope_id: string;
            /**
             * Snapshot
             * @description Canonical authoritative entity or tombstone snapshot.
             */
            snapshot: {
                [key: string]: unknown;
            };
        };
        /**
         * AuthorizedScopeResponse
         * @description Active scope entitlement descriptor included in consistent full snapshots.
         */
        AuthorizedScopeResponse: {
            /**
             * Key Epoch
             * @description Current local encryption key epoch.
             */
            key_epoch: number;
            /**
             * Scope Id
             * @description Active trip scope identifier.
             */
            scope_id: string;
            /**
             * Scope Version
             * @description Current entitlement scope version.
             */
            scope_version: number;
        };
        /**
         * BootstrapAccountRequest
         * @description Strict payload for idempotent sign-in account bootstrap and trusted session registration.
         */
        BootstrapAccountRequest: {
            /**
             * Device Id
             * @description Optional non-security client device installation identifier.
             */
            device_id?: string | null;
            /**
             * Device Label
             * @description Optional non-security Unicode device display label.
             */
            device_label?: string | null;
            /**
             * Display Name
             * @description Optional initial Unicode display name used only on first account creation.
             */
            display_name?: string | null;
            /**
             * Home Timezone
             * @description Optional initial canonical IANA timezone identifier.
             */
            home_timezone?: string | null;
            /**
             * Preferred Currency
             * @description Optional initial ISO-4217 currency code from iso4217-subset/v1.
             */
            preferred_currency?: string | null;
            /**
             * Preferred Locale
             * @description Optional initial UI locale ('en' in R1).
             */
            preferred_locale?: string | null;
        };
        /**
         * BootstrapAccountResponse
         * @description Account profile plus creation indicator returned by POST /api/v1/account/bootstrap.
         */
        BootstrapAccountResponse: {
            /**
             * Account Id
             * Format: uuid
             * @description Immutable server-generated canonical account UUID.
             */
            account_id: string;
            /**
             * Created
             * @description True when a new internal account row was provisioned.
             */
            created: boolean;
            /**
             * Created At
             * Format: date-time
             * @description UTC timestamp when the account was created.
             */
            created_at: string;
            /**
             * Current Session Id
             * Format: uuid
             * @description Server UUID of the caller's active session.
             */
            current_session_id: string;
            /**
             * Display Name
             * @description Trimmed Unicode account display name.
             */
            display_name: string;
            /**
             * Home Timezone
             * @description Canonical IANA home timezone identifier.
             */
            home_timezone: string;
            /**
             * Preferred Currency
             * @description Preferred ISO-4217 base currency code.
             */
            preferred_currency: string;
            /**
             * Preferred Locale
             * @description Preferred UI locale.
             */
            preferred_locale: string;
            /**
             * Session Epoch
             * @description Monotonic global revocation epoch.
             */
            session_epoch: number;
            /**
             * Status
             * @description Current account lifecycle status.
             * @enum {string}
             */
            status: "ACTIVE" | "DELETION_PENDING" | "DELETED";
            /**
             * Updated At
             * Format: date-time
             * @description UTC timestamp of the latest account update.
             */
            updated_at: string;
            /**
             * Version
             * @description Optimistic concurrency version for profile updates.
             */
            version: number;
        };
        /**
         * CancelHardBookingSummaryResponse
         * @description Redacted non-PII HardBooking summary included in trip cancellation preview.
         */
        CancelHardBookingSummaryResponse: {
            /** Booking Id */
            booking_id: string;
            /** Booking Key */
            booking_key: string;
            /** Converted Trip Minor */
            converted_trip_minor?: string | null;
            /** End Utc */
            end_utc?: string | null;
            /** Free Cancellation Deadline Utc */
            free_cancellation_deadline_utc?: string | null;
            /** Free Cancellation Expired */
            free_cancellation_expired: boolean;
            /** Start Utc */
            start_utc?: string | null;
            /** Status */
            status: string;
            /** Target Kind */
            target_kind: string;
            /** Title */
            title: string;
            /** Trip Currency */
            trip_currency?: string | null;
        };
        /** CandidateRouteComparisonEntryResponse */
        CandidateRouteComparisonEntryResponse: {
            breakdown: components["schemas"]["RouteCostBreakdownResponse"];
            /** Completeness Issues */
            completeness_issues: string[];
            /** Country Reentry Warnings */
            country_reentry_warnings: string[];
            /** Delta Vs Anchor Group Amount */
            delta_vs_anchor_group_amount: string;
            /** Delta Vs Anchor Group Minor */
            delta_vs_anchor_group_minor: string;
            /** Delta Vs Anchor Per Person Amount */
            delta_vs_anchor_per_person_amount: string;
            /** Delta Vs Anchor Per Person Minor */
            delta_vs_anchor_per_person_minor: string;
            /** Delta Vs Anchor Per Person Per Day Amount */
            delta_vs_anchor_per_person_per_day_amount: string;
            /** Delta Vs Anchor Per Person Per Day Minor */
            delta_vs_anchor_per_person_per_day_minor: string;
            /** Distinct Countries */
            distinct_countries: string[];
            /**
             * Estimate Status
             * @enum {string}
             */
            estimate_status: "COMPLETE" | "INCOMPLETE_ESTIMATE";
            /** Expected Travelers */
            expected_travelers: number;
            /** Fx Observed Dates Utc */
            fx_observed_dates_utc: string[];
            /** Group Total Amount */
            group_total_amount: string;
            /** Group Total Minor */
            group_total_minor: string;
            /** Is Anchor */
            is_anchor: boolean;
            /** Is Complete For Standard Finalize */
            is_complete_for_standard_finalize: boolean;
            /** Per Person Amount */
            per_person_amount: string;
            /** Per Person Minor */
            per_person_minor: string;
            /** Per Person Per Day Amount */
            per_person_per_day_amount: string;
            /** Per Person Per Day Minor */
            per_person_per_day_minor: string;
            /**
             * Route Id
             * Format: uuid
             */
            route_id: string;
            /** Title */
            title: string;
            /** Total Days */
            total_days: number;
        };
        /**
         * CandidateRouteComparisonResponse
         * @description Side-by-side CandidateRoute Comparison Matrix vs Anchor.
         */
        CandidateRouteComparisonResponse: {
            /**
             * Anchor Route Id
             * @description Anchor CandidateRoute UUID used as the comparison baseline.
             */
            anchor_route_id?: string | null;
            /** Currency Registry Version */
            currency_registry_version: string;
            /** Entries */
            entries: components["schemas"]["CandidateRouteComparisonEntryResponse"][];
            /** Trip Currency */
            trip_currency: string;
            /**
             * Trip Id
             * Format: uuid
             */
            trip_id: string;
        };
        /**
         * CandidateRouteImpactPreviewResponse
         * @description Non-mutating Phase-1 impact preview for an Exploring CandidateRoute structural edit.
         */
        CandidateRouteImpactPreviewResponse: {
            /** Adjacent Merge Pairs */
            adjacent_merge_pairs: string[][];
            /** Base Route Revision */
            base_route_revision: number;
            /** Blocking Reasons */
            blocking_reasons: string[];
            /** Broken Transits With Data Ids */
            broken_transits_with_data_ids: string[];
            /** Can Proceed With Decisions */
            can_proceed_with_decisions: boolean;
            /** Command Type */
            command_type: string;
            /** Country Reentry Warnings */
            country_reentry_warnings: string[];
            /**
             * Expires At Utc
             * Format: date-time
             */
            expires_at_utc: string;
            /** Orphaned Day Trip Ids */
            orphaned_day_trip_ids: string[];
            /** Preview Input Hash */
            preview_input_hash: string;
            /** Preview Token */
            preview_token: string;
            /**
             * Resulting Estimate Status
             * @enum {string}
             */
            resulting_estimate_status: "COMPLETE" | "INCOMPLETE_ESTIMATE";
            /** Resulting Stop Count */
            resulting_stop_count: number;
            /** Resulting Total Days */
            resulting_total_days: number;
            /** Reusable Broken Transit Ids */
            reusable_broken_transit_ids: string[];
            /**
             * Route Id
             * Format: uuid
             */
            route_id: string;
            /** Rule Set Version */
            rule_set_version: string;
        };
        /** CandidateRouteListResponse */
        CandidateRouteListResponse: {
            /** Currency Registry Version */
            currency_registry_version: string;
            /** Items */
            items: components["schemas"]["CandidateRouteResponse"][];
            /** Trip Currency */
            trip_currency: string;
            /**
             * Trip Id
             * Format: uuid
             */
            trip_id: string;
        };
        /**
         * CandidateRouteResponse
         * @description Full Exploring CandidateRoute with validation status and 4-level cost rollup.
         */
        CandidateRouteResponse: {
            /** Cost Lines */
            cost_lines: {
                [key: string]: unknown;
            }[];
            cost_rollup: components["schemas"]["RouteCostBreakdownResponse"];
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Day Budget Contexts */
            day_budget_contexts: unknown[][];
            /** Day Trips */
            day_trips: {
                [key: string]: unknown;
            }[];
            /** Displaced Transits Needs Review */
            displaced_transits_needs_review: {
                [key: string]: unknown;
            }[];
            /** End Boundary */
            end_boundary?: {
                [key: string]: unknown;
            } | null;
            /** Expected Travelers */
            expected_travelers: number;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Is Anchor */
            is_anchor: boolean;
            /** Main Stops */
            main_stops: {
                [key: string]: unknown;
            }[];
            /** Notes */
            notes: string;
            /** Scope Id */
            scope_id: string;
            /** Source Plan Revision Id */
            source_plan_revision_id?: string | null;
            /** Start Boundary */
            start_boundary?: {
                [key: string]: unknown;
            } | null;
            /** Title */
            title: string;
            /** Total Days */
            total_days: number;
            /** Transits */
            transits: {
                [key: string]: unknown;
            }[];
            /**
             * Trip Id
             * Format: uuid
             */
            trip_id: string;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            validation: components["schemas"]["RouteValidationSummaryResponse"];
            /** Version */
            version: number;
        };
        /** CurrentForecastResponse */
        CurrentForecastResponse: {
            /**
             * Alert Status
             * @enum {string}
             */
            alert_status: "UNAVAILABLE" | "OK" | "WARNING_80" | "EXCEEDED_100";
            /** Confirmed Bookings Minor */
            confirmed_bookings_minor: string;
            /** Estimates */
            estimates: {
                [key: string]: unknown;
            }[];
            /** Forecast Revision */
            forecast_revision: number;
            /** Included In Main Ticket Estimate Ids */
            included_in_main_ticket_estimate_ids: string[];
            /** Progress Vs Forecast Bps */
            progress_vs_forecast_bps?: number | null;
            /** Revision History */
            revision_history: {
                [key: string]: unknown;
            }[];
            /** Total Amount */
            total_amount: string;
            /** Total Minor */
            total_minor: string;
            /** Unbooked Estimates Minor */
            unbooked_estimates_minor: string;
            /** Variance Vs Baseline Minor */
            variance_vs_baseline_minor?: string | null;
        };
        /**
         * CurrentPrincipalResponse
         * @description Minimal verified identity claims exposed by the foundation auth boundary.
         */
        CurrentPrincipalResponse: {
            /**
             * Issuer
             * @description Trusted token issuer.
             */
            issuer: string;
            /**
             * Scopes
             * @description Sorted list of verified token scopes.
             */
            scopes: string[];
            /**
             * Subject
             * @description Verified external subject identifier.
             */
            subject: string;
        };
        /**
         * DisruptionRecoveryPreviewResponse
         * @description Non-mutating Phase-1 Disruption Recovery preview response.
         */
        DisruptionRecoveryPreviewResponse: {
            /** Backup Anchor Item Id */
            backup_anchor_item_id?: string | null;
            /** Backup Anchor Source */
            backup_anchor_source: string;
            /** Backup Rankings */
            backup_rankings: {
                [key: string]: unknown;
            }[];
            /** Blocking Reason Codes */
            blocking_reason_codes: string[];
            /** Can Apply */
            can_apply: boolean;
            /** Diagnostics */
            diagnostics: {
                [key: string]: unknown;
            }[];
            /**
             * Expires At Utc
             * Format: date-time
             */
            expires_at_utc: string;
            /** Impacted Item Ids */
            impacted_item_ids: string[];
            /** Operation */
            operation: string;
            /** Plan Id */
            plan_id: string;
            /** Preview Input Hash */
            preview_input_hash: string;
            /** Preview Token */
            preview_token: string;
            /** Prioritized Must Go Item Ids */
            prioritized_must_go_item_ids: string[];
            /** Proposed Effects */
            proposed_effects: {
                [key: string]: unknown;
            }[];
            /** Protected Item Ids */
            protected_item_ids: string[];
            /** Resulting Conflicts */
            resulting_conflicts: {
                [key: string]: unknown;
            };
            /** Rule Set Version */
            rule_set_version: string;
            /** Source Revisions */
            source_revisions: {
                [key: string]: unknown;
            };
            /** Suggestions */
            suggestions: {
                [key: string]: unknown;
            }[];
            /** Trigger */
            trigger: string;
            /** Trip Id */
            trip_id: string;
            /** Tzdb Version */
            tzdb_version: string;
            /** Unresolved Dst Item Ids */
            unresolved_dst_item_ids: string[];
        };
        /**
         * DuplicateCandidateResponse
         * @description Potential nearby/matching saved place from caller-scoped 3-step 100m deduplication.
         */
        DuplicateCandidateResponse: {
            /**
             * City
             * @description Saved place city name.
             */
            city: string;
            /**
             * Country Code
             * @description ISO-2 uppercase country code.
             */
            country_code: string;
            /**
             * Display Name
             * @description Saved place display name.
             */
            display_name: string;
            /**
             * Distance Meters
             * @description Geodesic distance in meters (null for coordinate-free matches).
             */
            distance_meters?: number | null;
            /**
             * Is Verified
             * @description False for private Unverified manual places.
             */
            is_verified: boolean;
            /**
             * Latitude
             * @description Saved WGS-84 latitude if present.
             */
            latitude?: number | null;
            /**
             * Longitude
             * @description Saved WGS-84 longitude if present.
             */
            longitude?: number | null;
            /**
             * Match Reason
             * @description EXACT_PROVIDER_ID, PROXIMITY_AND_NAME, or SAME_CITY_AND_NAME.
             * @enum {string}
             */
            match_reason: "EXACT_PROVIDER_ID" | "PROXIMITY_AND_NAME" | "SAME_CITY_AND_NAME";
            /**
             * Name Similarity
             * @description Case- and Vietnamese-diacritic-insensitive fuzzy similarity in [0, 1].
             */
            name_similarity: number;
            /**
             * Native Name
             * @description Optional saved native-script name.
             */
            native_name?: string | null;
            /**
             * Place Id
             * Format: uuid
             * @description Existing owner-scoped Place UUID.
             */
            place_id: string;
            /**
             * Source Type
             * @description Saved place provenance source_type.
             * @enum {string}
             */
            source_type: "PROVIDER_GEOAPIFY" | "PROVIDER_PHOTON" | "PROVIDER_NOMINATIM" | "MANUAL_USER" | "MANUAL_OVERRIDE";
        };
        /**
         * EntitlementEventResponse
         * @description Non-sensitive control-stream event describing scope grant or revocation.
         */
        EntitlementEventResponse: {
            /**
             * Control Cursor
             * @description Composite '<commit_xid>:<control_seq>' cursor.
             */
            control_cursor: string;
            /**
             * Control Seq
             * @description Monotonic entitlement_events sequence number.
             */
            control_seq: number;
            /**
             * Key Epoch
             * @description Monotonic local encryption key epoch.
             */
            key_epoch: number;
            /**
             * Occurred At
             * Format: date-time
             * @description UTC timestamp when the control event occurred.
             */
            occurred_at: string;
            /**
             * Scope Id
             * @description Affected trip scope identifier.
             */
            scope_id: string;
            /**
             * Scope Version
             * @description Monotonic entitlement version.
             */
            scope_version: number;
            /**
             * Status
             * @description Entitlement status.
             * @enum {string}
             */
            status: "ACTIVE" | "REVOKED";
        };
        /**
         * ExecuteSyncCommandRequest
         * @description Strict authoritative write command envelope for POST /api/v1/sync/commands (v1 & v2).
         */
        ExecuteSyncCommandRequest: {
            /**
             * Base Version
             * @description Expected optimistic concurrency version (null/0 on create, >=1 on update/delete).
             */
            base_version?: number | null;
            /**
             * Client Created At
             * Format: date-time
             * @description Timezone-aware UTC timestamp when client created this command (120d cutoff).
             */
            client_created_at: string;
            /**
             * Command Type
             * @description Authoritative Solo Trip, CandidateRoute, Finalization, or Budget command type.
             * @enum {string}
             */
            command_type: "trip.create" | "trip.update" | "trip.delete" | "route.create" | "route.update_meta" | "route.set_anchor" | "route.stop.update_details" | "route.transit.upsert" | "route.day_trip.upsert" | "route.cost_line.upsert" | "route.cost_line.remove" | "route.structure.apply" | "route.delete" | "trip.finalize_route" | "trip.start_known_route" | "trip.return_to_exploring" | "plan.structure.apply" | "plan.dates.materialize" | "plan.transit.select_option" | "plan.boundary_transit.set" | "budget.confirm_initial_baseline" | "budget.estimate.upsert" | "place.create_manual" | "wishlist.upsert" | "wishlist.remove" | "wishlist.override_hours" | "schedule.item.create" | "schedule.item.update" | "schedule.item.delete" | "schedule.item.set_status" | "schedule.item.pin_toggle" | "schedule.ripple_shift.apply" | "schedule.disruption.apply" | "schedule.transport.switch" | "booking.upsert" | "booking.cancel" | "needs_review.resolve" | "lodging.upsert" | "lodging.delete" | "checklist.item.create" | "checklist.item.update" | "checklist.item.set_status" | "checklist.item.delete" | "trip.activate" | "trip.complete" | "trip.cancel" | "trip.archive" | "trip.restore" | "trip.update_boundaries" | "trip.settings.update";
            /**
             * Device Id
             * @description Non-security client installation identifier recorded for audit metadata.
             */
            device_id: string;
            /**
             * Entity Id
             * Format: uuid
             * @description Primary target aggregate UUID (trip_id, route_id, or budget_id).
             */
            entity_id: string;
            /**
             * Operation Id
             * @description Client-generated unique operation ID scoped by (actor_id, operation_id).
             */
            operation_id: string;
            /** @description Strict command-specific payload validated per command_type (extra fields forbidden). */
            payload?: components["schemas"]["SyncCommandPayload"];
            /**
             * Sync Protocol Version
             * @description Client sync protocol version (1 for R1.0, 2 for R1.1, 3 for R1.2+).
             */
            sync_protocol_version: number;
        };
        /**
         * ExecutionPreviewRequest
         * @description Strict Phase-1 execution preview request wrapper (`extra='forbid'`).
         */
        ExecutionPreviewRequest: {
            /**
             * Device Timezone
             * @description Caller IANA timezone used solely for display validation.
             * @default UTC
             */
            device_timezone: string;
            /**
             * Manual Opening Overrides
             * @description Optional trip-local place opening overrides.
             */
            manual_opening_overrides?: {
                [key: string]: unknown;
            }[] | null;
            /**
             * Manual Place Availabilities
             * @description Optional explicit place availability snapshots.
             */
            manual_place_availabilities?: {
                [key: string]: unknown;
            }[] | null;
            /**
             * Manual Travel Estimates
             * @description Optional explicit segment travel estimates.
             */
            manual_travel_estimates?: {
                [key: string]: unknown;
            }[] | null;
            /**
             * Request
             * @description Typed B1 execution preview request payload.
             */
            request: {
                [key: string]: unknown;
            };
        };
        /** InitialTargetBaselineResponse */
        InitialTargetBaselineResponse: {
            /** Amount */
            amount?: string | null;
            /** Amount Minor */
            amount_minor?: string | null;
            /** Set At Utc */
            set_at_utc?: string | null;
            /** Source Revision */
            source_revision?: number | null;
            /**
             * Status
             * @enum {string}
             */
            status: "UNSET" | "SET";
        };
        /** LivenessResponse */
        LivenessResponse: {
            /**
             * Status
             * @description Process liveness indicator.
             * @constant
             */
            status: "alive";
        };
        /**
         * MaterializationPreviewResponse
         * @description Non-mutating Phase-1 TIME-01 date materialization preview with DST diagnostics.
         */
        MaterializationPreviewResponse: {
            /** Base Plan Revision */
            base_plan_revision: number;
            /** Can Apply Directly */
            can_apply_directly: boolean;
            /**
             * Expires At Utc
             * Format: date-time
             */
            expires_at_utc: string;
            /** Hard Booking Conflict Ids */
            hard_booking_conflict_ids: string[];
            /** Items */
            items: {
                [key: string]: unknown;
            }[];
            /** Out Of Range Item Ids */
            out_of_range_item_ids: string[];
            /**
             * Plan Id
             * Format: uuid
             */
            plan_id: string;
            /** Preview Hash */
            preview_hash: string;
            /** Preview Input Hash */
            preview_input_hash: string;
            /** Preview Token */
            preview_token: string;
            /** Rule Set Version */
            rule_set_version: string;
            /** Trip End Date */
            trip_end_date: string;
            /** Trip Start Date */
            trip_start_date: string;
            /** Tzdb Version */
            tzdb_version: string;
            /** Unresolved Dst Item Ids */
            unresolved_dst_item_ids: string[];
        };
        /**
         * PlaceCandidateResponse
         * @description Standardized provider geocoding/search result (not persisted until user selects it).
         */
        PlaceCandidateResponse: {
            /**
             * Address
             * @description Formatted street/locality address.
             */
            address: string;
            /**
             * Attribution Text
             * @description Required visible provider/OSM attribution text.
             */
            attribution_text: string;
            /**
             * Category
             * @description Place category label.
             */
            category: string;
            /**
             * City
             * @description Resolved city or locality label.
             */
            city: string;
            /**
             * Country Code
             * @description ISO-2 uppercase country code.
             */
            country_code: string;
            /**
             * Display Name
             * @description Canonical Unicode place name.
             */
            display_name: string;
            /**
             * Expires At Utc
             * @description Optional upstream freshness expiry timestamp.
             */
            expires_at_utc?: string | null;
            /**
             * Iana Timezone
             * @description Optional canonical IANA timezone if supplied by provider.
             */
            iana_timezone?: string | null;
            /**
             * Latitude
             * @description WGS-84 latitude.
             */
            latitude: number;
            /**
             * Longitude
             * @description WGS-84 longitude.
             */
            longitude: number;
            /**
             * Native Name
             * @description Optional native-script place name.
             */
            native_name?: string | null;
            /**
             * Observed At Utc
             * Format: date-time
             * @description UTC timestamp when result was fetched.
             */
            observed_at_utc: string;
            /**
             * Opening Hours
             * @description Optional structured opening hours metadata.
             */
            opening_hours?: {
                [key: string]: unknown;
            } | null;
            /**
             * Source Ref
             * @description Opaque provider/OSM identifier.
             */
            source_ref: string;
            /**
             * Source Type
             * @description ADR-008 provenance source_type.
             * @enum {string}
             */
            source_type: "PROVIDER_GEOAPIFY" | "PROVIDER_PHOTON" | "PROVIDER_NOMINATIM" | "MANUAL_USER" | "MANUAL_OVERRIDE";
        };
        /**
         * PlaceSearchItemResponse
         * @description Single search suggestion paired with caller-scoped 100m duplicate hints.
         */
        PlaceSearchItemResponse: {
            /** @description Standardized provider place candidate. */
            candidate: components["schemas"]["PlaceCandidateResponse"];
            /**
             * Duplicate Matches
             * @description Caller's own saved places matching by provider ID or <= 100m + fuzzy name.
             */
            duplicate_matches: components["schemas"]["DuplicateCandidateResponse"][];
        };
        /**
         * PlaceSearchResponse
         * @description Response envelope for GET /api/v1/places/search.
         */
        PlaceSearchResponse: {
            /**
             * Attribution Text
             * @description Visible provider/OSM attribution string.
             */
            attribution_text: string;
            /**
             * Cache Hit
             * @description True when served from server-side non-PII TTL cache.
             */
            cache_hit: boolean;
            /**
             * Items
             * @description Top geocoding suggestions enriched with owner-scoped duplicate hints.
             */
            items: components["schemas"]["PlaceSearchItemResponse"][];
            /**
             * Manual Fallback Available
             * @description Always true: manual place entry is always available even offline/outage.
             * @default true
             */
            manual_fallback_available: boolean;
            /**
             * Provider Status
             * @description Provider status (OK, CACHED, or DISABLED).
             * @enum {string}
             */
            provider_status: "OK" | "CACHED" | "DISABLED" | "FALLBACK_HAVERSINE" | "CIRCUIT_OPEN" | "QUOTA_EXHAUSTED" | "UPSTREAM_RATE_LIMITED" | "UPSTREAM_UNAVAILABLE";
        };
        /**
         * PreviewCandidateRouteStructureRequest
         * @description Strict Phase-1 structural preview request for Exploring CandidateRoutes.
         */
        PreviewCandidateRouteStructureRequest: {
            /**
             * Command
             * @description Typed CandidateStructureCommand object (CandidateInsertStop, CandidateRemoveStop, CandidateReorderStops, CandidateRemoveDayTrip, or CandidateMergeAdjacentStops).
             */
            command: {
                [key: string]: unknown;
            };
        };
        /**
         * PreviewMaterializeDatesRequest
         * @description Strict Phase-1 preview request for RELATIVE_DAY -> real calendar date materialization.
         */
        PreviewMaterializeDatesRequest: {
            /**
             * Resolutions
             * @description Optional DST resolution choices keyed by item_id ({ambiguous_policy: REJECT|EARLIER|LATER, nonexistent_policy: REJECT|NEXT_VALID|SHIFT_FORWARD}).
             */
            resolutions?: {
                [key: string]: {
                    [key: string]: string;
                };
            } | null;
            /**
             * Trip Start Date
             * @description ISO calendar start date (YYYY-MM-DD) for Day 1 of the TripPlan.
             */
            trip_start_date: string;
        };
        /**
         * PreviewPlanStructureRequest
         * @description Strict Phase-1 structural preview request for Planning/Active TripPlans.
         */
        PreviewPlanStructureRequest: {
            /**
             * Command
             * @description Typed TripPlan StructureCommand (InsertTripLeg, RemoveTripLeg, MoveTripLeg, AddDayTrip, ScheduleDayTrip, RemoveDayTrip, PromoteDayTripToTripLeg, DemoteTripLegToDayTrip, ApplyScheduleProposal, or FullDaySwap).
             */
            command: {
                [key: string]: unknown;
            };
        };
        /**
         * ProblemDetails
         * @description RFC 9457 Problem Details envelope with TravelPartner extensions.
         */
        ProblemDetails: {
            /**
             * Blocking Reasons
             * @description Machine-readable domain invariant or completeness blocking reason codes.
             */
            blocking_reasons?: string[] | null;
            /**
             * Code
             * @description Stable machine-readable TravelPartner error code.
             */
            code: string;
            /**
             * Conflict Entity Id
             * @description Entity UUID that triggered a 409 conflict.
             */
            conflict_entity_id?: string | null;
            /**
             * Conflict Entity Type
             * @description Entity type that triggered a 409 VERSION_CONFLICT or REPREVIEW_REQUIRED.
             */
            conflict_entity_type?: string | null;
            /**
             * Current Plan Revision
             * @description Current authoritative TripPlan revision on structural drift.
             */
            current_plan_revision?: number | null;
            /**
             * Current Route Revision
             * @description Current authoritative CandidateRoute revision on structural drift.
             */
            current_route_revision?: number | null;
            /**
             * Detail
             * @description Safe, redacted explanation specific to this occurrence.
             */
            detail: string;
            /**
             * Duplicate Candidates
             * @description Potential nearby duplicate places returned on soft-duplicate check.
             */
            duplicate_candidates?: {
                [key: string]: unknown;
            }[] | null;
            /**
             * Entitlement Events
             * @description Non-sensitive scope entitlement control events attached to 410 responses.
             */
            entitlement_events?: {
                [key: string]: unknown;
            }[] | null;
            /**
             * Errors
             * @description Sanitized validation issues when status is 422.
             */
            errors?: components["schemas"]["ValidationIssue"][] | null;
            /**
             * Impact Preview
             * @description Fresh server structural impact preview returned on 409 REPREVIEW_REQUIRED.
             */
            impact_preview?: {
                [key: string]: unknown;
            } | null;
            /**
             * Instance
             * @description Opaque occurrence reference bound to the request ID.
             */
            instance: string;
            /**
             * Max Offline Days
             * @description Maximum offline command age in days when 409 SYNC_OPERATION_EXPIRED.
             */
            max_offline_days?: number | null;
            /**
             * Min Retained Cursor
             * @description Oldest retained sync cursor when 410 SYNC_CURSOR_EXPIRED.
             */
            min_retained_cursor?: string | null;
            /**
             * Next Control Cursor
             * @description Next entitlement control cursor attached to 410 responses.
             */
            next_control_cursor?: string | null;
            /**
             * Provider Status
             * @description Degraded upstream provider state for graceful fallback messaging.
             */
            provider_status?: string | null;
            /**
             * Request Id
             * @description Server-generated request identifier.
             */
            request_id: string;
            /**
             * Required Decisions
             * @description Entity or HardBooking identifiers requiring explicit Owner disposition.
             */
            required_decisions?: string[] | null;
            /**
             * Resync Required
             * @description True when the client must run a full snapshot resync.
             */
            resync_required?: boolean | null;
            /**
             * Retry After Seconds
             * @description Suggested retry delay in seconds for transient contention or throttling.
             */
            retry_after_seconds?: number | null;
            /**
             * Rule Set Version
             * @description Authoritative domain rule-set version for structural preview/apply.
             */
            rule_set_version?: string | null;
            /**
             * Server Bundle
             * @description Authoritative multi-entity server bundle returned on multi-entity 409.
             */
            server_bundle?: {
                [key: string]: unknown;
            } | null;
            /**
             * Server Snapshot
             * @description Authoritative non-sensitive server snapshot on 409 VERSION_CONFLICT.
             */
            server_snapshot?: {
                [key: string]: unknown;
            } | null;
            /**
             * Server Version
             * @description Authoritative server entity version when status is 409 VERSION_CONFLICT.
             */
            server_version?: number | null;
            /**
             * Session Revoked
             * @description True when the caller's signed session has been revoked.
             */
            session_revoked?: boolean | null;
            /**
             * Status
             * @description HTTP status code for this occurrence.
             */
            status: number;
            /**
             * Supported Versions
             * @description Supported sync protocol versions when 426 SYNC_PROTOCOL_UNSUPPORTED.
             */
            supported_versions?: number[] | null;
            /**
             * Title
             * @description Short human-readable summary of the problem type.
             */
            title: string;
            /**
             * Type
             * @description Stable URI identifying the problem type.
             */
            type: string;
        };
        /** ReadinessResponse */
        ReadinessResponse: {
            /**
             * Status
             * @description Runtime dependency readiness indicator.
             * @constant
             */
            status: "ready";
        };
        /**
         * ReverseGeocodeRequest
         * @description Strict request payload for POST /api/v1/places/reverse.
         */
        ReverseGeocodeRequest: {
            /**
             * Language
             * @description Optional short BCP-47 preferred language tag (e.g., en, vi, ja).
             */
            language?: string | null;
            /**
             * Latitude
             * @description WGS-84 latitude in degrees (-90..90).
             */
            latitude: number;
            /**
             * Longitude
             * @description WGS-84 longitude in degrees (-180..180).
             */
            longitude: number;
        };
        /**
         * ReverseGeocodeResponse
         * @description Response envelope for POST /api/v1/places/reverse.
         */
        ReverseGeocodeResponse: {
            /**
             * Attribution Text
             * @description Visible provider/OSM attribution string.
             */
            attribution_text: string;
            /**
             * Cache Hit
             * @description True when served from server-side non-PII TTL cache.
             */
            cache_hit: boolean;
            /** @description Resolved place candidate at pin coordinates, or null if none/disabled. */
            candidate?: components["schemas"]["PlaceCandidateResponse"] | null;
            /**
             * Duplicate Matches
             * @description Caller's own saved places matching by provider ID or <= 100m + fuzzy name.
             */
            duplicate_matches: components["schemas"]["DuplicateCandidateResponse"][];
            /**
             * Manual Fallback Available
             * @description Always true: manual place entry is always available.
             * @default true
             */
            manual_fallback_available: boolean;
            /**
             * Provider Status
             * @description Provider status (OK, CACHED, or DISABLED).
             * @enum {string}
             */
            provider_status: "OK" | "CACHED" | "DISABLED" | "FALLBACK_HAVERSINE" | "CIRCUIT_OPEN" | "QUOTA_EXHAUSTED" | "UPSTREAM_RATE_LIMITED" | "UPSTREAM_UNAVAILABLE";
        };
        /**
         * RevokeAllSessionsResponse
         * @description Confirmation of account-wide global session revocation.
         */
        RevokeAllSessionsResponse: {
            /**
             * Revoked Before Utc
             * Format: date-time
             * @description UTC watermark at or before which all previously issued JWTs are revoked.
             */
            revoked_before_utc: string;
            /**
             * Revoked Count
             * @description Number of ACTIVE sessions transitioned.
             */
            revoked_count: number;
            /**
             * Session Epoch
             * @description New monotonic account session epoch.
             */
            session_epoch: number;
        };
        /**
         * RevokeSessionResponse
         * @description Confirmation of a single-session revocation.
         */
        RevokeSessionResponse: {
            /**
             * Revoked At
             * Format: date-time
             * @description UTC timestamp when revocation took effect.
             */
            revoked_at: string;
            /**
             * Session Id
             * Format: uuid
             * @description Revoked session UUID.
             */
            session_id: string;
            /**
             * Status
             * @description Terminal revoked session status.
             * @constant
             */
            status: "REVOKED";
        };
        /**
         * RippleShiftPreviewResponse
         * @description Non-mutating Phase-1 Ripple Shift preview response.
         */
        RippleShiftPreviewResponse: {
            /** Blocking Reason Codes */
            blocking_reason_codes: string[];
            /** Can Apply */
            can_apply: boolean;
            /** Diagnostics */
            diagnostics: {
                [key: string]: unknown;
            }[];
            /**
             * Expires At Utc
             * Format: date-time
             */
            expires_at_utc: string;
            /** Is Noop */
            is_noop: boolean;
            /** Operation */
            operation: string;
            /** Plan Id */
            plan_id: string;
            /** Preview Input Hash */
            preview_input_hash: string;
            /** Preview Token */
            preview_token: string;
            /** Proposed Effects */
            proposed_effects: {
                [key: string]: unknown;
            }[];
            /** Protected Item Ids */
            protected_item_ids: string[];
            /** Resulting Conflicts */
            resulting_conflicts: {
                [key: string]: unknown;
            };
            /** Rule Set Version */
            rule_set_version: string;
            /** Shifted Items */
            shifted_items: {
                [key: string]: unknown;
            }[];
            /** Source Revisions */
            source_revisions: {
                [key: string]: unknown;
            };
            /** Trip Id */
            trip_id: string;
            /** Tzdb Version */
            tzdb_version: string;
            /** Unresolved Dst Item Ids */
            unresolved_dst_item_ids: string[];
        };
        /** RouteCostBreakdownResponse */
        RouteCostBreakdownResponse: {
            /** Country Visa Total Amount */
            country_visa_total_amount: string;
            /** Country Visa Total Minor */
            country_visa_total_minor: string;
            /** Destination Total Amount */
            destination_total_amount: string;
            /** Destination Total Minor */
            destination_total_minor: string;
            /** Group Total Amount */
            group_total_amount: string;
            /** Group Total Minor */
            group_total_minor: string;
            /** Included In Main Ticket Line Ids */
            included_in_main_ticket_line_ids: string[];
            /** Internal Transit Total Amount */
            internal_transit_total_amount: string;
            /** Internal Transit Total Minor */
            internal_transit_total_minor: string;
            /** Per Person Amount */
            per_person_amount: string;
            /** Per Person Minor */
            per_person_minor: string;
            /** Per Person Per Day Amount */
            per_person_per_day_amount: string;
            /** Per Person Per Day Minor */
            per_person_per_day_minor: string;
            /** Trip Currency */
            trip_currency: string;
            /** Trip Level Total Amount */
            trip_level_total_amount: string;
            /** Trip Level Total Minor */
            trip_level_total_minor: string;
        };
        /**
         * RouteDurationEstimateResponse
         * @description Numeric distance & travel duration estimate with ADR-008 provenance (zero geometries).
         */
        RouteDurationEstimateResponse: {
            /**
             * Attribution Text
             * @description Visible routing attribution or offline label.
             */
            attribution_text: string;
            /**
             * Distance Km
             * @description Estimated travel distance in kilometers.
             */
            distance_km: number;
            /**
             * Duration Minutes
             * @description Estimated travel duration in minutes.
             */
            duration_minutes: number;
            /**
             * Expires At Utc
             * @description Optional expiry timestamp.
             */
            expires_at_utc?: string | null;
            /**
             * Is Fallback
             * @description True when degraded from online routing to offline Haversine.
             */
            is_fallback: boolean;
            /**
             * Mode
             * @description Evaluated transport mode.
             * @enum {string}
             */
            mode: "CAR" | "BUS" | "TRAIN" | "PLANE" | "FERRY" | "WALK" | "BIKE";
            /**
             * Observed At Utc
             * Format: date-time
             * @description UTC timestamp when estimate was computed.
             */
            observed_at_utc: string;
            /**
             * Source Ref
             * @description Opaque routing profile/estimator reference.
             */
            source_ref: string;
            /**
             * Source Type
             * @description ADR-008 routing provenance source_type.
             * @enum {string}
             */
            source_type: "PROVIDER_GEOAPIFY" | "PROVIDER_ORS" | "HAVERSINE_OFFLINE" | "MANUAL_OVERRIDE";
        };
        /** RouteValidationSummaryResponse */
        RouteValidationSummaryResponse: {
            /** Completeness Issues */
            completeness_issues: string[];
            /** Country Reentry Warnings */
            country_reentry_warnings: string[];
            /** Distinct Countries */
            distinct_countries: string[];
            /**
             * Estimate Status
             * @enum {string}
             */
            estimate_status: "COMPLETE" | "INCOMPLETE_ESTIMATE";
            /** Is Complete For Standard Finalize */
            is_complete_for_standard_finalize: boolean;
            /** Is Structurally Valid */
            is_structurally_valid: boolean;
            /** Structural Errors */
            structural_errors: string[];
        };
        /**
         * RoutingEstimateRequest
         * @description Strict request payload for POST /api/v1/routing/estimate.
         */
        RoutingEstimateRequest: {
            /**
             * Allow Offline Fallback
             * @description When true (default), degrade gracefully to deterministic HAVERSINE_OFFLINE estimation if the online routing provider is disabled, rate-limited, or unavailable.
             * @default true
             */
            allow_offline_fallback: boolean;
            /**
             * Destination Latitude
             * @description Destination WGS-84 latitude.
             */
            destination_latitude: number;
            /**
             * Destination Longitude
             * @description Destination WGS-84 longitude.
             */
            destination_longitude: number;
            /**
             * Mode
             * @description Transport mode (CAR, BUS, TRAIN, PLANE, FERRY, WALK, BIKE).
             * @enum {string}
             */
            mode: "CAR" | "BUS" | "TRAIN" | "PLANE" | "FERRY" | "WALK" | "BIKE";
            /**
             * Origin Latitude
             * @description Origin WGS-84 latitude.
             */
            origin_latitude: number;
            /**
             * Origin Longitude
             * @description Origin WGS-84 longitude.
             */
            origin_longitude: number;
        };
        /**
         * RoutingEstimateResponse
         * @description Response envelope for POST /api/v1/routing/estimate.
         */
        RoutingEstimateResponse: {
            /**
             * Cache Hit
             * @description True when served from server-side non-PII TTL cache.
             */
            cache_hit: boolean;
            /** @description Numeric travel distance/duration estimate. */
            estimate: components["schemas"]["RouteDurationEstimateResponse"];
            /**
             * Provider Status
             * @description Provider status (OK, CACHED, or FALLBACK_HAVERSINE).
             * @enum {string}
             */
            provider_status: "OK" | "CACHED" | "DISABLED" | "FALLBACK_HAVERSINE" | "CIRCUIT_OPEN" | "QUOTA_EXHAUSTED" | "UPSTREAM_RATE_LIMITED" | "UPSTREAM_UNAVAILABLE";
        };
        /**
         * SessionStatusResponse
         * @description Zero-PII response returned strictly when a signed expired JWT is not revoked.
         */
        SessionStatusResponse: {
            /**
             * Session Status
             * @description Confirms the account and session remain ACTIVE despite token expiration.
             * @constant
             */
            session_status: "EXPIRED_NOT_REVOKED";
        };
        /**
         * StoredPlaceResponse
         * @description Persisted account-owned Place snapshot resolved inside Trip Wishlist responses.
         */
        StoredPlaceResponse: {
            /**
             * Address
             * @description Formatted address.
             */
            address: string;
            /**
             * Attribution Text
             * @description Visible attribution text.
             */
            attribution_text: string;
            /**
             * Category
             * @description Place category label.
             */
            category: string;
            /**
             * City
             * @description City or locality name.
             */
            city: string;
            /**
             * City Key
             * @description Canonical city slug shared across repeated-city legs.
             */
            city_key: string;
            /**
             * Country Code
             * @description ISO-2 uppercase country code.
             */
            country_code: string;
            /**
             * Display Name
             * @description Canonical Unicode display name.
             */
            display_name: string;
            /**
             * Expires At Utc
             * @description Optional expiry timestamp.
             */
            expires_at_utc?: string | null;
            /**
             * Iana Timezone
             * @description Canonical IANA timezone identifier.
             */
            iana_timezone: string;
            /**
             * Id
             * Format: uuid
             * @description Place UUID.
             */
            id: string;
            /**
             * Is Verified
             * @description False for private Unverified manual places.
             */
            is_verified: boolean;
            /**
             * Latitude
             * @description Optional WGS-84 latitude.
             */
            latitude?: number | null;
            /**
             * Longitude
             * @description Optional WGS-84 longitude.
             */
            longitude?: number | null;
            /**
             * Native Name
             * @description Optional native-script name.
             */
            native_name?: string | null;
            /**
             * Normalized Name
             * @description Vietnamese-diacritic-folded search/dedup key.
             */
            normalized_name: string;
            /**
             * Notes
             * @description Private owner place notes.
             */
            notes: string;
            /**
             * Observed At Utc
             * Format: date-time
             * @description UTC observation timestamp.
             */
            observed_at_utc: string;
            /**
             * Opening Hours
             * @description Default place opening hours metadata.
             */
            opening_hours?: {
                [key: string]: unknown;
            } | null;
            /**
             * Source Ref
             * @description Opaque provider/OSM ID if verified.
             */
            source_ref?: string | null;
            /**
             * Source Type
             * @description ADR-008 provenance source_type.
             * @enum {string}
             */
            source_type: "PROVIDER_GEOAPIFY" | "PROVIDER_PHOTON" | "PROVIDER_NOMINATIM" | "MANUAL_USER" | "MANUAL_OVERRIDE";
            /**
             * Version
             * @description Place record version.
             */
            version: number;
        };
        /**
         * StructureImpactPreviewResponse
         * @description Non-mutating Phase-1 impact preview for a TripPlan structural command.
         */
        StructureImpactPreviewResponse: {
            /** Adjacent Merge Pairs */
            adjacent_merge_pairs: string[][];
            /** Affected Hard Booking Ids */
            affected_hard_booking_ids: string[];
            /** Affected Hard Booking Item Ids */
            affected_hard_booking_item_ids: string[];
            /** Affected Soft Booking Ids */
            affected_soft_booking_ids: string[];
            /** Base Plan Revision */
            base_plan_revision: number;
            /** Blocking Reasons */
            blocking_reasons: string[];
            /** Boundaries Changed */
            boundaries_changed: string[];
            /** Broken Transits With Data Ids */
            broken_transits_with_data_ids: string[];
            /** Budget Forecast Revision Needed */
            budget_forecast_revision_needed: boolean;
            /** Can Proceed With Decisions */
            can_proceed_with_decisions: boolean;
            /** Command Type */
            command_type: string;
            /**
             * Expires At Utc
             * Format: date-time
             */
            expires_at_utc: string;
            /** Orphaned Day Trip Ids */
            orphaned_day_trip_ids: string[];
            /**
             * Plan Id
             * Format: uuid
             */
            plan_id: string;
            /** Preserved Hard Booking Ids On Original Slot */
            preserved_hard_booking_ids_on_original_slot: string[];
            /** Preview Input Hash */
            preview_input_hash: string;
            /** Preview Token */
            preview_token: string;
            /** Red Conflict Item Ids */
            red_conflict_item_ids: string[];
            /** Resulting Leg Count */
            resulting_leg_count: number;
            /** Resulting Total Days */
            resulting_total_days: number;
            /** Reusable Broken Transit Ids */
            reusable_broken_transit_ids: string[];
            /** Rule Set Version */
            rule_set_version: string;
            /** Unscheduled Item Ids */
            unscheduled_item_ids: string[];
            /** Visa Reentry Warnings */
            visa_reentry_warnings: string[];
        };
        /**
         * SyncChangeResponse
         * @description Single committed domain change event from the commit-safe xid8 feed.
         */
        SyncChangeResponse: {
            /**
             * Change Seq
             * @description Monotonic sync_changes sequence number.
             */
            change_seq: number;
            /**
             * Change Type
             * @description UPSERT or TOMBSTONE.
             * @enum {string}
             */
            change_type: "UPSERT" | "TOMBSTONE";
            /**
             * Cursor
             * @description Composite '<commit_xid>:<change_seq>' (v1) or 'v2:<xid>:<seq>' (v2) cursor.
             */
            cursor: string;
            /**
             * Entity Id
             * Format: uuid
             * @description Changed entity UUID.
             */
            entity_id: string;
            /**
             * Entity Type
             * @description Changed domain entity type.
             * @enum {string}
             */
            entity_type: "trip" | "candidate_route" | "trip_plan" | "trip_budget" | "place" | "wishlist_item" | "booking" | "schedule_item" | "trip_lodging" | "checklist_item";
            /**
             * Entity Version
             * @description Committed entity version.
             */
            entity_version: number;
            /**
             * Occurred At
             * Format: date-time
             * @description UTC server commit timestamp.
             */
            occurred_at: string;
            /**
             * Origin Operation Id
             * @description Originating operation_id for ACK deduplication.
             */
            origin_operation_id: string;
            /**
             * Payload
             * @description Canonical entity or tombstone payload.
             */
            payload: {
                [key: string]: unknown;
            };
            /**
             * Scope Id
             * @description Trip scope identifier.
             */
            scope_id: string;
        };
        /**
         * SyncChangesResponse
         * @description Commit-safe incremental change feed page returned by GET /api/v1/sync/changes.
         */
        SyncChangesResponse: {
            /**
             * Changes
             * @description Committed domain changes strictly below pg_snapshot_xmin.
             */
            changes: components["schemas"]["SyncChangeResponse"][];
            /**
             * Entitlement Events
             * @description Control-stream entitlement events since control_cursor.
             */
            entitlement_events: components["schemas"]["EntitlementEventResponse"][];
            /**
             * Has More
             * @description True when additional committed changes remain.
             */
            has_more: boolean;
            /**
             * Next Control Cursor
             * @description Next control_cursor to persist atomically.
             */
            next_control_cursor: string;
            /**
             * Next Cursor
             * @description Next domain change cursor to persist atomically.
             */
            next_cursor: string;
            /**
             * Protocol Version
             * @description Active sync protocol version.
             */
            protocol_version: number;
            /**
             * Server Time
             * Format: date-time
             * @description Current UTC server clock timestamp.
             */
            server_time: string;
        };
        /**
         * SyncCommandPayload
         * @description Top-level command payload envelope validated strictly per command_type at dispatch.
         */
        SyncCommandPayload: {
            /**
             * Base Currency
             * @description Optional uppercase ISO-4217 currency code from iso4217-subset/v1.
             */
            base_currency?: string | null;
            /**
             * Destination Summary
             * @description Trimmed Unicode destination summary label.
             */
            destination_summary?: string | null;
            /**
             * End At Utc
             * @description Optional timezone-aware UTC end boundary instant.
             */
            end_at_utc?: string | null;
            /**
             * End Timezone
             * @description Optional canonical IANA end timezone.
             */
            end_timezone?: string | null;
            /**
             * Expected Travelers
             * @description Optional Solo budget traveler estimate (1..20).
             */
            expected_travelers?: number | null;
            /**
             * Notes
             * @description Optional Unicode trip notes.
             */
            notes?: string | null;
            /**
             * Start At Utc
             * @description Optional timezone-aware UTC start boundary instant.
             */
            start_at_utc?: string | null;
            /**
             * Start Timezone
             * @description Optional canonical IANA start timezone.
             */
            start_timezone?: string | null;
            /**
             * Title
             * @description Trimmed Unicode trip title.
             */
            title?: string | null;
        } & {
            [key: string]: unknown;
        };
        /**
         * SyncCommandResponse
         * @description Authoritative ACK returned by POST /api/v1/sync/commands (v1 & v2).
         */
        SyncCommandResponse: {
            /**
             * Affected Entities
             * @description Ordered list of every entity mutated atomically by this command (v2).
             */
            affected_entities?: components["schemas"]["AffectedEntityAckResponse"][] | null;
            /**
             * Applied At
             * Format: date-time
             * @description UTC server timestamp when the command committed.
             */
            applied_at: string;
            /**
             * Change Seq
             * @description Highest committed sync_changes sequence number.
             */
            change_seq: number;
            /**
             * Deleted At
             * @description Tombstone timestamp if primary entity was soft-deleted; null otherwise.
             */
            deleted_at?: string | null;
            /**
             * Entity Id
             * Format: uuid
             * @description Primary affected entity UUID.
             */
            entity_id: string;
            /**
             * Entity Type
             * @description Primary mutated domain entity type (always populated by server).
             */
            entity_type?: ("trip" | "candidate_route" | "trip_plan" | "trip_budget" | "place" | "wishlist_item" | "booking" | "schedule_item" | "trip_lodging" | "checklist_item") | null;
            /**
             * Operation Id
             * @description Confirmed operation identifier.
             */
            operation_id: string;
            /**
             * Replayed
             * @description True when served from a committed idempotency record.
             */
            replayed: boolean;
            /**
             * Scope Id
             * @description Canonical scope identifier ('trip:<uuid>').
             */
            scope_id: string;
            /** @description Authoritative server Trip representation for the owning trip. */
            server_trip: components["schemas"]["TripResponse"];
            /**
             * Version
             * @description Confirmed primary entity version for this operation.
             */
            version: number;
        };
        /**
         * SyncSnapshotResponse
         * @description Consistent REPEATABLE READ full snapshot with RFC 8785 JCS SHA-256 integrity checksum.
         */
        SyncSnapshotResponse: {
            /**
             * Authorized Scopes
             * @description Caller's active authorized trip scopes ordered by scope_id.
             */
            authorized_scopes: components["schemas"]["AuthorizedScopeResponse"][];
            /**
             * Booking Tombstones
             * @description Minimal Booking tombstones (populated when protocol_version >= 3).
             */
            booking_tombstones?: components["schemas"]["TripTombstoneResponse"][] | null;
            /**
             * Bookings
             * @description Active/cancelled normalized Bookings ordered by id (protocol_version >= 3).
             */
            bookings?: {
                [key: string]: unknown;
            }[] | null;
            /**
             * Candidate Route Tombstones
             * @description Minimal CandidateRoute tombstones (populated when protocol_version >= 2).
             */
            candidate_route_tombstones?: components["schemas"]["TripTombstoneResponse"][] | null;
            /**
             * Candidate Routes
             * @description Active CandidateRoutes ordered by id (populated when protocol_version >= 2).
             */
            candidate_routes?: {
                [key: string]: unknown;
            }[] | null;
            /**
             * Checklist Item Tombstones
             * @description Minimal ChecklistItem tombstones (populated when protocol_version >= 3).
             */
            checklist_item_tombstones?: components["schemas"]["TripTombstoneResponse"][] | null;
            /**
             * Checklist Items
             * @description Active manual ChecklistItems ordered by id (protocol_version >= 3).
             */
            checklist_items?: {
                [key: string]: unknown;
            }[] | null;
            /**
             * Checksum Sha256
             * @description Lowercase hex RFC 8785 JCS SHA-256 digest of snapshot contents.
             */
            checksum_sha256: string;
            /**
             * Generated At
             * Format: date-time
             * @description UTC timestamp when the snapshot was generated.
             */
            generated_at: string;
            /**
             * Items
             * @description Caller's active non-deleted Solo Trips ordered by id.
             */
            items: components["schemas"]["TripResponse"][];
            /**
             * Latest Control Cursor
             * @description Safe control_cursor anchor for control catch-up.
             */
            latest_control_cursor: string;
            /**
             * Places
             * @description Caller's active owned Places ordered by id (protocol_version >= 2).
             */
            places?: {
                [key: string]: unknown;
            }[] | null;
            /**
             * Protocol Version
             * @description Active sync protocol version (1, 2, or 3).
             */
            protocol_version: number;
            /**
             * Schedule Item Tombstones
             * @description Minimal ScheduleItem tombstones (populated when protocol_version >= 3).
             */
            schedule_item_tombstones?: components["schemas"]["TripTombstoneResponse"][] | null;
            /**
             * Schedule Items
             * @description Active normalized ScheduleItems ordered by id (protocol_version >= 3).
             */
            schedule_items?: {
                [key: string]: unknown;
            }[] | null;
            /**
             * Snapshot Cursor
             * @description Safe anchor cursor ('<xid>:<seq>' for v1, 'v2:<xid>:<seq>' for v2, 'v3:<xid>:<seq>' for v3).
             */
            snapshot_cursor: string;
            /**
             * Tombstones
             * @description Minimal Trip deletion markers preserving tombstone versions.
             */
            tombstones: components["schemas"]["TripTombstoneResponse"][];
            /**
             * Trip Budgets
             * @description Active TripBudgetStates ordered by id (populated when protocol_version >= 2).
             */
            trip_budgets?: {
                [key: string]: unknown;
            }[] | null;
            /**
             * Trip Lodging Tombstones
             * @description Minimal TripLodging tombstones (populated when protocol_version >= 3).
             */
            trip_lodging_tombstones?: components["schemas"]["TripTombstoneResponse"][] | null;
            /**
             * Trip Lodgings
             * @description Active normalized TripLodgings ordered by id (protocol_version >= 3).
             */
            trip_lodgings?: {
                [key: string]: unknown;
            }[] | null;
            /**
             * Trip Plans
             * @description Active TripPlans ordered by id (populated when protocol_version >= 2).
             */
            trip_plans?: {
                [key: string]: unknown;
            }[] | null;
            /**
             * Wishlist Item Tombstones
             * @description Minimal TripWishlistItem tombstones (populated when protocol_version >= 2).
             */
            wishlist_item_tombstones?: components["schemas"]["TripTombstoneResponse"][] | null;
            /**
             * Wishlist Items
             * @description Active TripWishlistItems ordered by id (protocol_version >= 2).
             */
            wishlist_items?: {
                [key: string]: unknown;
            }[] | null;
        };
        /**
         * SyncTripCommandPayload
         * @description Strict command payload for trip.create / trip.update / trip.delete (extra='forbid').
         */
        SyncTripCommandPayload: {
            /**
             * Base Currency
             * @description Optional uppercase ISO-4217 currency code from iso4217-subset/v1.
             */
            base_currency?: string | null;
            /**
             * Destination Summary
             * @description Trimmed Unicode destination summary label.
             */
            destination_summary?: string | null;
            /**
             * End At Utc
             * @description Optional timezone-aware UTC end boundary instant.
             */
            end_at_utc?: string | null;
            /**
             * End Timezone
             * @description Optional canonical IANA end timezone.
             */
            end_timezone?: string | null;
            /**
             * Expected Travelers
             * @description Optional Solo budget traveler estimate (1..20).
             */
            expected_travelers?: number | null;
            /**
             * Notes
             * @description Optional Unicode trip notes.
             */
            notes?: string | null;
            /**
             * Start At Utc
             * @description Optional timezone-aware UTC start boundary instant.
             */
            start_at_utc?: string | null;
            /**
             * Start Timezone
             * @description Optional canonical IANA start timezone.
             */
            start_timezone?: string | null;
            /**
             * Title
             * @description Trimmed Unicode trip title.
             */
            title?: string | null;
        };
        /**
         * TransportSwitchPreviewResponse
         * @description Non-mutating Phase-1 Live Transport Switch preview response.
         */
        TransportSwitchPreviewResponse: {
            /** Blocking Reason Codes */
            blocking_reason_codes: string[];
            /** Can Apply */
            can_apply: boolean;
            /** Combined Ripple Eligible */
            combined_ripple_eligible: boolean;
            /** Cost Delta Vs Planned Minor Str */
            cost_delta_vs_planned_minor_str?: string | null;
            /** Cost Delta Vs Realtime Quote Minor Str */
            cost_delta_vs_realtime_quote_minor_str?: string | null;
            /** Diagnostics */
            diagnostics: {
                [key: string]: unknown;
            }[];
            /** Duration Delta Minutes */
            duration_delta_minutes?: number | null;
            /**
             * Expires At Utc
             * Format: date-time
             */
            expires_at_utc: string;
            /** From Item Id */
            from_item_id: string;
            /** New Cost Trip Minor Str */
            new_cost_trip_minor_str?: string | null;
            /** New Duration Minutes */
            new_duration_minutes?: number | null;
            /** New Mode */
            new_mode: string;
            /** Operation */
            operation: string;
            /** Plan Id */
            plan_id: string;
            /** Planned Cost Trip Minor Str */
            planned_cost_trip_minor_str?: string | null;
            /** Planned Duration Minutes */
            planned_duration_minutes?: number | null;
            /** Planned Mode */
            planned_mode: string;
            /** Preview Input Hash */
            preview_input_hash: string;
            /** Preview Token */
            preview_token: string;
            /** Proposed Effects */
            proposed_effects: {
                [key: string]: unknown;
            }[];
            /** Realtime Quote Trip Minor Str */
            realtime_quote_trip_minor_str?: string | null;
            /** Requires Hard Booking Detach Confirmation */
            requires_hard_booking_detach_confirmation: boolean;
            /** Resulting Conflicts */
            resulting_conflicts: {
                [key: string]: unknown;
            };
            /** Rule Set Version */
            rule_set_version: string;
            /** Shifted Items */
            shifted_items: {
                [key: string]: unknown;
            }[];
            /** Source Revisions */
            source_revisions: {
                [key: string]: unknown;
            };
            /** To Item Id */
            to_item_id: string;
            /** Trip Currency */
            trip_currency: string;
            /** Trip Id */
            trip_id: string;
            /** Tzdb Version */
            tzdb_version: string;
            /** Unresolved Dst Item Ids */
            unresolved_dst_item_ids: string[];
        };
        /**
         * TripBookingsResponse
         * @description Normalized trip bookings (redacted confirmation refs only) and needs_review entries.
         */
        TripBookingsResponse: {
            /** Bookings */
            bookings: {
                [key: string]: unknown;
            }[];
            /** Needs Review */
            needs_review: {
                [key: string]: unknown;
            }[];
            /**
             * Plan Id
             * Format: uuid
             */
            plan_id: string;
            /** Plan Revision */
            plan_revision: number;
            /** Scope Id */
            scope_id: string;
            /**
             * Trip Id
             * Format: uuid
             */
            trip_id: string;
        };
        /**
         * TripBoundariesPreviewRequest
         * @description Strict boundary update proposal for POST /api/v1/trips/{trip_id}/boundaries/preview.
         */
        TripBoundariesPreviewRequest: {
            /**
             * End At Utc
             * @description Proposed timezone-aware UTC end boundary instant.
             */
            end_at_utc?: string | null;
            /**
             * End Timezone
             * @description Proposed canonical IANA end timezone.
             */
            end_timezone?: string | null;
            /**
             * Start At Utc
             * @description Proposed timezone-aware UTC start boundary instant.
             */
            start_at_utc?: string | null;
            /**
             * Start Timezone
             * @description Proposed canonical IANA start timezone.
             */
            start_timezone?: string | null;
        };
        /**
         * TripBoundariesPreviewResponse
         * @description Non-mutating authoritative boundary impact and HardBooking protection preview.
         */
        TripBoundariesPreviewResponse: {
            /** Affected Materialized Event Ids */
            affected_materialized_event_ids: string[];
            /** Blocking Reasons */
            blocking_reasons: string[];
            /** Can Apply */
            can_apply: boolean;
            current_boundaries: components["schemas"]["TripBoundarySnapshotResponse"];
            /**
             * Current Status
             * @enum {string}
             */
            current_status: "EXPLORING" | "PLANNING" | "ACTIVE" | "COMPLETED" | "CANCELLED" | "ARCHIVED";
            /**
             * Expires At Utc
             * Format: date-time
             */
            expires_at_utc: string;
            /**
             * Lifecycle Effect
             * @enum {string}
             */
            lifecycle_effect: "NONE" | "SCHEDULE_ACTIVE" | "SCHEDULE_COMPLETED" | "IMMEDIATE_CATCHUP_ACTIVE" | "IMMEDIATE_CATCHUP_COMPLETED";
            /** Out Of Range Hard Booking Ids */
            out_of_range_hard_booking_ids: string[];
            /** Out Of Range Schedule Item Ids */
            out_of_range_schedule_item_ids: string[];
            /** Plan Id */
            plan_id?: string | null;
            /** Plan Revision */
            plan_revision?: number | null;
            /** Preview Input Hash */
            preview_input_hash: string;
            /** Preview Token */
            preview_token: string;
            proposed_boundaries: components["schemas"]["TripBoundarySnapshotResponse"];
            /** Protected Hard Booking Ids */
            protected_hard_booking_ids: string[];
            /** Requires Hard Booking Confirmation */
            requires_hard_booking_confirmation: boolean;
            /** Requires Schedule Item Decision */
            requires_schedule_item_decision: boolean;
            /** Rule Set Version */
            rule_set_version: string;
            /**
             * Trip Id
             * Format: uuid
             */
            trip_id: string;
            /** Trip Version */
            trip_version: number;
        };
        /** TripBoundarySnapshotResponse */
        TripBoundarySnapshotResponse: {
            /** End At Utc */
            end_at_utc?: string | null;
            /** End Timezone */
            end_timezone?: string | null;
            /** Start At Utc */
            start_at_utc?: string | null;
            /** Start Timezone */
            start_timezone?: string | null;
        };
        /**
         * TripBudgetResponse
         * @description Three-View Trip Budget report preserving strict Baseline / Forecast / Actual separation.
         */
        TripBudgetResponse: {
            actual_spending: components["schemas"]["ActualSpendingResponse"];
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Currency Registry Version */
            currency_registry_version: string;
            current_forecast: components["schemas"]["CurrentForecastResponse"];
            /**
             * Id
             * Format: uuid
             */
            id: string;
            initial_target_baseline: components["schemas"]["InitialTargetBaselineResponse"];
            /** Scope Id */
            scope_id: string;
            /** Trip Currency */
            trip_currency: string;
            /**
             * Trip Id
             * Format: uuid
             */
            trip_id: string;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /** Version */
            version: number;
        };
        /**
         * TripCancelPreviewRequest
         * @description Strict empty body for POST /api/v1/trips/{trip_id}/cancel/preview.
         */
        TripCancelPreviewRequest: Record<string, never>;
        /**
         * TripCancelPreviewResponse
         * @description Non-mutating authoritative cancellation impact preview with signed preview token.
         */
        TripCancelPreviewResponse: {
            /** Active Booking Count */
            active_booking_count: number;
            /** Active Hard Booking Count */
            active_hard_booking_count: number;
            /** Active Hard Booking Ids */
            active_hard_booking_ids: string[];
            /** Active Hard Bookings */
            active_hard_bookings: components["schemas"]["CancelHardBookingSummaryResponse"][];
            /** Active Schedule Item Count */
            active_schedule_item_count: number;
            /** Can Apply */
            can_apply: boolean;
            /** Confirmed Bookings Total Minor */
            confirmed_bookings_total_minor: string;
            /**
             * Current Status
             * @enum {string}
             */
            current_status: "EXPLORING" | "PLANNING" | "ACTIVE" | "COMPLETED" | "CANCELLED" | "ARCHIVED";
            /**
             * Expires At Utc
             * Format: date-time
             */
            expires_at_utc: string;
            /** Pending Checklist Count */
            pending_checklist_count: number;
            /** Preview Input Hash */
            preview_input_hash: string;
            /** Preview Token */
            preview_token: string;
            /** Requires Hard Booking Acknowledgement */
            requires_hard_booking_acknowledgement: boolean;
            /** Rule Set Version */
            rule_set_version: string;
            /** Trip Currency */
            trip_currency: string;
            /**
             * Trip Id
             * Format: uuid
             */
            trip_id: string;
            /** Trip Version */
            trip_version: number;
            /** Warnings */
            warnings: string[];
        };
        /**
         * TripChecklistResponse
         * @description Active manual Solo Checklist items for an owned Trip.
         */
        TripChecklistResponse: {
            /** Items */
            items: {
                [key: string]: unknown;
            }[];
            /** Scope Id */
            scope_id: string;
            /**
             * Trip Id
             * Format: uuid
             */
            trip_id: string;
        };
        /**
         * TripConflictsResponse
         * @description Live B1 schedule conflict evaluation over current authoritative DB state.
         */
        TripConflictsResponse: {
            /** Diagnostics */
            diagnostics: {
                [key: string]: unknown;
            }[];
            /** Dismissed Warnings */
            dismissed_warnings: {
                [key: string]: unknown;
            }[];
            /** Ordered Item Ids */
            ordered_item_ids: string[];
            /**
             * Plan Id
             * Format: uuid
             */
            plan_id: string;
            /** Plan Revision */
            plan_revision: number;
            /** Red Errors */
            red_errors: {
                [key: string]: unknown;
            }[];
            /** Rule Set Version */
            rule_set_version: string;
            /** Source Revisions */
            source_revisions: {
                [key: string]: unknown;
            };
            /**
             * Trip Id
             * Format: uuid
             */
            trip_id: string;
            /** Tzdb Version */
            tzdb_version: string;
            /** Yellow Warnings */
            yellow_warnings: {
                [key: string]: unknown;
            }[];
        };
        /**
         * TripListResponse
         * @description Cursor-paginated list of caller-owned active Solo Trips.
         */
        TripListResponse: {
            /**
             * Has More
             * @description True when additional active trips remain after this page.
             */
            has_more: boolean;
            /**
             * Items
             * @description Caller-owned non-deleted Solo Trips ordered by updated_at DESC, id ASC.
             */
            items: components["schemas"]["TripResponse"][];
            /**
             * Next Cursor
             * @description Opaque pagination cursor for fetching the next page, if any.
             */
            next_cursor?: string | null;
        };
        /**
         * TripLodgingsResponse
         * @description Normalized active trip lodgings anchored to TripLegs.
         */
        TripLodgingsResponse: {
            /** Lodgings */
            lodgings: {
                [key: string]: unknown;
            }[];
            /**
             * Plan Id
             * Format: uuid
             */
            plan_id: string;
            /** Plan Revision */
            plan_revision: number;
            /** Scope Id */
            scope_id: string;
            /**
             * Trip Id
             * Format: uuid
             */
            trip_id: string;
        };
        /**
         * TripPlanResponse
         * @description Active Planning/Active TripPlan with legs, N-1 transits, boundaries, and Needs Review.
         */
        TripPlanResponse: {
            /** Bookings */
            bookings: {
                [key: string]: unknown;
            }[];
            /** Boundary Transits */
            boundary_transits: {
                [key: string]: unknown;
            }[];
            /**
             * Created At
             * Format: date-time
             */
            created_at: string;
            /** Day Budget Contexts */
            day_budget_contexts: unknown[][];
            /** Day Trips */
            day_trips: {
                [key: string]: unknown;
            }[];
            /** End Boundary */
            end_boundary?: {
                [key: string]: unknown;
            } | null;
            /** Expected Travelers */
            expected_travelers: number;
            /**
             * Id
             * Format: uuid
             */
            id: string;
            /** Inter Leg Transits */
            inter_leg_transits: {
                [key: string]: unknown;
            }[];
            /** Legs */
            legs: {
                [key: string]: unknown;
            }[];
            /** Materialized Events */
            materialized_events?: {
                [key: string]: unknown;
            }[];
            /** Needs Review */
            needs_review: {
                [key: string]: unknown;
            }[];
            /** Plan Revision */
            plan_revision: number;
            /** Plan Revision Id */
            plan_revision_id: string;
            /** Rule Set Version */
            rule_set_version: string;
            /** Schedule Items */
            schedule_items: {
                [key: string]: unknown;
            }[];
            /** Scope Id */
            scope_id: string;
            /** Source Candidate Route Id */
            source_candidate_route_id?: string | null;
            /** Start Boundary */
            start_boundary?: {
                [key: string]: unknown;
            } | null;
            /** Total Days */
            total_days: number;
            /**
             * Trip Id
             * Format: uuid
             */
            trip_id: string;
            /** Trip State */
            trip_state: string;
            /**
             * Updated At
             * Format: date-time
             */
            updated_at: string;
            /** Wishlist Place Ids */
            wishlist_place_ids: string[];
        };
        /**
         * TripResponse
         * @description Canonical Solo Trip DTO returned by read paths, sync commands, and snapshots.
         */
        TripResponse: {
            /** @description Canonical 7-key B1 TripWarningSettings (populated on v3 and Trip reads). */
            alert_settings?: components["schemas"]["TripWarningSettingsResponse"] | null;
            /**
             * Base Currency
             * @description ISO-4217 currency code from iso4217-subset/v1.
             */
            base_currency: string;
            /**
             * Created At
             * Format: date-time
             * @description UTC timestamp when the trip was created.
             */
            created_at: string;
            /**
             * Currency Registry Version
             * @description Active ISO-4217 currency registry version.
             */
            currency_registry_version: string;
            /**
             * Deleted At
             * @description UTC tombstone timestamp when soft-deleted; null for active trips.
             */
            deleted_at?: string | null;
            /**
             * Destination Summary
             * @description Trimmed Unicode destination summary.
             */
            destination_summary: string;
            /**
             * End At Utc
             * @description Optional UTC end boundary instant.
             */
            end_at_utc?: string | null;
            /**
             * End Timezone
             * @description Optional canonical IANA timezone for trip end.
             */
            end_timezone?: string | null;
            /**
             * Expected Travelers
             * @description Budget-estimation traveler count.
             */
            expected_travelers: number;
            /**
             * Id
             * Format: uuid
             * @description Immutable canonical Trip UUID.
             */
            id: string;
            /**
             * Mode
             * @description Trip collaboration mode ('SOLO' in R1.0).
             * @constant
             */
            mode: "SOLO";
            /**
             * Notes
             * @description Unicode trip notes.
             */
            notes: string;
            /**
             * Previous Status
             * @description Terminal status prior to ARCHIVED ('COMPLETED' or 'CANCELLED'; omitted on v1/v2).
             */
            previous_status?: ("COMPLETED" | "CANCELLED") | null;
            /**
             * Scope Id
             * @description Immutable scope identifier formatted as 'trip:<uuid>'.
             */
            scope_id: string;
            /**
             * Start At Utc
             * @description Optional UTC start boundary instant.
             */
            start_at_utc?: string | null;
            /**
             * Start Timezone
             * @description Optional canonical IANA timezone for trip start.
             */
            start_timezone?: string | null;
            /**
             * Status
             * @description Canonical Trip lifecycle state.
             * @enum {string}
             */
            status: "EXPLORING" | "PLANNING" | "ACTIVE" | "COMPLETED" | "CANCELLED" | "ARCHIVED";
            /**
             * Title
             * @description Trimmed Unicode trip title.
             */
            title: string;
            /**
             * Updated At
             * Format: date-time
             * @description UTC timestamp of the latest trip update.
             */
            updated_at: string;
            /**
             * Version
             * @description Monotonic optimistic concurrency version.
             */
            version: number;
        };
        /**
         * TripScheduleResponse
         * @description Normalized active schedule items and authoritative SourceRevisions.
         */
        TripScheduleResponse: {
            /** Items */
            items: {
                [key: string]: unknown;
            }[];
            /**
             * Plan Id
             * Format: uuid
             */
            plan_id: string;
            /** Plan Revision */
            plan_revision: number;
            /** Scope Id */
            scope_id: string;
            /** Source Revisions */
            source_revisions: {
                [key: string]: unknown;
            };
            /**
             * Trip Id
             * Format: uuid
             */
            trip_id: string;
            /** Trip State */
            trip_state: string;
        };
        /**
         * TripTodayResponse
         * @description Read-only Today projection with UTC-ordered items, leg context, and effective state.
         */
        TripTodayResponse: {
            /** Active Leg */
            active_leg?: {
                [key: string]: unknown;
            } | null;
            /** Device Timezone */
            device_timezone: string;
            /** Effective Trip State */
            effective_trip_state: string;
            /**
             * Evaluated At Utc
             * Format: date-time
             */
            evaluated_at_utc: string;
            /** Ordered Items */
            ordered_items: {
                [key: string]: unknown;
            }[];
            /** Plan Id */
            plan_id?: string | null;
            /** Scope Id */
            scope_id: string;
            /** Stored Trip State */
            stored_trip_state: string;
            /** Timezone Dividers */
            timezone_dividers: {
                [key: string]: unknown;
            }[];
            /**
             * Trip Id
             * Format: uuid
             */
            trip_id: string;
            /** Tzdb Version */
            tzdb_version: string;
        };
        /**
         * TripTombstoneResponse
         * @description Minimal deletion marker preserving tombstone version in consistent full snapshots.
         */
        TripTombstoneResponse: {
            /**
             * Deleted At
             * Format: date-time
             * @description UTC soft-delete timestamp.
             */
            deleted_at: string;
            /**
             * Id
             * Format: uuid
             * @description Deleted entity UUID.
             */
            id: string;
            /**
             * Scope Id
             * @description Canonical scope identifier.
             */
            scope_id: string;
            /**
             * Updated At
             * Format: date-time
             * @description UTC update timestamp.
             */
            updated_at: string;
            /**
             * Version
             * @description Tombstone entity version.
             */
            version: number;
        };
        /**
         * TripWarningSettingsResponse
         * @description Canonical 7-key TripWarningSettings DTO matching B1 execution rules.
         */
        TripWarningSettingsResponse: {
            /** Backtracking Enabled */
            backtracking_enabled: boolean;
            /** Continuous Density Enabled */
            continuous_density_enabled: boolean;
            /** Continuous Density Hours */
            continuous_density_hours: number;
            /** Long Travel Enabled */
            long_travel_enabled: boolean;
            /** Long Travel Minutes */
            long_travel_minutes: number;
            /** Missing Meal Enabled */
            missing_meal_enabled: boolean;
            /** Peak Overlap Enabled */
            peak_overlap_enabled: boolean;
        };
        /**
         * TripWishlistItemResponse
         * @description Trip Wishlist entry enriched with resolved Place, shared leg matches, and opening hours.
         */
        TripWishlistItemResponse: {
            /**
             * City Key
             * @description Canonical shared city key across repeated-city legs.
             */
            city_key: string;
            /**
             * Created At
             * Format: date-time
             * @description UTC creation timestamp.
             */
            created_at: string;
            /**
             * Effective Opening Hours
             * @description Resolved opening hours (override if set, else Place opening_hours).
             */
            effective_opening_hours?: {
                [key: string]: unknown;
            } | null;
            /**
             * Id
             * Format: uuid
             * @description Wishlist item UUID.
             */
            id: string;
            /**
             * Is Day Trip Expansion Match
             * @description True when included via expand_day_trip_cities=true.
             */
            is_day_trip_expansion_match: boolean;
            /**
             * Leg Assignments
             * @description Per-leg status mapping (leg_key -> UNSCHEDULED | SCHEDULED | SKIPPED).
             */
            leg_assignments: {
                [key: string]: "UNSCHEDULED" | "SCHEDULED" | "SKIPPED";
            };
            /**
             * Matching Leg Keys
             * @description All active TripPlan leg keys sharing this city or explicitly assigned.
             */
            matching_leg_keys: string[];
            /**
             * Notes
             * @description Trip-specific wishlist notes.
             */
            notes: string;
            /**
             * Opening Hours Overridden
             * @description True when a trip-specific opening hours override is active.
             */
            opening_hours_overridden: boolean;
            /**
             * Opening Hours Override
             * @description Optional trip-specific opening hours override (null inherits Place hours).
             */
            opening_hours_override?: {
                [key: string]: unknown;
            } | null;
            /** @description Resolved owned Place metadata and provenance. */
            place: components["schemas"]["StoredPlaceResponse"];
            /**
             * Place Id
             * Format: uuid
             * @description Linked owned Place UUID.
             */
            place_id: string;
            /**
             * Priority
             * @description MUST_GO or BACKUP.
             * @enum {string}
             */
            priority: "MUST_GO" | "BACKUP";
            /**
             * Trip Id
             * Format: uuid
             * @description Owning Trip UUID.
             */
            trip_id: string;
            /**
             * Updated At
             * Format: date-time
             * @description UTC last update timestamp.
             */
            updated_at: string;
            /**
             * Version
             * @description Optimistic concurrency version.
             */
            version: number;
        };
        /**
         * TripWishlistListResponse
         * @description Response envelope for GET /api/v1/trips/{trip_id}/wishlist.
         */
        TripWishlistListResponse: {
            /**
             * Applied City Key
             * @description Normalized city_key filter applied, if any.
             */
            applied_city_key?: string | null;
            /**
             * Applied Leg Key
             * @description Resolved TripLeg key filter applied, if any.
             */
            applied_leg_key?: string | null;
            /**
             * Applied Priority
             * @description Priority filter applied, if any.
             */
            applied_priority?: ("MUST_GO" | "BACKUP") | null;
            /**
             * Expand Day Trip Cities
             * @description Whether attached Day-Trip cities were included in filtering.
             */
            expand_day_trip_cities: boolean;
            /**
             * Items
             * @description Filtered active Trip Wishlist items ordered by priority and name.
             */
            items: components["schemas"]["TripWishlistItemResponse"][];
            /**
             * Trip Id
             * Format: uuid
             * @description Owning Trip UUID.
             */
            trip_id: string;
        };
        /**
         * UpdateAccountRequest
         * @description Strict optimistic-concurrency patch payload for PATCH /api/v1/account.
         */
        UpdateAccountRequest: {
            /**
             * Display Name
             * @description Updated trimmed Unicode display name.
             */
            display_name?: string | null;
            /**
             * Expected Version
             * @description Expected current account profile version for optimistic concurrency.
             */
            expected_version: number;
            /**
             * Home Timezone
             * @description Updated canonical IANA timezone identifier.
             */
            home_timezone?: string | null;
            /**
             * Preferred Currency
             * @description Updated ISO-4217 currency code from iso4217-subset/v1.
             */
            preferred_currency?: string | null;
            /**
             * Preferred Locale
             * @description Updated UI locale ('en' in R1).
             */
            preferred_locale?: string | null;
        };
        /** ValidationIssue */
        ValidationIssue: {
            /**
             * Code
             * @description Stable validation error classification code.
             */
            code: string;
            /**
             * Field
             * @description Dot-delimited location of the invalid field.
             */
            field: string;
            /**
             * Message
             * @description Sanitized validation message without rejected input values.
             */
            message: string;
        };
    };
    responses: never;
    parameters: never;
    requestBodies: never;
    headers: never;
    pathItems: never;
};
export type $defs = Record<string, never>;
export interface operations {
    getCurrentAccount: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AccountProfileResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session, inactive account, or scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or a required dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    updateCurrentAccount: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["UpdateAccountRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AccountProfileResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session, inactive account, or scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Version conflict with server_version and server_snapshot extensions. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid JSON or field validation error. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or a required dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    bootstrapAccount: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["BootstrapAccountRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["BootstrapAccountResponse"];
                };
            };
            /** @description New internal account and trusted session provisioned. */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["BootstrapAccountResponse"];
                };
            };
            /** @description Missing/invalid Bearer token, missing signed session claim, or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Insufficient scopes or non-ACTIVE account. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid JSON or request payload validation failure. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or a required dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    checkAccountSessionStatus: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SessionStatusResponse"];
                };
            };
            /** @description Invalid/untrusted token or expired > 180d (UNAUTHENTICATED), or revoked/unknown session/account (SESSION_REVOKED). */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or a required dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    listAccountSessions: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["AccountSessionListResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session, inactive account, or scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or a required dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    revokeAccountSession: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RevokeSessionResponse"];
                };
            };
            /** @description Unauthenticated or revoked caller session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session, inactive account, or scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Session does not exist or is not owned by the caller. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid session_id UUID path parameter. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or a required dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    revokeCurrentAccountSession: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RevokeSessionResponse"];
                };
            };
            /** @description Unauthenticated or already revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session, inactive account, or scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or a required dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    revokeAllAccountSessions: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RevokeAllSessionsResponse"];
                };
            };
            /** @description Unauthenticated or already revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session, inactive account, or scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or a required dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    getCurrentPrincipal: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CurrentPrincipalResponse"];
                };
            };
            /** @description Missing, malformed, expired, or invalid Bearer token. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or the identity provider is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    reverseGeocodePlace: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ReverseGeocodeRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ReverseGeocodeResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing places:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid JSON or WGS-84 coordinate bounds. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Per-account reverse geocoding rate limit exceeded. */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Upstream map provider unavailable or circuit breaker open. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    searchPlaces: {
        parameters: {
            query: {
                /** @description Optional ISO-2 country filter/bias code (e.g., VN, JP). */
                country_bias?: string | null;
                /** @description Optional preferred language tag (e.g., en, vi, ja). */
                language?: string | null;
                /** @description Maximum number of suggestions to return (1..10). */
                limit?: number;
                /** @description Optional proximity bias WGS-84 latitude (paired with near_lon). */
                near_lat?: number | null;
                /** @description Optional proximity bias WGS-84 longitude (paired with near_lat). */
                near_lon?: number | null;
                /** @description Unicode place search query (recommended client debounce >= 400ms). */
                q: string;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["PlaceSearchResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing places:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid search query or coordinate bias parameters. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Per-account map search rate limit exceeded. */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Upstream map provider unavailable or circuit breaker open. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    estimateTransitDuration: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["RoutingEstimateRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RoutingEstimateResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing places:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid JSON, coordinate bounds, or transport mode. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Per-account routing estimation rate limit exceeded. */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Upstream routing provider unavailable when allow_offline_fallback is false. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    pullSyncChanges: {
        parameters: {
            query?: {
                /** @description Composite '<commit_xid>:<control_seq>' entitlement control cursor. */
                control_cursor?: string;
                /** @description Composite '<commit_xid>:<change_seq>' (v1), 'v2:<xid>:<seq>' (v2), or 'v3:<xid>:<seq>' (v3). */
                cursor?: string;
                /** @description Maximum number of domain changes to return (1..200). */
                limit?: number;
                /** @description Client sync protocol version (1, 2, or 3). */
                protocol_version?: number;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SyncChangesResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session, inactive account, or scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Requested cursor expired or lower-version cursor used on v2/v3; snapshot required. */
            410: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid cursor, control_cursor, or limit query parameter. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unsupported protocol_version. */
            426: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or a required dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    executeSyncCommand: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ExecuteSyncCommandRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SyncCommandResponse"];
                };
            };
            /** @description New synced entity (Trip, CandidateRoute, Place, WishlistItem, ScheduleItem, Booking, TripLodging, or ChecklistItem) created atomically with sync log. */
            201: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SyncCommandResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session, revoked scope, or scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Target entity does not exist or is not owned by the caller. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Version conflict, idempotency mismatch, in-progress retry, or expired >120d op. */
            409: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid JSON or command payload validation failure. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unsupported sync_protocol_version. */
            426: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or a required dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    getSyncSnapshot: {
        parameters: {
            query?: {
                /** @description Client sync protocol version (1, 2, or 3). */
                protocol_version?: number;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["SyncSnapshotResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session, inactive account, or scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid query parameter. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unsupported protocol_version. */
            426: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or a required dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    listTrips: {
        parameters: {
            query?: {
                /** @description Opaque pagination cursor returned by a previous listTrips call. */
                cursor?: string | null;
                /** @description Maximum number of active trips to return (1..100). */
                limit?: number;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TripListResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session, inactive account, or scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid limit or cursor query parameter. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or a required dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    getTrip: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TripResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session, inactive account, or scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip does not exist, was deleted, or is not owned by caller. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid trip_id UUID path parameter. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or a required dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    getTripBookings: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TripBookingsResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip or finalized TripPlan was not found. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid trip_id UUID path parameter. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    previewTripBoundaries: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["TripBoundariesPreviewRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TripBoundariesPreviewResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session, inactive account, or scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip does not exist, was deleted, or is not owned by caller. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid boundary proposal or non-editable trip status. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or a required dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    getTripBudget: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TripBudgetResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip or TripBudgetState was not found. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid trip_id UUID path parameter. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    previewTripCancel: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody?: {
            content: {
                "application/json": components["schemas"]["TripCancelPreviewRequest"] | null;
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TripCancelPreviewResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session, inactive account, or scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip does not exist, was deleted, or is not owned by caller. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip status is not cancellable or request payload is invalid. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication is not configured or a required dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    listTripChecklist: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TripChecklistResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip was not found. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid trip_id UUID path parameter. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    getTripConflicts: {
        parameters: {
            query?: {
                device_timezone?: string;
            };
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TripConflictsResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip or finalized TripPlan was not found. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid trip_id or device_timezone. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    previewMaterializeTripDates: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["PreviewMaterializeDatesRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["MaterializationPreviewResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip or finalized TripPlan was not found. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid date/resolutions or trip not in PLANNING/ACTIVE. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    getTripLodgings: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TripLodgingsResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip or finalized TripPlan was not found. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid trip_id UUID path parameter. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    getTripPlan: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TripPlanResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip or finalized TripPlan was not found. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid trip_id UUID path parameter. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    listCandidateRoutes: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CandidateRouteListResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip does not exist, was deleted, or is not owned by caller. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid trip_id UUID path parameter. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    previewCandidateRouteStructureChange: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                route_id: string;
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["PreviewCandidateRouteStructureRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CandidateRouteImpactPreviewResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip or CandidateRoute was not found. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid command payload or trip is not in EXPLORING state. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    compareCandidateRoutes: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["CandidateRouteComparisonResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip does not exist, was deleted, or is not owned by caller. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid trip_id UUID path parameter. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    getTripSchedule: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TripScheduleResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip or finalized TripPlan was not found. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid trip_id UUID path parameter. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    previewDisruptionRecovery: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ExecutionPreviewRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["DisruptionRecoveryPreviewResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip or finalized TripPlan was not found. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid preview payload or trip not in PLANNING/ACTIVE. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    previewRippleShift: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ExecutionPreviewRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["RippleShiftPreviewResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip or finalized TripPlan was not found. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid preview payload or trip not in PLANNING/ACTIVE. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    previewTransportSwitch: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ExecutionPreviewRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TransportSwitchPreviewResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip or finalized TripPlan was not found. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid preview payload or trip not in PLANNING/ACTIVE. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    previewStructureChange: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["PreviewPlanStructureRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["StructureImpactPreviewResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip or finalized TripPlan was not found. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid/unsupported command or trip not in PLANNING/ACTIVE. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    getTripToday: {
        parameters: {
            query?: {
                device_timezone?: string;
            };
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TripTodayResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing trips:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip was not found. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid trip_id or device_timezone. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    listTripWishlist: {
        parameters: {
            query?: {
                /** @description Optional city name or normalized city slug filter. */
                city_key?: string | null;
                /** @description When true, also include wishlist places in attached Day-Trip cities. */
                expand_day_trip_cities?: boolean;
                /** @description Optional TripLeg UUID or leg_key filter (shared across same-city legs). */
                leg_id?: string | null;
                /** @description Optional priority filter: MUST_GO or BACKUP. */
                priority?: string | null;
            };
            header?: never;
            path: {
                trip_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TripWishlistListResponse"];
                };
            };
            /** @description Unauthenticated or revoked session. */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Unbootstrapped account/session or missing places:read scope. */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Trip does not exist or is not owned by the caller. */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Invalid trip_id UUID or query filter. */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
            /** @description Authentication or persistence dependency is unavailable. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
    getLiveness: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["LivenessResponse"];
                };
            };
        };
    };
    getReadiness: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ReadinessResponse"];
                };
            };
            /** @description Readiness checks are unwired or a required dependency failed. */
            503: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/problem+json": components["schemas"]["ProblemDetails"];
                };
            };
        };
    };
}
