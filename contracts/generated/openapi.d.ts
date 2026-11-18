// GENERATED FILE — DO NOT EDIT MANUALLY.
// Source: contracts/openapi.json
// Regenerate via: pnpm --dir apps/mobile run generate:api
export type paths = {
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
             * Request Id
             * @description Server-generated request identifier.
             */
            request_id: string;
            /**
             * Status
             * @description HTTP status code for this occurrence.
             */
            status: number;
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
