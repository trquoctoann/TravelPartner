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
    "/api/v1/sync/changes": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Pull commit-safe incremental sync changes and entitlement events
         * @description Executes inside REPEATABLE READ READ ONLY using pg_snapshot_xmin so reversed concurrent commits are never skipped. Returns 410 SYNC_CURSOR_EXPIRED with attached entitlement_events when cursor falls behind server retention.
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
         * Execute or replay an idempotent Solo Trip sync command
         * @description Single authoritative write path for R1.0 Solo Trip mutations (`trip.create`, `trip.update`, `trip.delete`). Enforces signed session checks, active ownership, 180-day UNIQUE(actor_id, operation_id) idempotency, 120-day offline age cutoff, optimistic base_version concurrency, and atomic domain/change-feed/audit commits.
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
         * Fetch consistent full resync snapshot with JCS SHA-256 checksum
         * @description Executes inside REPEATABLE READ READ ONLY anchored strictly below pg_snapshot_xmin, returning authorized scopes, active Solo Trips, minimal tombstones, and a canonical RFC 8785 JCS SHA-256 checksum.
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
         * @description Strict authoritative write command envelope for POST /api/v1/sync/commands.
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
             * @description Authoritative R1.0 Solo Trip command type.
             * @enum {string}
             */
            command_type: "trip.create" | "trip.update" | "trip.delete";
            /**
             * Device Id
             * @description Non-security client installation identifier recorded for audit metadata.
             */
            device_id: string;
            /**
             * Entity Id
             * Format: uuid
             * @description Client-generated UUIDv4 (on create) or existing Trip UUID.
             */
            entity_id: string;
            /**
             * Operation Id
             * @description Client-generated unique operation ID scoped by (actor_id, operation_id).
             */
            operation_id: string;
            /** @description Strict command-specific payload (empty object for trip.delete). */
            payload?: components["schemas"]["SyncTripCommandPayload"];
            /**
             * Sync Protocol Version
             * @description Client sync protocol version (1 in R1.0).
             */
            sync_protocol_version: number;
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
         * ProblemDetails
         * @description RFC 9457 Problem Details envelope with TravelPartner extensions.
         */
        ProblemDetails: {
            /**
             * Code
             * @description Stable machine-readable TravelPartner error code.
             */
            code: string;
            /**
             * Detail
             * @description Safe, redacted explanation specific to this occurrence.
             */
            detail: string;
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
             * Request Id
             * @description Server-generated request identifier.
             */
            request_id: string;
            /**
             * Resync Required
             * @description True when the client must run a full snapshot resync.
             */
            resync_required?: boolean | null;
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
             * @description Composite '<commit_xid>:<change_seq>' cursor.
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
             * @constant
             */
            entity_type: "trip";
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
         * SyncCommandResponse
         * @description Authoritative ACK returned by POST /api/v1/sync/commands.
         */
        SyncCommandResponse: {
            /**
             * Applied At
             * Format: date-time
             * @description UTC server timestamp when the command committed.
             */
            applied_at: string;
            /**
             * Change Seq
             * @description Committed sync_changes identity sequence number.
             */
            change_seq: number;
            /**
             * Deleted At
             * @description Tombstone timestamp if soft-deleted; null otherwise.
             */
            deleted_at?: string | null;
            /**
             * Entity Id
             * Format: uuid
             * @description Affected Trip UUID.
             */
            entity_id: string;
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
            /** @description Authoritative server Trip representation. */
            server_trip: components["schemas"]["TripResponse"];
            /**
             * Version
             * @description Confirmed Trip version for this operation.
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
             * Protocol Version
             * @description Active sync protocol version.
             */
            protocol_version: number;
            /**
             * Snapshot Cursor
             * @description Safe xid8:seq anchor cursor for incremental catch-up.
             */
            snapshot_cursor: string;
            /**
             * Tombstones
             * @description Minimal deletion markers preserving tombstone versions.
             */
            tombstones: components["schemas"]["TripTombstoneResponse"][];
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
         * TripResponse
         * @description Canonical Solo Trip DTO returned by read paths and sync commands.
         */
        TripResponse: {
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
             * @description Deleted Trip UUID.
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
    pullSyncChanges: {
        parameters: {
            query?: {
                /** @description Composite '<commit_xid>:<control_seq>' entitlement control cursor. */
                control_cursor?: string;
                /** @description Composite '<commit_xid>:<change_seq>' domain cursor. */
                cursor?: string;
                /** @description Maximum number of domain changes to return (1..200). */
                limit?: number;
                /** @description Client sync protocol version. */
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
            /** @description Requested cursor expired below server compaction watermark; snapshot required. */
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
            /** @description New Solo Trip created atomically with membership and sync log. */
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
            /** @description Target trip does not exist or is not owned by the caller. */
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
                /** @description Client sync protocol version. */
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
