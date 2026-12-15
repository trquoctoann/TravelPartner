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
export type SyncEntityType =
  | "trip"
  | "candidate_route"
  | "trip_plan"
  | "trip_budget"
  | "place"
  | "wishlist_item"
  | "booking"
  | "schedule_item"
  | "trip_lodging"
  | "checklist_item";
export type AffectedEntityAckResponseDto = Omit<
  components["schemas"]["AffectedEntityAckResponse"],
  "entity_type"
> & {
  entity_type: SyncEntityType;
};
export type ExecuteSyncCommandRequestDto = components["schemas"]["ExecuteSyncCommandRequest"];
export type SyncCommandPayloadDto = components["schemas"]["SyncCommandPayload"];
export type SyncTripCommandPayloadDto = components["schemas"]["SyncTripCommandPayload"];
export type SyncCommandResponseDto = Omit<
  components["schemas"]["SyncCommandResponse"],
  "entity_type" | "affected_entities"
> & {
  entity_type?: SyncEntityType | null;
  affected_entities?: AffectedEntityAckResponseDto[];
};
export type SyncChangeResponseDto = Omit<
  components["schemas"]["SyncChangeResponse"],
  "entity_type"
> & {
  entity_type: SyncEntityType;
};
export type SyncChangesResponseDto = Omit<
  components["schemas"]["SyncChangesResponse"],
  "changes"
> & {
  changes: SyncChangeResponseDto[];
};
export type SyncSnapshotResponseDto = components["schemas"]["SyncSnapshotResponse"];
export type CandidateRouteImpactPreviewResponseDto =
  components["schemas"]["CandidateRouteImpactPreviewResponse"];
export type StructureImpactPreviewResponseDto =
  components["schemas"]["StructureImpactPreviewResponse"];
export type MaterializationPreviewResponseDto =
  components["schemas"]["MaterializationPreviewResponse"];
export type PreviewCandidateRouteStructureRequestDto =
  components["schemas"]["PreviewCandidateRouteStructureRequest"];
export type PreviewPlanStructureRequestDto =
  components["schemas"]["PreviewPlanStructureRequest"];
export type PreviewMaterializeDatesRequestDto =
  components["schemas"]["PreviewMaterializeDatesRequest"];
export type PlaceCandidateResponseDto = components["schemas"]["PlaceCandidateResponse"];
export type DuplicateCandidateResponseDto = components["schemas"]["DuplicateCandidateResponse"];
export type PlaceSearchItemResponseDto = components["schemas"]["PlaceSearchItemResponse"];
export type PlaceSearchResponseDto = components["schemas"]["PlaceSearchResponse"];
export type ReverseGeocodeRequestDto = components["schemas"]["ReverseGeocodeRequest"];
export type ReverseGeocodeResponseDto = components["schemas"]["ReverseGeocodeResponse"];
export type RoutingEstimateRequestDto = components["schemas"]["RoutingEstimateRequest"];
export type RouteDurationEstimateResponseDto =
  components["schemas"]["RouteDurationEstimateResponse"];
export type RoutingEstimateResponseDto = components["schemas"]["RoutingEstimateResponse"];
export type TripWarningSettingsResponseDto =
  components["schemas"]["TripWarningSettingsResponse"];
export type TripScheduleResponseDto = components["schemas"]["TripScheduleResponse"];
export type TripBookingsResponseDto = components["schemas"]["TripBookingsResponse"];
export type TripLodgingsResponseDto = components["schemas"]["TripLodgingsResponse"];
export type TripChecklistResponseDto = components["schemas"]["TripChecklistResponse"];
export type TripConflictsResponseDto = components["schemas"]["TripConflictsResponse"];
export type TripTodayResponseDto = components["schemas"]["TripTodayResponse"];
export type ExecutionPreviewRequestDto = components["schemas"]["ExecutionPreviewRequest"];
export type RippleShiftPreviewResponseDto = components["schemas"]["RippleShiftPreviewResponse"];
export type DisruptionRecoveryPreviewResponseDto =
  components["schemas"]["DisruptionRecoveryPreviewResponse"];
export type TransportSwitchPreviewResponseDto =
  components["schemas"]["TransportSwitchPreviewResponse"];
export type TripCancelPreviewResponseDto = components["schemas"]["TripCancelPreviewResponse"];
export type TripBoundariesPreviewRequestDto = components["schemas"]["TripBoundariesPreviewRequest"];
export type TripBoundariesPreviewResponseDto =
  components["schemas"]["TripBoundariesPreviewResponse"];

export interface ServerBundleDto {
  readonly trip?: TripResponseDto | null;
  readonly candidate_route?: Record<string, unknown> | null;
  readonly trip_plan?: Record<string, unknown> | null;
  readonly trip_budget?: Record<string, unknown> | null;
  readonly bookings?: readonly Record<string, unknown>[] | null;
  readonly schedule_items?: readonly Record<string, unknown>[] | null;
  readonly trip_lodgings?: readonly Record<string, unknown>[] | null;
  readonly checklist_items?: readonly Record<string, unknown>[] | null;
  readonly wishlist_items?: readonly Record<string, unknown>[] | null;
}

const VALID_SYNC_ENTITY_TYPES: ReadonlySet<string> = new Set<SyncEntityType>([
  "trip",
  "candidate_route",
  "trip_plan",
  "trip_budget",
  "place",
  "wishlist_item",
  "booking",
  "schedule_item",
  "trip_lodging",
  "checklist_item",
]);

export function isSyncEntityType(value: unknown): value is SyncEntityType {
  return typeof value === "string" && VALID_SYNC_ENTITY_TYPES.has(value);
}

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
  readonly ruleSetVersion?: string;
  readonly currentPlanRevision?: number;
  readonly currentRouteRevision?: number;
  readonly conflictEntityType?: SyncEntityType | string;
  readonly conflictEntityId?: string;
  readonly serverBundle?: ServerBundleDto;
  readonly impactPreview?: Readonly<Record<string, unknown>>;
  readonly blockingReasons?: readonly string[];
  readonly requiredDecisions?: readonly string[];
  readonly duplicateCandidates?: readonly Readonly<Record<string, unknown>>[];
  readonly providerStatus?: string;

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
    } else if (
      typeof problem.retry_after_seconds === "number" &&
      Number.isFinite(problem.retry_after_seconds) &&
      problem.retry_after_seconds >= 0
    ) {
      this.retryAfterSeconds = problem.retry_after_seconds;
    }
    if (typeof problem.rule_set_version === "string") {
      this.ruleSetVersion = problem.rule_set_version;
    }
    if (typeof problem.current_plan_revision === "number") {
      this.currentPlanRevision = problem.current_plan_revision;
    }
    if (typeof problem.current_route_revision === "number") {
      this.currentRouteRevision = problem.current_route_revision;
    }
    if (typeof problem.conflict_entity_type === "string") {
      this.conflictEntityType = problem.conflict_entity_type;
    }
    if (typeof problem.conflict_entity_id === "string") {
      this.conflictEntityId = problem.conflict_entity_id;
    }
    if (isPlainRecord(problem.server_bundle)) {
      this.serverBundle = problem.server_bundle as ServerBundleDto;
    }
    if (isPlainRecord(problem.impact_preview)) {
      this.impactPreview = problem.impact_preview;
    }
    if (Array.isArray(problem.blocking_reasons)) {
      this.blockingReasons = problem.blocking_reasons.filter(
        (v): v is string => typeof v === "string"
      );
    }
    if (Array.isArray(problem.required_decisions)) {
      this.requiredDecisions = problem.required_decisions.filter(
        (v): v is string => typeof v === "string"
      );
    }
    if (Array.isArray(problem.duplicate_candidates)) {
      this.duplicateCandidates = problem.duplicate_candidates.filter(isPlainRecord);
    }
    if (typeof problem.provider_status === "string") {
      this.providerStatus = problem.provider_status;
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

export function isAffectedEntityAckPayload(
  value: unknown
): value is AffectedEntityAckResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    isSyncEntityType(value.entity_type) &&
    typeof value.entity_id === "string" &&
    typeof value.scope_id === "string" &&
    typeof value.committed_version === "number" &&
    typeof value.change_seq === "number" &&
    (value.deleted_at === undefined ||
      value.deleted_at === null ||
      typeof value.deleted_at === "string") &&
    isPlainRecord(value.snapshot)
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
    (value.deleted_at === undefined ||
      value.deleted_at === null ||
      typeof value.deleted_at === "string") &&
    (value.entity_type === undefined ||
      value.entity_type === null ||
      isSyncEntityType(value.entity_type)) &&
    (value.affected_entities === undefined ||
      value.affected_entities === null ||
      (Array.isArray(value.affected_entities) &&
        value.affected_entities.every(isAffectedEntityAckPayload))) &&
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
    isSyncEntityType(value.entity_type) &&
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

function isOptionalRecordArray(value: unknown): boolean {
  return (
    value === undefined ||
    value === null ||
    (Array.isArray(value) && value.every((item) => isPlainRecord(item)))
  );
}

function isOptionalTombstoneArray(value: unknown): boolean {
  return (
    value === undefined ||
    value === null ||
    (Array.isArray(value) && value.every(isTripTombstonePayload))
  );
}

export function isSyncSnapshotPayload(value: unknown): value is SyncSnapshotResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  const protocolVersion = value.protocol_version;
  if (typeof protocolVersion !== "number" || !Number.isInteger(protocolVersion)) {
    return false;
  }
  const baseValid =
    typeof value.snapshot_cursor === "string" &&
    typeof value.latest_control_cursor === "string" &&
    Array.isArray(value.authorized_scopes) &&
    value.authorized_scopes.every(isAuthorizedScopePayload) &&
    Array.isArray(value.items) &&
    value.items.every(isTripPayload) &&
    Array.isArray(value.tombstones) &&
    value.tombstones.every(isTripTombstonePayload) &&
    isOptionalRecordArray(value.candidate_routes) &&
    isOptionalTombstoneArray(value.candidate_route_tombstones) &&
    isOptionalRecordArray(value.trip_plans) &&
    isOptionalRecordArray(value.trip_budgets) &&
    isOptionalRecordArray(value.places) &&
    isOptionalRecordArray(value.wishlist_items) &&
    isOptionalTombstoneArray(value.wishlist_item_tombstones) &&
    isOptionalRecordArray(value.bookings) &&
    isOptionalTombstoneArray(value.booking_tombstones) &&
    isOptionalRecordArray(value.schedule_items) &&
    isOptionalTombstoneArray(value.schedule_item_tombstones) &&
    isOptionalRecordArray(value.trip_lodgings) &&
    isOptionalTombstoneArray(value.trip_lodging_tombstones) &&
    isOptionalRecordArray(value.checklist_items) &&
    isOptionalTombstoneArray(value.checklist_item_tombstones) &&
    typeof value.checksum_sha256 === "string" &&
    typeof value.generated_at === "string";

  if (!baseValid) {
    return false;
  }
  if (protocolVersion >= 3) {
    return (
      Array.isArray(value.candidate_routes) &&
      Array.isArray(value.candidate_route_tombstones) &&
      Array.isArray(value.trip_plans) &&
      Array.isArray(value.trip_budgets) &&
      Array.isArray(value.places) &&
      Array.isArray(value.wishlist_items) &&
      Array.isArray(value.wishlist_item_tombstones) &&
      Array.isArray(value.bookings) &&
      Array.isArray(value.booking_tombstones) &&
      Array.isArray(value.schedule_items) &&
      Array.isArray(value.schedule_item_tombstones) &&
      Array.isArray(value.trip_lodgings) &&
      Array.isArray(value.trip_lodging_tombstones) &&
      Array.isArray(value.checklist_items) &&
      Array.isArray(value.checklist_item_tombstones)
    );
  }
  return true;
}

export function isPlaceSearchPayload(value: unknown): value is PlaceSearchResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    Array.isArray(value.items) &&
    typeof value.provider_status === "string" &&
    typeof value.attribution_text === "string" &&
    typeof value.cache_hit === "boolean" &&
    typeof value.manual_fallback_available === "boolean"
  );
}

export function isReverseGeocodePayload(value: unknown): value is ReverseGeocodeResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    Array.isArray(value.duplicate_matches) &&
    typeof value.provider_status === "string" &&
    typeof value.attribution_text === "string" &&
    typeof value.cache_hit === "boolean" &&
    typeof value.manual_fallback_available === "boolean"
  );
}

export function isRoutingEstimatePayload(value: unknown): value is RoutingEstimateResponseDto {
  if (!isPlainRecord(value) || !isPlainRecord(value.estimate)) {
    return false;
  }
  return (
    typeof value.provider_status === "string" &&
    typeof value.cache_hit === "boolean" &&
    typeof value.estimate.distance_km === "number" &&
    typeof value.estimate.duration_minutes === "number" &&
    typeof value.estimate.source_type === "string" &&
    typeof value.estimate.attribution_text === "string"
  );
}

export function isCandidateRouteImpactPreviewPayload(
  value: unknown
): value is CandidateRouteImpactPreviewResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    typeof value.command_type === "string" &&
    typeof value.route_id === "string" &&
    typeof value.base_route_revision === "number" &&
    typeof value.rule_set_version === "string" &&
    typeof value.preview_input_hash === "string" &&
    typeof value.preview_token === "string" &&
    Array.isArray(value.blocking_reasons) &&
    typeof value.can_proceed_with_decisions === "boolean"
  );
}

export function isStructureImpactPreviewPayload(
  value: unknown
): value is StructureImpactPreviewResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    typeof value.command_type === "string" &&
    typeof value.plan_id === "string" &&
    typeof value.base_plan_revision === "number" &&
    typeof value.rule_set_version === "string" &&
    typeof value.preview_input_hash === "string" &&
    typeof value.preview_token === "string" &&
    Array.isArray(value.blocking_reasons) &&
    typeof value.can_proceed_with_decisions === "boolean"
  );
}

export function isMaterializationPreviewPayload(
  value: unknown
): value is MaterializationPreviewResponseDto {
  if (!isPlainRecord(value)) {
    return false;
  }
  return (
    typeof value.plan_id === "string" &&
    typeof value.base_plan_revision === "number" &&
    typeof value.rule_set_version === "string" &&
    typeof value.preview_input_hash === "string" &&
    typeof value.preview_token === "string" &&
    typeof value.can_apply_directly === "boolean" &&
    Array.isArray(value.items)
  );
}

export function isTripSchedulePayload(value: unknown): value is TripScheduleResponseDto {
  return (
    isPlainRecord(value) &&
    typeof value.trip_id === "string" &&
    typeof value.plan_id === "string" &&
    typeof value.scope_id === "string" &&
    typeof value.trip_state === "string" &&
    typeof value.plan_revision === "number" &&
    Array.isArray(value.items) &&
    isPlainRecord(value.source_revisions)
  );
}

export function isTripBookingsPayload(value: unknown): value is TripBookingsResponseDto {
  return (
    isPlainRecord(value) &&
    typeof value.trip_id === "string" &&
    typeof value.plan_id === "string" &&
    typeof value.scope_id === "string" &&
    typeof value.plan_revision === "number" &&
    Array.isArray(value.bookings) &&
    Array.isArray(value.needs_review)
  );
}

export function isTripLodgingsPayload(value: unknown): value is TripLodgingsResponseDto {
  return (
    isPlainRecord(value) &&
    typeof value.trip_id === "string" &&
    typeof value.plan_id === "string" &&
    typeof value.scope_id === "string" &&
    typeof value.plan_revision === "number" &&
    Array.isArray(value.lodgings)
  );
}

export function isTripChecklistPayload(value: unknown): value is TripChecklistResponseDto {
  return (
    isPlainRecord(value) &&
    typeof value.trip_id === "string" &&
    typeof value.scope_id === "string" &&
    Array.isArray(value.items)
  );
}

export function isTripConflictsPayload(value: unknown): value is TripConflictsResponseDto {
  return (
    isPlainRecord(value) &&
    typeof value.trip_id === "string" &&
    typeof value.plan_id === "string" &&
    typeof value.plan_revision === "number" &&
    typeof value.rule_set_version === "string" &&
    typeof value.tzdb_version === "string" &&
    Array.isArray(value.ordered_item_ids) &&
    Array.isArray(value.red_errors) &&
    Array.isArray(value.yellow_warnings) &&
    Array.isArray(value.dismissed_warnings) &&
    Array.isArray(value.diagnostics) &&
    isPlainRecord(value.source_revisions)
  );
}

export function isTripTodayPayload(value: unknown): value is TripTodayResponseDto {
  return (
    isPlainRecord(value) &&
    typeof value.trip_id === "string" &&
    typeof value.scope_id === "string" &&
    typeof value.stored_trip_state === "string" &&
    typeof value.effective_trip_state === "string" &&
    typeof value.evaluated_at_utc === "string" &&
    typeof value.device_timezone === "string" &&
    typeof value.tzdb_version === "string" &&
    Array.isArray(value.ordered_items) &&
    Array.isArray(value.timezone_dividers)
  );
}

export function isRippleShiftPreviewPayload(
  value: unknown
): value is RippleShiftPreviewResponseDto {
  return (
    isPlainRecord(value) &&
    typeof value.trip_id === "string" &&
    typeof value.plan_id === "string" &&
    typeof value.operation === "string" &&
    typeof value.rule_set_version === "string" &&
    typeof value.tzdb_version === "string" &&
    typeof value.preview_input_hash === "string" &&
    typeof value.preview_token === "string" &&
    typeof value.expires_at_utc === "string" &&
    typeof value.can_apply === "boolean" &&
    typeof value.is_noop === "boolean" &&
    Array.isArray(value.blocking_reason_codes) &&
    Array.isArray(value.shifted_items) &&
    Array.isArray(value.proposed_effects) &&
    isPlainRecord(value.source_revisions) &&
    isPlainRecord(value.resulting_conflicts)
  );
}

export function isDisruptionRecoveryPreviewPayload(
  value: unknown
): value is DisruptionRecoveryPreviewResponseDto {
  return (
    isPlainRecord(value) &&
    typeof value.trip_id === "string" &&
    typeof value.plan_id === "string" &&
    typeof value.operation === "string" &&
    typeof value.trigger === "string" &&
    typeof value.rule_set_version === "string" &&
    typeof value.tzdb_version === "string" &&
    typeof value.preview_input_hash === "string" &&
    typeof value.preview_token === "string" &&
    typeof value.expires_at_utc === "string" &&
    typeof value.can_apply === "boolean" &&
    Array.isArray(value.blocking_reason_codes) &&
    Array.isArray(value.suggestions) &&
    Array.isArray(value.backup_rankings) &&
    Array.isArray(value.proposed_effects) &&
    isPlainRecord(value.source_revisions) &&
    isPlainRecord(value.resulting_conflicts)
  );
}

export function isTransportSwitchPreviewPayload(
  value: unknown
): value is TransportSwitchPreviewResponseDto {
  return (
    isPlainRecord(value) &&
    typeof value.trip_id === "string" &&
    typeof value.plan_id === "string" &&
    typeof value.operation === "string" &&
    typeof value.rule_set_version === "string" &&
    typeof value.tzdb_version === "string" &&
    typeof value.preview_input_hash === "string" &&
    typeof value.preview_token === "string" &&
    typeof value.expires_at_utc === "string" &&
    typeof value.can_apply === "boolean" &&
    typeof value.requires_hard_booking_detach_confirmation === "boolean" &&
    Array.isArray(value.blocking_reason_codes) &&
    Array.isArray(value.shifted_items) &&
    Array.isArray(value.proposed_effects) &&
    isPlainRecord(value.source_revisions) &&
    isPlainRecord(value.resulting_conflicts)
  );
}

export function isTripCancelPreviewPayload(value: unknown): value is TripCancelPreviewResponseDto {
  return (
    isPlainRecord(value) &&
    typeof value.trip_id === "string" &&
    typeof value.trip_version === "number" &&
    typeof value.current_status === "string" &&
    typeof value.rule_set_version === "string" &&
    typeof value.preview_input_hash === "string" &&
    typeof value.preview_token === "string" &&
    typeof value.expires_at_utc === "string" &&
    typeof value.can_apply === "boolean" &&
    typeof value.requires_hard_booking_acknowledgement === "boolean" &&
    Array.isArray(value.active_hard_booking_ids)
  );
}

export function isTripBoundariesPreviewPayload(
  value: unknown
): value is TripBoundariesPreviewResponseDto {
  return (
    isPlainRecord(value) &&
    typeof value.trip_id === "string" &&
    typeof value.trip_version === "number" &&
    typeof value.current_status === "string" &&
    typeof value.rule_set_version === "string" &&
    typeof value.preview_input_hash === "string" &&
    typeof value.preview_token === "string" &&
    typeof value.expires_at_utc === "string" &&
    typeof value.can_apply === "boolean" &&
    typeof value.requires_hard_booking_confirmation === "boolean" &&
    typeof value.requires_schedule_item_decision === "boolean" &&
    Array.isArray(value.blocking_reasons)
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
