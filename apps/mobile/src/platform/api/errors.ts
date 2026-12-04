import type { components } from "@contracts/generated/openapi";

export type ProblemDetailsDto = components["schemas"]["ProblemDetails"];
export type ValidationIssueDto = components["schemas"]["ValidationIssue"];
export type LivenessResponseDto = components["schemas"]["LivenessResponse"];
export type ReadinessResponseDto = components["schemas"]["ReadinessResponse"];
export type CurrentPrincipalResponseDto = components["schemas"]["CurrentPrincipalResponse"];

export type BootstrapAccountRequestDto = components["schemas"]["BootstrapAccountRequest"];
export type BootstrapAccountResponseDto = components["schemas"]["BootstrapAccountResponse"];
export type AccountProfileResponseDto = components["schemas"]["AccountProfileResponse"];
export type UpdateAccountRequestDto = components["schemas"]["UpdateAccountRequest"];
export type AccountSessionResponseDto = components["schemas"]["AccountSessionResponse"];
export type AccountSessionListResponseDto = components["schemas"]["AccountSessionListResponse"];
export type RevokeSessionResponseDto = components["schemas"]["RevokeSessionResponse"];
export type RevokeAllSessionsResponseDto = components["schemas"]["RevokeAllSessionsResponse"];
export type SessionStatusResponseDto = components["schemas"]["SessionStatusResponse"];

export type TripResponseDto = components["schemas"]["TripResponse"];
export type TripListResponseDto = components["schemas"]["TripListResponse"];
export type TripTombstoneResponseDto = components["schemas"]["TripTombstoneResponse"];
export type AuthorizedScopeResponseDto = components["schemas"]["AuthorizedScopeResponse"];
export type EntitlementEventResponseDto = components["schemas"]["EntitlementEventResponse"];
export type ExecuteSyncCommandRequestDto = components["schemas"]["ExecuteSyncCommandRequest"];
export type SyncTripCommandPayloadDto = components["schemas"]["SyncTripCommandPayload"];
export type SyncCommandResponseDto = components["schemas"]["SyncCommandResponse"];
export type SyncChangeResponseDto = components["schemas"]["SyncChangeResponse"];
export type SyncChangesResponseDto = components["schemas"]["SyncChangesResponse"];
export type SyncSnapshotResponseDto = components["schemas"]["SyncSnapshotResponse"];

export interface ApiProblemErrorOptions {
  readonly retryAfterSeconds?: number;
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isEntitlementEventPayload(value: unknown): value is EntitlementEventResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    typeof value.control_seq === "number" &&
    typeof value.control_cursor === "string" &&
    typeof value.scope_id === "string" &&
    typeof value.scope_version === "number" &&
    typeof value.key_epoch === "number" &&
    (value.status === "ACTIVE" || value.status === "REVOKED") &&
    typeof value.occurred_at === "string"
  );
}

export class ApiProblemError extends Error {
  readonly code: string;
  readonly status: number;
  readonly title: string;
  readonly detail: string;
  readonly requestId: string;
  readonly instance: string;
  readonly issues: readonly ValidationIssueDto[];

  // Allowlisted RFC 9457 TravelPartner extensions (plan v1.5 §4.3).
  readonly sessionRevoked?: boolean;
  readonly serverVersion?: number;
  readonly serverSnapshot?: Readonly<Record<string, unknown>>;
  readonly maxOfflineDays?: number;
  readonly minRetainedCursor?: string;
  readonly resyncRequired?: boolean;
  readonly entitlementEvents?: readonly EntitlementEventResponseDto[];
  readonly nextControlCursor?: string;
  readonly supportedVersions?: readonly number[];
  readonly retryAfterSeconds?: number;

  constructor(problem: ProblemDetailsDto, options?: ApiProblemErrorOptions) {
    super(`${problem.code} (${problem.status}): ${problem.detail}`);
    this.name = "ApiProblemError";
    this.code = problem.code;
    this.status = problem.status;
    this.title = problem.title;
    this.detail = problem.detail;
    this.requestId = problem.request_id;
    this.instance = problem.instance;
    this.issues = problem.errors ?? [];

    if (typeof problem.session_revoked === "boolean") {
      this.sessionRevoked = problem.session_revoked;
    }
    if (typeof problem.server_version === "number") {
      this.serverVersion = problem.server_version;
    }
    if (isPlainRecord(problem.server_snapshot)) {
      this.serverSnapshot = problem.server_snapshot;
    }
    if (typeof problem.max_offline_days === "number") {
      this.maxOfflineDays = problem.max_offline_days;
    }
    if (typeof problem.min_retained_cursor === "string") {
      this.minRetainedCursor = problem.min_retained_cursor;
    }
    if (typeof problem.resync_required === "boolean") {
      this.resyncRequired = problem.resync_required;
    }
    if (Array.isArray(problem.entitlement_events)) {
      const validated = problem.entitlement_events.filter(isEntitlementEventPayload);
      this.entitlementEvents = validated;
    }
    if (typeof problem.next_control_cursor === "string") {
      this.nextControlCursor = problem.next_control_cursor;
    }
    if (Array.isArray(problem.supported_versions)) {
      this.supportedVersions = problem.supported_versions.filter(
        (v): v is number => typeof v === "number" && Number.isInteger(v)
      );
    }
    if (
      typeof options?.retryAfterSeconds === "number" &&
      Number.isFinite(options.retryAfterSeconds) &&
      options.retryAfterSeconds >= 0
    ) {
      this.retryAfterSeconds = options.retryAfterSeconds;
    }
  }
}

export type TransportFailureKind = "NETWORK_OFFLINE" | "REQUEST_TIMEOUT" | "UNEXPECTED_RESPONSE";

export class ApiTransportError extends Error {
  readonly kind: TransportFailureKind;
  readonly status?: number;
  readonly requestId?: string;

  constructor(
    kind: TransportFailureKind,
    message: string,
    opts?: { status?: number; requestId?: string }
  ) {
    super(message);
    this.name = "ApiTransportError";
    this.kind = kind;
    this.status = opts?.status;
    this.requestId = opts?.requestId;
  }
}

export function isProblemDetailsPayload(value: unknown): value is ProblemDetailsDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    typeof value.type === "string" &&
    typeof value.title === "string" &&
    typeof value.status === "number" &&
    typeof value.detail === "string" &&
    typeof value.instance === "string" &&
    typeof value.code === "string" &&
    typeof value.request_id === "string"
  );
}

export function isLivenessPayload(value: unknown): value is LivenessResponseDto {
  return isPlainRecord(value) && value.status === "alive";
}

export function isReadinessPayload(value: unknown): value is ReadinessResponseDto {
  return isPlainRecord(value) && value.status === "ready";
}

export function isCurrentPrincipalPayload(value: unknown): value is CurrentPrincipalResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    typeof value.issuer === "string" &&
    value.issuer.trim().length > 0 &&
    typeof value.subject === "string" &&
    value.subject.trim().length > 0 &&
    Array.isArray(value.scopes) &&
    value.scopes.every((scope) => typeof scope === "string")
  );
}

export function isAccountProfilePayload(value: unknown): value is AccountProfileResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    typeof value.account_id === "string" &&
    typeof value.display_name === "string" &&
    typeof value.preferred_locale === "string" &&
    typeof value.preferred_currency === "string" &&
    typeof value.home_timezone === "string" &&
    (value.status === "ACTIVE" || value.status === "DELETION_PENDING" || value.status === "DELETED") &&
    typeof value.session_epoch === "number" &&
    typeof value.current_session_id === "string" &&
    typeof value.version === "number" &&
    typeof value.created_at === "string" &&
    typeof value.updated_at === "string"
  );
}

export function isBootstrapAccountPayload(value: unknown): value is BootstrapAccountResponseDto {
  return isAccountProfilePayload(value) && typeof (value as Record<string, unknown>).created === "boolean";
}

export function isSessionStatusPayload(value: unknown): value is SessionStatusResponseDto {
  return isPlainRecord(value) && value.session_status === "EXPIRED_NOT_REVOKED";
}

export function isAccountSessionPayload(value: unknown): value is AccountSessionResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    typeof value.id === "string" &&
    typeof value.device_id === "string" &&
    typeof value.device_label === "string" &&
    (value.status === "ACTIVE" || value.status === "REVOKED") &&
    typeof value.is_current === "boolean" &&
    typeof value.last_seen_at === "string" &&
    typeof value.created_at === "string"
  );
}

export function isAccountSessionListPayload(
  value: unknown
): value is AccountSessionListResponseDto {
  return (
    isPlainRecord(value) &&
    Array.isArray(value.sessions) &&
    value.sessions.every(isAccountSessionPayload)
  );
}

export function isRevokeSessionPayload(value: unknown): value is RevokeSessionResponseDto {
  return (
    isPlainRecord(value) &&
    typeof value.session_id === "string" &&
    value.status === "REVOKED" &&
    typeof value.revoked_at === "string"
  );
}

export function isRevokeAllSessionsPayload(
  value: unknown
): value is RevokeAllSessionsResponseDto {
  return (
    isPlainRecord(value) &&
    typeof value.session_epoch === "number" &&
    typeof value.revoked_before_utc === "string" &&
    typeof value.revoked_count === "number"
  );
}

export function isTripPayload(value: unknown): value is TripResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    typeof value.id === "string" &&
    typeof value.scope_id === "string" &&
    value.mode === "SOLO" &&
    typeof value.status === "string" &&
    typeof value.title === "string" &&
    typeof value.destination_summary === "string" &&
    typeof value.notes === "string" &&
    typeof value.base_currency === "string" &&
    typeof value.currency_registry_version === "string" &&
    typeof value.expected_travelers === "number" &&
    typeof value.version === "number" &&
    typeof value.created_at === "string" &&
    typeof value.updated_at === "string"
  );
}

export function isTripListPayload(value: unknown): value is TripListResponseDto {
  return (
    isPlainRecord(value) &&
    Array.isArray(value.items) &&
    value.items.every(isTripPayload) &&
    typeof value.has_more === "boolean"
  );
}

export function isSyncCommandPayload(value: unknown): value is SyncCommandResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    typeof value.operation_id === "string" &&
    typeof value.replayed === "boolean" &&
    typeof value.entity_id === "string" &&
    typeof value.scope_id === "string" &&
    typeof value.version === "number" &&
    typeof value.change_seq === "number" &&
    isTripPayload(value.server_trip) &&
    typeof value.applied_at === "string"
  );
}

export function isSyncChangePayload(value: unknown): value is SyncChangeResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    typeof value.change_seq === "number" &&
    typeof value.cursor === "string" &&
    typeof value.scope_id === "string" &&
    value.entity_type === "trip" &&
    typeof value.entity_id === "string" &&
    (value.change_type === "UPSERT" || value.change_type === "TOMBSTONE") &&
    typeof value.entity_version === "number" &&
    typeof value.origin_operation_id === "string" &&
    isPlainRecord(value.payload) &&
    typeof value.occurred_at === "string"
  );
}

export function isSyncChangesPayload(value: unknown): value is SyncChangesResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    typeof value.protocol_version === "number" &&
    Array.isArray(value.entitlement_events) &&
    value.entitlement_events.every(isEntitlementEventPayload) &&
    typeof value.next_control_cursor === "string" &&
    Array.isArray(value.changes) &&
    value.changes.every(isSyncChangePayload) &&
    typeof value.next_cursor === "string" &&
    typeof value.has_more === "boolean" &&
    typeof value.server_time === "string"
  );
}

function isAuthorizedScopePayload(value: unknown): value is AuthorizedScopeResponseDto {
  return (
    isPlainRecord(value) &&
    typeof value.scope_id === "string" &&
    typeof value.scope_version === "number" &&
    typeof value.key_epoch === "number"
  );
}

function isTripTombstonePayload(value: unknown): value is TripTombstoneResponseDto {
  return (
    isPlainRecord(value) &&
    typeof value.id === "string" &&
    typeof value.scope_id === "string" &&
    typeof value.version === "number" &&
    typeof value.deleted_at === "string" &&
    typeof value.updated_at === "string"
  );
}

export function isSyncSnapshotPayload(value: unknown): value is SyncSnapshotResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    typeof value.protocol_version === "number" &&
    typeof value.snapshot_cursor === "string" &&
    typeof value.latest_control_cursor === "string" &&
    Array.isArray(value.authorized_scopes) &&
    value.authorized_scopes.every(isAuthorizedScopePayload) &&
    Array.isArray(value.items) &&
    value.items.every(isTripPayload) &&
    Array.isArray(value.tombstones) &&
    value.tombstones.every(isTripTombstonePayload) &&
    typeof value.checksum_sha256 === "string" &&
    typeof value.generated_at === "string"
  );
}

function parseRetryAfterSeconds(response: Response | undefined): number | undefined {
  const raw = response?.headers.get("retry-after");
  if (!raw) {
    return undefined;
  }
  const trimmed = raw.trim();
  if (/^\d+$/.test(trimmed)) {
    return Number.parseInt(trimmed, 10);
  }
  return undefined;
}

export function mapErrorResponseToApiError(
  errorBody: unknown,
  response: Response | undefined
): ApiProblemError | ApiTransportError {
  if (isProblemDetailsPayload(errorBody)) {
    return new ApiProblemError(errorBody, {
      retryAfterSeconds: parseRetryAfterSeconds(response),
    });
  }
  const requestId = response?.headers.get("x-request-id") ?? undefined;
  return new ApiTransportError(
    "UNEXPECTED_RESPONSE",
    response
      ? `Backend returned HTTP ${response.status} without a valid RFC 9457 Problem Details payload.`
      : "Backend returned an unreadable error response.",
    {
      status: response?.status,
      requestId,
    }
  );
}
