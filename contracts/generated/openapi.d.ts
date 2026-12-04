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
