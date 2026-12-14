/**
 * Pure TypeScript, Hermes-safe two-phase Preview -> Apply execution transforms (R1.2-B1).
 *
 * Byte-for-byte mirror of Python `execution_transforms.py`:
 * - `previewRippleShiftTs` / `applyRippleShiftTs` (`BR-06.4`, `AC-06.1`)
 * - `previewDisruptionRecoveryTs` / `applyDisruptionRecoveryTs` (`BR-04.13`, `BR-06.8`, `EC-06.3`, `EC-06.5`)
 * - `previewTransportSwitchTs` / `applyTransportSwitchTs` (`BR-06.5`, `EC-06.4`, `EC-04.6`, `AC-06.2`)
 */

import { type ExactMinorUnits } from "../route";
import {
  formatUtcIsoTs,
  probeLocalTimeTs,
  resolveLocalTimeTs,
  utcMsToLocalWallPartsTs,
} from "../time";
import {
  type ExecutionDiagnosticDto,
  type ResolvedExecutionItemTs,
  type ScheduleConflictEvaluationDto,
  type ScheduleConflictFindingDto,
  evaluateScheduleConflictsTs,
  makeConflictFindingTs,
  resolveExecutionItemTs,
} from "./conflicts";
import {
  type BackupAnchorSource,
  type BackupCandidateDto,
  type BookingSnapshotDto,
  type DisruptionItemActionKind,
  type DisruptionTrigger,
  type DomainEffectKind,
  EXECUTION_RULE_SET_VERSION,
  ExecutionDomainErrorTs,
  type ExecutionOperationKind,
  type ExecutionScheduleContextDto,
  type ExecutionScheduleItemDto,
  type FxRateSnapshotWireDto,
  type GeoPointDto,
  type LegExecutionContextDto,
  type LocalTimeResolutionChoiceDto,
  MAX_RIPPLE_DELTA_MINUTES,
  type PlaceAvailabilityDto,
  type RippleItemActionKind,
  SELF_DRIVE_MODES,
  type SourceRevisionsDto,
  type TransportMode,
  type TravelEstimateDto,
  VALID_AMBIGUOUS_POLICIES,
  VALID_DISRUPTION_ACTIONS,
  VALID_DISRUPTION_TRIGGERS,
  VALID_NONEXISTENT_POLICIES,
  VALID_RIPPLE_ACTIONS,
  VALID_TRANSPORT_MODES,
  cmpStr,
  cmpStrArray,
  convertMinorToTripCurrencyTs,
  hashCanonicalPayloadTs,
  haversineDistanceMetersTs,
  parseExactMinorBigIntTs,
  parseIsoDateStrictTs,
  parseLocalTimeStrictTs,
  parseUtcStrictTs,
  requireEnumTs,
  requireNonEmptyIdTs,
  requireStrictBoolTs,
  requireStrictIntTs,
  serializeContextCanonicalTs,
  serializeFxSnapshotCanonicalTs,
  validateExecutionContextTs,
  validateGeoPointTs,
} from "./types";

export interface ProposedDomainEffectDto {
  readonly effect_type: DomainEffectKind;
  readonly target_id: string;
  readonly reason_code: string;
  readonly details: Readonly<Record<string, unknown>>;
}

export interface ShiftedItemDeltaDto {
  readonly item_id: string;
  readonly original_local_date: string | null;
  readonly original_local_time: string | null;
  readonly new_local_date: string | null;
  readonly new_local_time: string | null;
  readonly original_duration_minutes: number;
  readonly new_duration_minutes: number;
  readonly action_applied: string;
}

export interface ExecutionApplyResultDto {
  readonly updated_context: ExecutionScheduleContextDto;
  readonly preview_input_hash: string;
  readonly rule_set_version: string;
  readonly operation: ExecutionOperationKind;
  readonly proposed_effects: readonly ProposedDomainEffectDto[];
  readonly resulting_conflicts: ScheduleConflictEvaluationDto;
}

function sortDict(obj: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const k of Object.keys(obj).sort()) {
    out[k] = obj[k];
  }
  return out;
}

function sortEffectsTs(effects: ProposedDomainEffectDto[]): ProposedDomainEffectDto[] {
  return [...effects].sort(
    (a, b) =>
      cmpStr(a.effect_type, b.effect_type) ||
      cmpStr(a.target_id, b.target_id) ||
      cmpStr(a.reason_code, b.reason_code)
  );
}

function sortDiagsTs(diags: ExecutionDiagnosticDto[]): ExecutionDiagnosticDto[] {
  return [...diags].sort(
    (a, b) =>
      cmpStr(a.code, b.code) ||
      cmpStrArray(a.affected_item_ids, b.affected_item_ids) ||
      cmpStr(a.detail_key, b.detail_key)
  );
}

function serializeDstResolutionsTs(
  resolutions?: Readonly<Record<string, LocalTimeResolutionChoiceDto>>
): Record<string, { ambiguous_policy: string; nonexistent_policy: string }> {
  const out: Record<string, { ambiguous_policy: string; nonexistent_policy: string }> = {};
  for (const itemId of Object.keys(resolutions ?? {}).sort()) {
    requireNonEmptyIdTs(itemId, "dst_resolutions.key");
    const c = resolutions![itemId]!;
    const amb = requireEnumTs(
      c.ambiguous_policy ?? "REJECT",
      VALID_AMBIGUOUS_POLICIES,
      "ambiguous_policy"
    );
    const nonex = requireEnumTs(
      c.nonexistent_policy ?? "REJECT",
      VALID_NONEXISTENT_POLICIES,
      "nonexistent_policy"
    );
    out[itemId] = { ambiguous_policy: amb, nonexistent_policy: nonex };
  }
  return out;
}

function addMinutesToWallClock(
  localDateIso: string,
  localTimeIso: string,
  deltaMinutes: number
): { readonly dateIso: string; readonly timeIso: string } {
  const [y, m, d] = localDateIso.split("-").map(Number);
  const t = parseLocalTimeStrictTs(localTimeIso, "local_time");
  const shiftedMs = Date.UTC(y!, m! - 1, d!, t.hour, t.minute, t.second) + deltaMinutes * 60_000;
  const dt = new Date(shiftedMs);
  const pad2 = (n: number) => String(n).padStart(2, "0");
  const pad4 = (n: number) => String(n).padStart(4, "0");
  return {
    dateIso: `${pad4(dt.getUTCFullYear())}-${pad2(dt.getUTCMonth() + 1)}-${pad2(dt.getUTCDate())}`,
    timeIso: `${pad2(dt.getUTCHours())}:${pad2(dt.getUTCMinutes())}:${pad2(dt.getUTCSeconds())}`,
  };
}

function shiftFixedLocalItemTs(params: {
  readonly item: ExecutionScheduleItemDto;
  readonly deltaMinutes: number;
  readonly newDurationMinutes: number;
  readonly dstChoice: LocalTimeResolutionChoiceDto;
  readonly tzdbVersion: string;
}): {
  readonly updatedItem: ExecutionScheduleItemDto | null;
  readonly overflowFinding: ScheduleConflictFindingDto | null;
  readonly dstError: string | null;
} {
  const { item, deltaMinutes, newDurationMinutes, dstChoice, tzdbVersion } = params;
  if (!item.local_date || !item.local_time) {
    throw new ExecutionDomainErrorTs(
      "INVALID_TIME_VALUE",
      `FIXED_LOCAL item ${item.item_id} missing local date/time.`
    );
  }
  const origDate = parseIsoDateStrictTs(item.local_date, "item.local_date");
  const origTime = parseLocalTimeStrictTs(item.local_time, "item.local_time");
  const origCand = resolveLocalTimeTs(origDate, origTime.canonical, item.iana_timezone, {
    ambiguous_policy: item.ambiguous_policy ?? "REJECT",
    nonexistent_policy: item.nonexistent_policy ?? "REJECT",
  });
  const origEndLocal = utcMsToLocalWallPartsTs(
    origCand.utc_ms + item.duration_minutes * 60_000,
    item.iana_timezone
  );
  const origEndedSameDay = origEndLocal.local_date === origCand.local_date;

  const target = addMinutesToWallClock(origDate, origTime.canonical, deltaMinutes);
  const probe = probeLocalTimeTs(target.dateIso, target.timeIso, item.iana_timezone);

  let resolved;
  let effAmbig = item.ambiguous_policy ?? "REJECT";
  let effNonex = item.nonexistent_policy ?? "REJECT";

  if (probe.status === "AMBIGUOUS_LOCAL_TIME") {
    const pol = dstChoice.ambiguous_policy ?? "REJECT";
    if (pol === "REJECT") {
      return { updatedItem: null, overflowFinding: null, dstError: "AMBIGUOUS_LOCAL_TIME" };
    }
    resolved = resolveLocalTimeTs(target.dateIso, target.timeIso, item.iana_timezone, {
      ambiguous_policy: pol,
    });
    effAmbig = pol;
  } else if (probe.status === "NONEXISTENT_LOCAL_TIME") {
    const pol = dstChoice.nonexistent_policy ?? "REJECT";
    if (pol === "REJECT") {
      return { updatedItem: null, overflowFinding: null, dstError: "NONEXISTENT_LOCAL_TIME" };
    }
    resolved = resolveLocalTimeTs(target.dateIso, target.timeIso, item.iana_timezone, {
      nonexistent_policy: pol,
    });
    effNonex = pol;
  } else {
    resolved = probe.candidates[0]!;
  }

  const shiftedEndMs = resolved.utc_ms + newDurationMinutes * 60_000;
  const shiftedEndLocal = utcMsToLocalWallPartsTs(shiftedEndMs, item.iana_timezone);
  let overflowFinding: ScheduleConflictFindingDto | null = null;
  if (
    origEndedSameDay &&
    (resolved.local_date !== origDate || shiftedEndLocal.local_date !== origDate)
  ) {
    overflowFinding = makeConflictFindingTs({
      code: "DAY_BOUNDARY_OVERFLOW",
      severity: "RED",
      affected_item_ids: [item.item_id],
      scope_key: `overflow:${item.item_id}:${origDate}`,
      material_inputs: {
        new_end_local_date: shiftedEndLocal.local_date,
        new_local_date: resolved.local_date,
        new_start_utc: formatUtcIsoTs(resolved.utc_ms),
        original_local_date: origDate,
      },
      details: {
        new_end_local_date: shiftedEndLocal.local_date,
        new_local_date: resolved.local_date,
        original_local_date: origDate,
      },
    });
  }

  return {
    updatedItem: {
      ...item,
      local_date: resolved.local_date,
      local_time: resolved.local_time,
      duration_minutes: newDurationMinutes,
      ambiguous_policy: effAmbig,
      nonexistent_policy: effNonex,
      fold: resolved.fold,
      offset_at_confirmation_seconds: resolved.offset_seconds,
      tzdb_version: tzdbVersion,
    },
    overflowFinding,
    dstError: null,
  };
}

function shiftRelativeDayItemTs(
  item: ExecutionScheduleItemDto,
  deltaMinutes: number,
  newDurationMinutes: number
): {
  readonly updatedItem: ExecutionScheduleItemDto | null;
  readonly overflowFinding: ScheduleConflictFindingDto | null;
  readonly unrepresentableStart: boolean;
} {
  if (!item.local_time) {
    throw new ExecutionDomainErrorTs(
      "RELATIVE_DAY_UNMATERIALIZED",
      `RELATIVE_DAY item ${item.item_id} has no local_time to shift.`
    );
  }
  const origT = parseLocalTimeStrictTs(item.local_time, "item.local_time");
  const origStartSec = origT.hour * 3600 + origT.minute * 60 + origT.second;
  const origEndSec = origStartSec + item.duration_minutes * 60;
  const origEndedSameDay = origEndSec <= 86400;
  const newStartSec = origStartSec + deltaMinutes * 60;
  const newEndSec = newStartSec + newDurationMinutes * 60;
  const newStartMin = origT.hour * 60 + origT.minute + deltaMinutes;
  const newEndMin = newStartMin + newDurationMinutes;
  const unrepresentableStart = newStartSec < 0 || newStartSec >= 86400;
  const newlyIntroducedEndOverflow = origEndedSameDay && newEndSec > 86400;

  let overflowFinding: ScheduleConflictFindingDto | null = null;
  if (unrepresentableStart || newlyIntroducedEndOverflow) {
    overflowFinding = makeConflictFindingTs({
      code: "DAY_BOUNDARY_OVERFLOW",
      severity: "RED",
      affected_item_ids: [item.item_id],
      scope_key: `overflow_rel:${item.item_id}:${item.day_index}`,
      material_inputs: {
        day_index: item.day_index,
        new_end_minute: newEndMin,
        new_start_minute: newStartMin,
        requested_delta_minutes: deltaMinutes,
        unrepresentable_relative_start: unrepresentableStart,
      },
      details: {
        day_index: item.day_index,
        new_end_minute: newEndMin,
        new_start_minute: newStartMin,
        requested_delta_minutes: deltaMinutes,
        unrepresentable_relative_start: unrepresentableStart,
      },
    });
  }
  if (unrepresentableStart) {
    return { updatedItem: null, overflowFinding, unrepresentableStart: true };
  }
  const hh = Math.floor(newStartSec / 3600);
  const rem = newStartSec % 3600;
  const mm = Math.floor(rem / 60);
  const ss = rem % 60;
  return {
    updatedItem: {
      ...item,
      local_time: `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}`,
      duration_minutes: newDurationMinutes,
    },
    overflowFinding,
    unrepresentableStart: false,
  };
}

function isProtectedItemTs(item: ExecutionScheduleItemDto): boolean {
  return (
    item.fixity === "PINNED" ||
    item.fixity === "HARD_BOOKING" ||
    item.time_basis === "FIXED_INSTANT" ||
    (item.execution_status ?? "PLANNED") === "DONE"
  );
}

function canonicalSourceRevisionsTs(rev: SourceRevisionsDto): Record<string, unknown> {
  const sortNumRec = (rec: Readonly<Record<string, number>>) => {
    const out: Record<string, number> = {};
    for (const k of Object.keys(rec).sort()) out[k] = rec[k]!;
    return out;
  };
  return {
    availability_revision: rev.availability_revision,
    booking_revisions: sortNumRec(rev.booking_revisions),
    item_revisions: sortNumRec(rev.item_revisions),
    plan_revision: rev.plan_revision,
    settings_revision: rev.settings_revision,
    travel_estimates_revision: rev.travel_estimates_revision,
    trip_version: rev.trip_version,
  };
}

function validatePreviewEnvelopeTs(params: {
  readonly expectedOperation: ExecutionOperationKind;
  readonly context: ExecutionScheduleContextDto;
  readonly previewOperation: ExecutionOperationKind;
  readonly previewRuleSetVersion: string;
  readonly previewTripId: string;
  readonly previewPlanId: string;
  readonly previewSourceRevisions: SourceRevisionsDto;
  readonly previewInputHash: string;
  readonly freshInputHash: string;
}): void {
  if (params.previewRuleSetVersion !== EXECUTION_RULE_SET_VERSION) {
    throw new ExecutionDomainErrorTs(
      "INVALID_RULE_SET_VERSION",
      `Unsupported rule_set_version: ${params.previewRuleSetVersion}`
    );
  }
  if (
    params.previewOperation !== params.expectedOperation ||
    params.previewTripId !== params.context.trip_id ||
    params.previewPlanId !== params.context.plan_id
  ) {
    throw new ExecutionDomainErrorTs(
      "PREVIEW_SCOPE_MISMATCH",
      "Preview does not match operation, trip_id, or plan_id."
    );
  }
  const prevRevHash = hashCanonicalPayloadTs(
    canonicalSourceRevisionsTs(params.previewSourceRevisions)
  );
  const currRevHash = hashCanonicalPayloadTs(
    canonicalSourceRevisionsTs(params.context.source_revisions)
  );
  if (prevRevHash !== currRevHash) {
    throw new ExecutionDomainErrorTs(
      "STALE_PREVIEW_REVISION",
      "Source revisions changed since preview was generated."
    );
  }
  if (params.freshInputHash !== params.previewInputHash) {
    throw new ExecutionDomainErrorTs(
      "PREVIEW_HASH_MISMATCH",
      "Canonical preview_input_hash does not match current inputs."
    );
  }
}

// ---------------------------------------------------------------------------
// 1. Ripple Shift (`BR-06.4`, `AC-06.1`)
// ---------------------------------------------------------------------------

export interface RippleItemDecisionDto {
  readonly action: RippleItemActionKind;
  readonly new_duration_minutes?: number | null;
  readonly return_to_backup?: boolean;
}

export interface RippleShiftDecisionsDto {
  readonly item_actions: Readonly<Record<string, RippleItemDecisionDto>>;
}

export interface RippleShiftRequestDto {
  readonly anchor_item_id: string;
  readonly delta_minutes: number;
  readonly scope_leg_id: string;
  readonly scope_day_index: number;
  readonly scope_day_trip_id?: string | null;
  readonly cutoff_utc?: string | null;
  readonly dst_resolutions?: Readonly<Record<string, LocalTimeResolutionChoiceDto>>;
  readonly decisions?: RippleShiftDecisionsDto | null;
}

export interface RippleShiftPreviewDto {
  readonly operation: ExecutionOperationKind;
  readonly rule_set_version: string;
  readonly tzdb_version: string;
  readonly trip_id: string;
  readonly plan_id: string;
  readonly source_revisions: SourceRevisionsDto;
  readonly preview_input_hash: string;
  readonly is_noop: boolean;
  readonly can_apply: boolean;
  readonly blocking_reason_codes: readonly string[];
  readonly shifted_items: readonly ShiftedItemDeltaDto[];
  readonly protected_item_ids: readonly string[];
  readonly unresolved_dst_item_ids: readonly string[];
  readonly resulting_conflicts: ScheduleConflictEvaluationDto;
  readonly proposed_effects: readonly ProposedDomainEffectDto[];
  readonly diagnostics: readonly ExecutionDiagnosticDto[];
}

function validateRippleDecisionTs(dec: RippleItemDecisionDto): {
  readonly action: RippleItemActionKind;
  readonly new_duration_minutes: number | null;
  readonly return_to_backup: boolean;
} {
  const action = requireEnumTs<RippleItemActionKind>(
    dec.action,
    VALID_RIPPLE_ACTIONS,
    "RippleItemDecision.action"
  );
  const ret = requireStrictBoolTs(
    dec.return_to_backup ?? true,
    "INVALID_DECISION",
    "return_to_backup"
  );
  const newDur = dec.new_duration_minutes ?? null;
  if (action === "SHORTEN") {
    if (newDur === null) {
      throw new ExecutionDomainErrorTs("INVALID_DECISION", "SHORTEN requires new_duration_minutes.");
    }
    if (requireStrictIntTs(newDur, "INVALID_DECISION", "new_duration_minutes") <= 0) {
      throw new ExecutionDomainErrorTs("INVALID_DECISION", "SHORTEN duration must be > 0.");
    }
  } else if (newDur !== null) {
    throw new ExecutionDomainErrorTs(
      "INVALID_DECISION",
      "new_duration_minutes is only valid for SHORTEN."
    );
  }
  return { action, new_duration_minutes: newDur, return_to_backup: ret };
}

function computeRippleStateTs(
  context: ExecutionScheduleContextDto,
  request: RippleShiftRequestDto
): { readonly preview: RippleShiftPreviewDto; readonly proposedContext: ExecutionScheduleContextDto } {
  const { tzdb_version: tzdbVersion, warning_settings: settings } =
    validateExecutionContextTs(context);

  requireNonEmptyIdTs(request.anchor_item_id, "request.anchor_item_id");
  requireNonEmptyIdTs(request.scope_leg_id, "request.scope_leg_id");
  const delta = requireStrictIntTs(request.delta_minutes, "INVALID_RIPPLE_DELTA", "delta_minutes");
  if (Math.abs(delta) > MAX_RIPPLE_DELTA_MINUTES) {
    throw new ExecutionDomainErrorTs(
      "INVALID_RIPPLE_DELTA",
      `delta_minutes must be within [-${MAX_RIPPLE_DELTA_MINUTES}, ${MAX_RIPPLE_DELTA_MINUTES}].`
    );
  }
  const scopeDay = requireStrictIntTs(
    request.scope_day_index,
    "INVALID_TIME_VALUE",
    "scope_day_index"
  );
  const cutoffParsed =
    request.cutoff_utc !== undefined && request.cutoff_utc !== null
      ? parseUtcStrictTs(request.cutoff_utc, "cutoff_utc")
      : null;

  const legById = new Map(context.legs.map((lg) => [lg.leg_id, lg]));
  const scopeLeg = legById.get(request.scope_leg_id);
  if (!scopeLeg || scopeDay < scopeLeg.start_day || scopeDay > scopeLeg.end_day) {
    throw new ExecutionDomainErrorTs(
      "CROSS_SCOPE_REFERENCE",
      `Scope (${request.scope_leg_id}, day ${scopeDay}) is outside trip legs.`
    );
  }
  const scopeDayTripId = request.scope_day_trip_id ?? null;
  if (
    scopeDayTripId !== null &&
    !(scopeLeg.day_trip_ids ?? []).includes(scopeDayTripId)
  ) {
    throw new ExecutionDomainErrorTs(
      "CROSS_SCOPE_REFERENCE",
      `scope_day_trip_id=${scopeDayTripId} does not belong to leg ${scopeLeg.leg_id}.`
    );
  }

  const itemById = new Map(context.items.map((it) => [it.item_id, it]));
  const anchor = itemById.get(request.anchor_item_id);
  if (!anchor) {
    throw new ExecutionDomainErrorTs(
      "CROSS_SCOPE_REFERENCE",
      `Unknown anchor_item_id: ${request.anchor_item_id}.`
    );
  }
  if (
    anchor.leg_id !== request.scope_leg_id ||
    anchor.day_index !== scopeDay ||
    (scopeDayTripId !== null && (anchor.day_trip_id ?? null) !== scopeDayTripId)
  ) {
    throw new ExecutionDomainErrorTs(
      "CROSS_SCOPE_REFERENCE",
      `Anchor item ${anchor.item_id} is outside requested Ripple scope.`
    );
  }

  const bookingById = new Map((context.bookings ?? []).map((bk) => [bk.booking_id, bk]));
  const resolvedById = new Map<string, ResolvedExecutionItemTs>(
    context.items.map((it) => [it.item_id, resolveExecutionItemTs(it, bookingById)])
  );
  const anchorRes = resolvedById.get(anchor.item_id)!;
  if (anchor.time_basis === "RELATIVE_DAY" && anchorRes.local_start_minute === null) {
    throw new ExecutionDomainErrorTs(
      "RELATIVE_DAY_UNMATERIALIZED",
      `Anchor RELATIVE_DAY item ${anchor.item_id} has no local_time.`
    );
  }

  const dstMap = request.dst_resolutions ?? {};
  const rawActions = request.decisions?.item_actions ?? {};
  const normalizedActions: Record<string, ReturnType<typeof validateRippleDecisionTs>> = {};
  for (const k of Object.keys(rawActions).sort()) {
    normalizedActions[k] = validateRippleDecisionTs(rawActions[k]!);
  }

  const inScope = (it: ExecutionScheduleItemDto): boolean =>
    it.leg_id === request.scope_leg_id &&
    it.day_index === scopeDay &&
    (scopeDayTripId === null || (it.day_trip_id ?? null) === scopeDayTripId);

  const afterOrAtAnchor = (res: ResolvedExecutionItemTs): boolean => {
    if (anchorRes.start_utc_ms !== null && res.start_utc_ms !== null) {
      return res.start_utc_ms >= anchorRes.start_utc_ms;
    }
    if (anchorRes.local_start_second !== null && res.local_start_second !== null) {
      return res.local_start_second >= anchorRes.local_start_second;
    }
    return false;
  };

  const eligibleIds = new Set<string>();
  const protectedIds: string[] = [];
  for (const it of context.items) {
    if (!inScope(it)) continue;
    const res = resolvedById.get(it.item_id)!;
    const isPast =
      cutoffParsed !== null && res.start_utc_ms !== null && res.start_utc_ms < cutoffParsed.utc_ms;
    if (isProtectedItemTs(it) || isPast) {
      protectedIds.push(it.item_id);
      continue;
    }
    const ss = it.schedule_status ?? "SCHEDULED";
    const es = it.execution_status ?? "PLANNED";
    if (
      (ss === "SCHEDULED" || ss === "NEEDS_REVIEW") &&
      es === "PLANNED" &&
      it.fixity === "FLEXIBLE" &&
      it.time_basis !== "FIXED_INSTANT" &&
      afterOrAtAnchor(res)
    ) {
      eligibleIds.add(it.item_id);
    }
  }

  for (const [actItemId, dec] of Object.entries(normalizedActions)) {
    const target = itemById.get(actItemId);
    if (!target) {
      throw new ExecutionDomainErrorTs(
        "INVALID_DECISION",
        `Decision targets unknown item_id: ${actItemId}.`
      );
    }
    if (!inScope(target)) {
      throw new ExecutionDomainErrorTs(
        "CROSS_SCOPE_REFERENCE",
        `Decision targets out-of-scope item: ${actItemId}.`
      );
    }
    if (isProtectedItemTs(target) || !eligibleIds.has(actItemId)) {
      throw new ExecutionDomainErrorTs(
        "PROTECTED_ITEM_MUTATION_FORBIDDEN",
        `Cannot apply Ripple decision to protected or ineligible item: ${actItemId}.`
      );
    }
    if (
      dec.action === "SHORTEN" &&
      (dec.new_duration_minutes === null || dec.new_duration_minutes >= target.duration_minutes)
    ) {
      throw new ExecutionDomainErrorTs(
        "INVALID_DECISION",
        `SHORTEN duration for ${actItemId} must be < ${target.duration_minutes}.`
      );
    }
  }

  const canonicalRequest = {
    anchor_item_id: request.anchor_item_id,
    cutoff_utc: cutoffParsed ? cutoffParsed.utc_iso : null,
    decisions: { item_actions: normalizedActions },
    delta_minutes: delta,
    dst_resolutions: serializeDstResolutionsTs(dstMap),
    scope_day_index: scopeDay,
    scope_day_trip_id: request.scope_day_trip_id ?? null,
    scope_leg_id: request.scope_leg_id,
  };
  const previewHash = hashCanonicalPayloadTs({
    context: serializeContextCanonicalTs(context, settings, tzdbVersion),
    operation: "RIPPLE_SHIFT",
    request: canonicalRequest,
    rule_set_version: EXECUTION_RULE_SET_VERSION,
  });

  const hasActions = Object.keys(normalizedActions).length > 0;
  if ((delta === 0 && !hasActions) || (eligibleIds.size === 0 && !hasActions)) {
    const baseline = evaluateScheduleConflictsTs(context);
    return {
      preview: {
        blocking_reason_codes: [],
        can_apply: true,
        diagnostics: [],
        is_noop: true,
        operation: "RIPPLE_SHIFT",
        plan_id: context.plan_id,
        preview_input_hash: previewHash,
        proposed_effects: [],
        protected_item_ids: [...protectedIds].sort(cmpStr),
        resulting_conflicts: baseline,
        rule_set_version: EXECUTION_RULE_SET_VERSION,
        shifted_items: [],
        source_revisions: context.source_revisions,
        trip_id: context.trip_id,
        tzdb_version: tzdbVersion,
        unresolved_dst_item_ids: [],
      },
      proposedContext: context,
    };
  }

  const updatedItems: ExecutionScheduleItemDto[] = [];
  const shiftedDeltas: ShiftedItemDeltaDto[] = [];
  const extraRed: ScheduleConflictFindingDto[] = [];
  const unresolvedDst: string[] = [];
  const unrepresentableRelative: string[] = [];
  const effects: ProposedDomainEffectDto[] = [];
  const extraDiags: ExecutionDiagnosticDto[] = [];
  const keepNeedsReviewIds = new Set<string>();

  for (const it of context.items) {
    if (!eligibleIds.has(it.item_id)) {
      updatedItems.push(it);
      continue;
    }
    const dec = normalizedActions[it.item_id];
    if (dec && dec.action === "SKIP_TO_BACKUP") {
      updatedItems.push({
        ...it,
        execution_status: "SKIPPED",
        schedule_status: "UNSCHEDULED",
      });
      shiftedDeltas.push({
        action_applied: "SKIP_TO_BACKUP",
        item_id: it.item_id,
        new_duration_minutes: 0,
        new_local_date: null,
        new_local_time: null,
        original_duration_minutes: it.duration_minutes,
        original_local_date: it.local_date ?? null,
        original_local_time: it.local_time
          ? parseLocalTimeStrictTs(it.local_time, "local_time").canonical
          : null,
      });
      if (dec.return_to_backup && it.place_id) {
        effects.push({
          details: sortDict({
            day_trip_id: it.day_trip_id ?? null,
            item_id: it.item_id,
            leg_id: it.leg_id,
            place_id: it.place_id,
          }),
          effect_type: "BACKUP_RETURN",
          reason_code: "RIPPLE_SHIFT_SKIPPED",
          target_id: it.place_id,
        });
      }
      continue;
    }

    const newDur =
      dec && dec.action === "SHORTEN" && dec.new_duration_minutes !== null
        ? dec.new_duration_minutes
        : it.duration_minutes;
    const actionLabel = dec ? dec.action : "SHIFT";

    let shiftedIt: ExecutionScheduleItemDto;
    if (it.time_basis === "FIXED_LOCAL") {
      const res = shiftFixedLocalItemTs({
        item: it,
        deltaMinutes: delta,
        newDurationMinutes: newDur,
        dstChoice: dstMap[it.item_id] ?? {},
        tzdbVersion,
      });
      if (res.dstError || !res.updatedItem) {
        unresolvedDst.push(it.item_id);
        extraDiags.push({
          affected_item_ids: [it.item_id],
          code: "UNRESOLVED_DST_TIME",
          detail_key: `dst:${it.item_id}:${res.dstError}`,
          details: { dst_status: res.dstError, item_id: it.item_id },
        });
        updatedItems.push(it);
        continue;
      }
      shiftedIt = res.updatedItem;
      if (res.overflowFinding) extraRed.push(res.overflowFinding);
    } else {
      const res = shiftRelativeDayItemTs(it, delta, newDur);
      if (res.overflowFinding) extraRed.push(res.overflowFinding);
      if (res.unrepresentableStart || !res.updatedItem) {
        unrepresentableRelative.push(it.item_id);
        extraDiags.push({
          affected_item_ids: [it.item_id],
          code: "UNREPRESENTABLE_RELATIVE_DAY_START",
          detail_key: `rel_overflow:${it.item_id}:${it.day_index}`,
          details: {
            day_index: it.day_index,
            item_id: it.item_id,
            requested_delta_minutes: delta,
          },
        });
        updatedItems.push(it);
        continue;
      }
      shiftedIt = res.updatedItem;
    }

    if (dec && dec.action === "KEEP_NEEDS_REVIEW") {
      shiftedIt = { ...shiftedIt, schedule_status: "NEEDS_REVIEW" };
      keepNeedsReviewIds.add(it.item_id);
    }

    updatedItems.push(shiftedIt);
    shiftedDeltas.push({
      action_applied: actionLabel,
      item_id: it.item_id,
      new_duration_minutes: shiftedIt.duration_minutes,
      new_local_date: shiftedIt.local_date ?? null,
      new_local_time: shiftedIt.local_time ?? null,
      original_duration_minutes: it.duration_minutes,
      original_local_date: it.local_date ?? null,
      original_local_time: it.local_time
        ? parseLocalTimeStrictTs(it.local_time, "local_time").canonical
        : null,
    });
  }

  const proposedContext: ExecutionScheduleContextDto = { ...context, items: updatedItems };
  const resultingConflicts = evaluateScheduleConflictsTs(proposedContext, {
    extra_red_findings: extraRed,
  });

  const blockingCodes: string[] = [];
  if (unresolvedDst.length > 0) blockingCodes.push("UNRESOLVED_DST_TIME");
  if (unrepresentableRelative.length > 0) {
    blockingCodes.push("UNREPRESENTABLE_RELATIVE_DAY_START");
  }

  let unacknowledgedRed = false;
  const needsReviewCodesByItem = new Map<string, Set<string>>();
  for (const rf of resultingConflicts.red_errors) {
    const involvedEligible = rf.affected_item_ids.filter((iid) => eligibleIds.has(iid));
    if (involvedEligible.length === 0) continue;
    if (involvedEligible.every((iid) => keepNeedsReviewIds.has(iid))) {
      for (const iid of involvedEligible) {
        let s = needsReviewCodesByItem.get(iid);
        if (!s) {
          s = new Set<string>();
          needsReviewCodesByItem.set(iid, s);
        }
        s.add(rf.code);
      }
    } else {
      unacknowledgedRed = true;
    }
  }
  if (unacknowledgedRed) blockingCodes.push("RED_CONFLICTS_REQUIRE_DECISION");

  for (const iid of Array.from(keepNeedsReviewIds).sort(cmpStr)) {
    effects.push({
      details: sortDict({
        conflict_codes: Array.from(needsReviewCodesByItem.get(iid) ?? []).sort(cmpStr),
        item_id: iid,
      }),
      effect_type: "NEEDS_REVIEW_FLAG",
      reason_code: "RIPPLE_KEEP_NEEDS_REVIEW",
      target_id: iid,
    });
  }

  return {
    preview: {
      blocking_reason_codes: Array.from(new Set(blockingCodes)).sort(cmpStr),
      can_apply: blockingCodes.length === 0,
      diagnostics: sortDiagsTs(extraDiags),
      is_noop: false,
      operation: "RIPPLE_SHIFT",
      plan_id: context.plan_id,
      preview_input_hash: previewHash,
      proposed_effects: sortEffectsTs(effects),
      protected_item_ids: [...protectedIds].sort(cmpStr),
      resulting_conflicts: resultingConflicts,
      rule_set_version: EXECUTION_RULE_SET_VERSION,
      shifted_items: [...shiftedDeltas].sort((a, b) => cmpStr(a.item_id, b.item_id)),
      source_revisions: context.source_revisions,
      trip_id: context.trip_id,
      tzdb_version: tzdbVersion,
      unresolved_dst_item_ids: [...unresolvedDst].sort(cmpStr),
    },
    proposedContext,
  };
}

export function previewRippleShiftTs(
  context: ExecutionScheduleContextDto,
  request: RippleShiftRequestDto
): RippleShiftPreviewDto {
  return computeRippleStateTs(context, request).preview;
}

export function applyRippleShiftTs(
  context: ExecutionScheduleContextDto,
  request: RippleShiftRequestDto,
  preview: RippleShiftPreviewDto
): ExecutionApplyResultDto {
  const { preview: fresh, proposedContext } = computeRippleStateTs(context, request);
  validatePreviewEnvelopeTs({
    expectedOperation: "RIPPLE_SHIFT",
    context,
    previewOperation: preview.operation,
    previewRuleSetVersion: preview.rule_set_version,
    previewTripId: preview.trip_id,
    previewPlanId: preview.plan_id,
    previewSourceRevisions: preview.source_revisions,
    previewInputHash: preview.preview_input_hash,
    freshInputHash: fresh.preview_input_hash,
  });
  if (!fresh.can_apply) {
    if (fresh.unresolved_dst_item_ids.length > 0) {
      throw new ExecutionDomainErrorTs(
        "UNRESOLVED_DST_TIME",
        `DST resolution required for items: ${fresh.unresolved_dst_item_ids.join(", ")}.`
      );
    }
    throw new ExecutionDomainErrorTs(
      "DECISION_REQUIRED",
      `Ripple Shift blocked by: ${fresh.blocking_reason_codes.join(", ")}.`,
      { blocking_reason_codes: [...fresh.blocking_reason_codes] }
    );
  }
  return {
    operation: "RIPPLE_SHIFT",
    preview_input_hash: fresh.preview_input_hash,
    proposed_effects: fresh.proposed_effects,
    resulting_conflicts: fresh.resulting_conflicts,
    rule_set_version: EXECUTION_RULE_SET_VERSION,
    updated_context: proposedContext,
  };
}

// ---------------------------------------------------------------------------
// 2. Disruption Recovery (`BR-04.13`, `BR-06.8`, `EC-06.3`, `EC-06.5`)
// ---------------------------------------------------------------------------

export interface DisruptionItemDecisionDto {
  readonly action: DisruptionItemActionKind;
  readonly new_duration_minutes?: number | null;
  readonly return_to_backup?: boolean;
  readonly target_day_index?: number | null;
  readonly backup_place_id?: string | null;
}

export interface DisruptionDecisionsDto {
  readonly item_actions: Readonly<Record<string, DisruptionItemDecisionDto>>;
}

export interface DisruptionRecoveryRequestDto {
  readonly trigger: DisruptionTrigger;
  readonly scope_leg_id: string;
  readonly scope_day_index: number;
  readonly resume_after_utc: string;
  readonly scope_day_trip_id?: string | null;
  readonly disrupted_item_id?: string | null;
  readonly delay_minutes?: number;
  readonly current_location?: GeoPointDto | null;
  readonly current_location_day_trip_id?: string | null;
  readonly dst_resolutions?: Readonly<Record<string, LocalTimeResolutionChoiceDto>>;
  readonly decisions?: DisruptionDecisionsDto | null;
}

export interface RankedBackupCandidateDto {
  readonly place_id: string;
  readonly title: string;
  readonly leg_id: string;
  readonly day_trip_id: string | null;
  readonly distance_meters: number | null;
  readonly indoor_suitable: boolean;
  readonly is_must_go: boolean;
  readonly scope_match: boolean;
}

export interface DisruptionSuggestionDto {
  readonly item_id: string;
  readonly recommended_action: DisruptionItemActionKind;
  readonly reason_code: string;
  readonly suggested_backup_place_id: string | null;
}

export interface DisruptionRecoveryPreviewDto {
  readonly operation: ExecutionOperationKind;
  readonly rule_set_version: string;
  readonly tzdb_version: string;
  readonly trip_id: string;
  readonly plan_id: string;
  readonly source_revisions: SourceRevisionsDto;
  readonly preview_input_hash: string;
  readonly trigger: DisruptionTrigger;
  readonly can_apply: boolean;
  readonly blocking_reason_codes: readonly string[];
  readonly protected_item_ids: readonly string[];
  readonly prioritized_must_go_item_ids: readonly string[];
  readonly impacted_item_ids: readonly string[];
  readonly backup_anchor_source: BackupAnchorSource;
  readonly backup_anchor_item_id: string | null;
  readonly backup_rankings: readonly RankedBackupCandidateDto[];
  readonly suggestions: readonly DisruptionSuggestionDto[];
  readonly unresolved_dst_item_ids: readonly string[];
  readonly resulting_conflicts: ScheduleConflictEvaluationDto;
  readonly proposed_effects: readonly ProposedDomainEffectDto[];
  readonly diagnostics: readonly ExecutionDiagnosticDto[];
}

function validateDisruptionDecisionTs(dec: DisruptionItemDecisionDto): {
  readonly action: DisruptionItemActionKind;
  readonly backup_place_id: string | null;
  readonly new_duration_minutes: number | null;
  readonly return_to_backup: boolean;
  readonly target_day_index: number | null;
} {
  const action = requireEnumTs<DisruptionItemActionKind>(
    dec.action,
    VALID_DISRUPTION_ACTIONS,
    "DisruptionItemDecision.action"
  );
  const ret = requireStrictBoolTs(
    dec.return_to_backup ?? true,
    "INVALID_DECISION",
    "return_to_backup"
  );
  const newDur = dec.new_duration_minutes ?? null;
  const targetDay = dec.target_day_index ?? null;
  const backupPlace = dec.backup_place_id ?? null;

  if (action === "SHORTEN") {
    if (newDur === null || requireStrictIntTs(newDur, "INVALID_DECISION", "new_duration_minutes") <= 0) {
      throw new ExecutionDomainErrorTs("INVALID_DECISION", "SHORTEN requires positive new_duration_minutes.");
    }
  } else if (newDur !== null) {
    throw new ExecutionDomainErrorTs("INVALID_DECISION", "new_duration_minutes only valid for SHORTEN.");
  }

  if (action === "DEFER_TO_DAY") {
    if (targetDay === null) {
      throw new ExecutionDomainErrorTs("INVALID_DECISION", "DEFER_TO_DAY requires target_day_index.");
    }
    requireStrictIntTs(targetDay, "INVALID_DECISION", "target_day_index");
  } else if (targetDay !== null) {
    throw new ExecutionDomainErrorTs("INVALID_DECISION", "target_day_index only valid for DEFER_TO_DAY.");
  }

  if (action === "SWAP_WITH_BACKUP") {
    requireNonEmptyIdTs(backupPlace, "backup_place_id");
  } else if (backupPlace !== null) {
    throw new ExecutionDomainErrorTs("INVALID_DECISION", "backup_place_id only valid for SWAP_WITH_BACKUP.");
  }

  return {
    action,
    backup_place_id: backupPlace,
    new_duration_minutes: newDur,
    return_to_backup: ret,
    target_day_index: targetDay,
  };
}

function resolveBackupAnchorTs(params: {
  readonly request: DisruptionRecoveryRequestDto;
  readonly scopeItems: readonly ResolvedExecutionItemTs[];
  readonly resumeMs: number;
  readonly availByKey: ReadonlyMap<string, PlaceAvailabilityDto>;
}): {
  readonly source: BackupAnchorSource;
  readonly itemId: string | null;
  readonly point: GeoPointDto | null;
} {
  const { request, scopeItems, resumeMs, availByKey } = params;
  const scopeDt = request.scope_day_trip_id ?? null;
  const locDt = request.current_location_day_trip_id ?? null;
  if (
    request.current_location &&
    (scopeDt === null || locDt === null || locDt === scopeDt)
  ) {
    return { source: "CURRENT_LOCATION", itemId: null, point: request.current_location };
  }

  const itemLoc = (res: ResolvedExecutionItemTs): GeoPointDto | null => {
    if (res.item.location) return res.item.location;
    if (res.item.place_id && res.local_date) {
      return availByKey.get(`${res.item.place_id}::${res.local_date}`)?.location ?? null;
    }
    return null;
  };

  const doneWithLoc: Array<{ endMs: number; itemId: string; loc: GeoPointDto }> = [];
  for (const res of scopeItems) {
    if ((res.item.execution_status ?? "PLANNED") === "DONE" && res.end_utc_ms !== null) {
      const loc = itemLoc(res);
      if (loc) doneWithLoc.push({ endMs: res.end_utc_ms, itemId: res.item.item_id, loc });
    }
  }
  if (doneWithLoc.length > 0) {
    doneWithLoc.sort((a, b) => a.endMs - b.endMs || cmpStr(a.itemId, b.itemId));
    const latest = doneWithLoc[doneWithLoc.length - 1]!;
    return { source: "LAST_COMPLETED_ITEM", itemId: latest.itemId, point: latest.loc };
  }

  const nextWithLoc: Array<{ startMs: number; itemId: string; loc: GeoPointDto }> = [];
  for (const res of scopeItems) {
    if (
      (res.item.execution_status ?? "PLANNED") === "PLANNED" &&
      res.start_utc_ms !== null &&
      res.start_utc_ms >= resumeMs
    ) {
      const loc = itemLoc(res);
      if (loc) nextWithLoc.push({ startMs: res.start_utc_ms, itemId: res.item.item_id, loc });
    }
  }
  if (nextWithLoc.length > 0) {
    nextWithLoc.sort((a, b) => a.startMs - b.startMs || cmpStr(a.itemId, b.itemId));
    const first = nextWithLoc[0]!;
    return { source: "NEXT_SCHEDULED_ITEM", itemId: first.itemId, point: first.loc };
  }

  return { source: "UNAVAILABLE", itemId: null, point: null };
}

function rankBackupCandidatesTs(params: {
  readonly candidates: readonly BackupCandidateDto[];
  readonly scopeLegId: string;
  readonly scopeDayTripId: string | null;
  readonly trigger: DisruptionTrigger;
  readonly anchorPoint: GeoPointDto | null;
}): RankedBackupCandidateDto[] {
  const inLeg = params.candidates.filter((bc) => bc.leg_id === params.scopeLegId);
  const ranked: RankedBackupCandidateDto[] = inLeg.map((bc) => {
    const dtId = bc.day_trip_id ?? null;
    const scopeMatch =
      (params.scopeDayTripId !== null && dtId === params.scopeDayTripId) ||
      (params.scopeDayTripId === null && dtId === null);
    const dist =
      params.anchorPoint && bc.location
        ? haversineDistanceMetersTs(params.anchorPoint, bc.location)
        : null;
    return {
      day_trip_id: dtId,
      distance_meters: dist,
      indoor_suitable: bc.indoor_suitable ?? true,
      is_must_go: bc.is_must_go ?? false,
      leg_id: bc.leg_id,
      place_id: bc.place_id,
      scope_match: scopeMatch,
      title: bc.title,
    };
  });

  ranked.sort((a, b) => {
    const sA = a.scope_match ? 0 : 1;
    const sB = b.scope_match ? 0 : 1;
    if (sA !== sB) return sA - sB;
    const wA = params.trigger !== "BAD_WEATHER" || a.indoor_suitable ? 0 : 1;
    const wB = params.trigger !== "BAD_WEATHER" || b.indoor_suitable ? 0 : 1;
    if (wA !== wB) return wA - wB;
    const hdA = a.distance_meters !== null ? 0 : 1;
    const hdB = b.distance_meters !== null ? 0 : 1;
    if (hdA !== hdB) return hdA - hdB;
    const dA = a.distance_meters ?? 0;
    const dB = b.distance_meters ?? 0;
    if (dA !== dB) return dA - dB;
    const mA = a.is_must_go ? 0 : 1;
    const mB = b.is_must_go ? 0 : 1;
    if (mA !== mB) return mA - mB;
    return cmpStr(a.place_id, b.place_id);
  });
  return ranked;
}

function computeDisruptionStateTs(
  context: ExecutionScheduleContextDto,
  request: DisruptionRecoveryRequestDto
): {
  readonly preview: DisruptionRecoveryPreviewDto;
  readonly proposedContext: ExecutionScheduleContextDto;
} {
  const { tzdb_version: tzdbVersion, warning_settings: settings } =
    validateExecutionContextTs(context);

  const trigger = requireEnumTs<DisruptionTrigger>(
    request.trigger,
    VALID_DISRUPTION_TRIGGERS,
    "DisruptionRecoveryRequest.trigger"
  );
  requireNonEmptyIdTs(request.scope_leg_id, "scope_leg_id");
  const scopeDay = requireStrictIntTs(
    request.scope_day_index,
    "INVALID_TIME_VALUE",
    "scope_day_index"
  );
  const resumeParsed = parseUtcStrictTs(request.resume_after_utc, "resume_after_utc");
  const delay = requireStrictIntTs(request.delay_minutes ?? 0, "INVALID_DURATION", "delay_minutes");
  if (delay < 0 || delay > MAX_RIPPLE_DELTA_MINUTES) {
    throw new ExecutionDomainErrorTs(
      "INVALID_DURATION",
      `delay_minutes must be in 0..${MAX_RIPPLE_DELTA_MINUTES}.`
    );
  }
  if (trigger === "DELAY" && delay <= 0) {
    throw new ExecutionDomainErrorTs("INVALID_DURATION", "DELAY requires delay_minutes > 0.");
  }
  if (request.current_location) {
    validateGeoPointTs(request.current_location, "current_location");
  }

  const legById = new Map<string, LegExecutionContextDto>(
    context.legs.map((lg) => [lg.leg_id, lg])
  );
  const scopeLeg = legById.get(request.scope_leg_id);
  if (!scopeLeg || scopeDay < scopeLeg.start_day || scopeDay > scopeLeg.end_day) {
    throw new ExecutionDomainErrorTs(
      "CROSS_SCOPE_REFERENCE",
      `Scope (${request.scope_leg_id}, day ${scopeDay}) is outside trip legs.`
    );
  }
  const scopeDayTripId = request.scope_day_trip_id ?? null;
  if (
    scopeDayTripId !== null &&
    !(scopeLeg.day_trip_ids ?? []).includes(scopeDayTripId)
  ) {
    throw new ExecutionDomainErrorTs(
      "CROSS_SCOPE_REFERENCE",
      `scope_day_trip_id=${scopeDayTripId} does not belong to leg ${scopeLeg.leg_id}.`
    );
  }

  const inScope = (it: ExecutionScheduleItemDto): boolean =>
    it.leg_id === request.scope_leg_id &&
    it.day_index === scopeDay &&
    (scopeDayTripId === null || (it.day_trip_id ?? null) === scopeDayTripId);

  const itemById = new Map(context.items.map((it) => [it.item_id, it]));
  const disruptedItemId = request.disrupted_item_id ?? null;
  if (trigger === "PLACE_CLOSED" && disruptedItemId === null) {
    throw new ExecutionDomainErrorTs(
      "INVALID_DISRUPTION_TRIGGER",
      "PLACE_CLOSED trigger requires disrupted_item_id."
    );
  }
  if (disruptedItemId !== null) {
    const dItem = itemById.get(disruptedItemId);
    if (!dItem || !inScope(dItem)) {
      throw new ExecutionDomainErrorTs(
        "CROSS_SCOPE_REFERENCE",
        `disrupted_item_id=${disruptedItemId} is outside scope.`
      );
    }
  }

  const bookingById = new Map<string, BookingSnapshotDto>(
    (context.bookings ?? []).map((bk) => [bk.booking_id, bk])
  );
  const availByKey = new Map<string, PlaceAvailabilityDto>(
    (context.place_availabilities ?? []).map((pa) => [`${pa.place_id}::${pa.local_date}`, pa])
  );
  const backupByPlace = new Map<string, BackupCandidateDto>(
    (context.backup_candidates ?? []).map((bc) => [bc.place_id, bc])
  );
  const resolvedById = new Map<string, ResolvedExecutionItemTs>(
    context.items.map((it) => [it.item_id, resolveExecutionItemTs(it, bookingById)])
  );

  const scopeResolved = context.items
    .filter(inScope)
    .map((it) => resolvedById.get(it.item_id)!);

  const eligibleIds = new Set<string>();
  const protectedIds: string[] = [];
  for (const res of scopeResolved) {
    const it = res.item;
    const isPast = res.end_utc_ms !== null && res.end_utc_ms <= resumeParsed.utc_ms;
    if (isProtectedItemTs(it) || isPast) {
      protectedIds.push(it.item_id);
      continue;
    }
    const ss = it.schedule_status ?? "SCHEDULED";
    const es = it.execution_status ?? "PLANNED";
    if (
      (ss === "SCHEDULED" || ss === "NEEDS_REVIEW") &&
      es === "PLANNED" &&
      it.fixity === "FLEXIBLE" &&
      it.time_basis !== "FIXED_INSTANT"
    ) {
      eligibleIds.add(it.item_id);
    }
  }

  const dstMap = request.dst_resolutions ?? {};
  const rawActions = request.decisions?.item_actions ?? {};
  const normalizedActions: Record<string, ReturnType<typeof validateDisruptionDecisionTs>> = {};
  for (const k of Object.keys(rawActions).sort()) {
    normalizedActions[k] = validateDisruptionDecisionTs(rawActions[k]!);
  }

  for (const [actItemId, dec] of Object.entries(normalizedActions)) {
    const target = itemById.get(actItemId);
    if (!target) {
      throw new ExecutionDomainErrorTs(
        "INVALID_DECISION",
        `Decision targets unknown item_id: ${actItemId}.`
      );
    }
    if (!inScope(target)) {
      throw new ExecutionDomainErrorTs(
        "CROSS_SCOPE_REFERENCE",
        `Decision targets out-of-scope item: ${actItemId}.`
      );
    }
    if (isProtectedItemTs(target) || !eligibleIds.has(actItemId)) {
      throw new ExecutionDomainErrorTs(
        "PROTECTED_ITEM_MUTATION_FORBIDDEN",
        `Cannot apply Disruption decision to protected/ineligible item: ${actItemId}.`
      );
    }
    if (
      dec.action === "SHORTEN" &&
      (dec.new_duration_minutes === null || dec.new_duration_minutes >= target.duration_minutes)
    ) {
      throw new ExecutionDomainErrorTs(
        "INVALID_DECISION",
        `SHORTEN duration for ${actItemId} must be < ${target.duration_minutes}.`
      );
    }
    if (dec.action === "DEFER_TO_DAY") {
      if (
        dec.target_day_index === null ||
        dec.target_day_index < scopeLeg.start_day ||
        dec.target_day_index > scopeLeg.end_day ||
        dec.target_day_index === scopeDay
      ) {
        throw new ExecutionDomainErrorTs(
          "INVALID_DECISION",
          `DEFER_TO_DAY target_day_index invalid for leg ${scopeLeg.leg_id}.`
        );
      }
    }
    if (dec.action === "SWAP_WITH_BACKUP") {
      const bc = backupByPlace.get(dec.backup_place_id ?? "");
      if (!bc || bc.leg_id !== scopeLeg.leg_id) {
        throw new ExecutionDomainErrorTs(
          "INVALID_DECISION",
          `SWAP_WITH_BACKUP backup_place_id=${String(dec.backup_place_id)} not in leg ${scopeLeg.leg_id}.`
        );
      }
    }
  }

  const anchor = resolveBackupAnchorTs({
    request,
    scopeItems: scopeResolved,
    resumeMs: resumeParsed.utc_ms,
    availByKey,
  });
  const backupRankings = rankBackupCandidatesTs({
    candidates: context.backup_candidates ?? [],
    scopeLegId: scopeLeg.leg_id,
    scopeDayTripId: request.scope_day_trip_id ?? null,
    trigger,
    anchorPoint: anchor.point,
  });

  const extraDiags: ExecutionDiagnosticDto[] = [];
  if (anchor.source === "UNAVAILABLE") {
    extraDiags.push({
      affected_item_ids: [],
      code: "BACKUP_ANCHOR_UNAVAILABLE",
      detail_key: `backup_anchor_unavailable:${scopeLeg.leg_id}:${scopeDay}`,
      details: {
        day_index: scopeDay,
        leg_id: scopeLeg.leg_id,
        scope_day_trip_id: request.scope_day_trip_id ?? null,
      },
    });
  }

  const topBackupId = backupRankings.length > 0 ? backupRankings[0]!.place_id : null;

  const canonicalRequest = {
    current_location: request.current_location
      ? { lat: request.current_location.lat, lon: request.current_location.lon }
      : null,
    current_location_day_trip_id: request.current_location_day_trip_id ?? null,
    decisions: { item_actions: normalizedActions },
    delay_minutes: delay,
    disrupted_item_id: request.disrupted_item_id ?? null,
    dst_resolutions: serializeDstResolutionsTs(dstMap),
    resume_after_utc: resumeParsed.utc_iso,
    scope_day_index: scopeDay,
    scope_day_trip_id: request.scope_day_trip_id ?? null,
    scope_leg_id: request.scope_leg_id,
    trigger,
  };
  const previewHash = hashCanonicalPayloadTs({
    context: serializeContextCanonicalTs(context, settings, tzdbVersion),
    operation: "DISRUPTION_RECOVERY",
    request: canonicalRequest,
    rule_set_version: EXECUTION_RULE_SET_VERSION,
  });

  const updatedItems: ExecutionScheduleItemDto[] = [];
  const extraRed: ScheduleConflictFindingDto[] = [];
  const unresolvedDst: string[] = [];
  const unrepresentableRelative: string[] = [];
  const effects: ProposedDomainEffectDto[] = [];

  for (const it of context.items) {
    if (!eligibleIds.has(it.item_id)) {
      updatedItems.push(it);
      continue;
    }
    const dec = normalizedActions[it.item_id];
    if (dec && dec.action === "SKIP_TO_BACKUP") {
      updatedItems.push({ ...it, execution_status: "SKIPPED", schedule_status: "UNSCHEDULED" });
      if (dec.return_to_backup && it.place_id) {
        effects.push({
          details: sortDict({
            day_trip_id: it.day_trip_id ?? null,
            item_id: it.item_id,
            leg_id: it.leg_id,
            place_id: it.place_id,
          }),
          effect_type: "BACKUP_RETURN",
          reason_code: `DISRUPTION_${trigger}_SKIPPED`,
          target_id: it.place_id,
        });
      }
      continue;
    }

    if (dec && dec.action === "DEFER_TO_DAY" && dec.target_day_index !== null) {
      updatedItems.push({
        ...it,
        day_index: dec.target_day_index,
        schedule_status: "UNSCHEDULED",
      });
      effects.push({
        details: sortDict({
          from_day_index: scopeDay,
          leg_id: it.leg_id,
          target_day_index: dec.target_day_index,
        }),
        effect_type: "DEFER_TO_DAY",
        reason_code: `DISRUPTION_${trigger}_DEFERRED`,
        target_id: it.item_id,
      });
      continue;
    }

    if (dec && dec.action === "SWAP_WITH_BACKUP" && dec.backup_place_id !== null) {
      const bc = backupByPlace.get(dec.backup_place_id)!;
      let swapped: ExecutionScheduleItemDto = {
        ...it,
        title: bc.title,
        kind: "SINGLE_PLACE",
        place_id: bc.place_id,
        location: bc.location ?? null,
        indoor_suitable: bc.indoor_suitable ?? true,
        is_must_go: bc.is_must_go ?? false,
      };
      if (delay > 0 && swapped.time_basis === "FIXED_LOCAL") {
        const res = shiftFixedLocalItemTs({
          item: swapped,
          deltaMinutes: delay,
          newDurationMinutes: swapped.duration_minutes,
          dstChoice: dstMap[it.item_id] ?? {},
          tzdbVersion,
        });
        if (res.dstError || !res.updatedItem) {
          unresolvedDst.push(it.item_id);
          extraDiags.push({
            affected_item_ids: [it.item_id],
            code: "UNRESOLVED_DST_TIME",
            detail_key: `dst:${it.item_id}:${res.dstError}`,
            details: { dst_status: res.dstError, item_id: it.item_id },
          });
        } else {
          swapped = res.updatedItem;
          if (res.overflowFinding) extraRed.push(res.overflowFinding);
        }
      } else if (delay > 0 && swapped.time_basis === "RELATIVE_DAY") {
        const res = shiftRelativeDayItemTs(swapped, delay, swapped.duration_minutes);
        if (res.overflowFinding) extraRed.push(res.overflowFinding);
        if (res.unrepresentableStart || !res.updatedItem) {
          unrepresentableRelative.push(it.item_id);
          extraDiags.push({
            affected_item_ids: [it.item_id],
            code: "UNREPRESENTABLE_RELATIVE_DAY_START",
            detail_key: `rel_overflow:${it.item_id}:${it.day_index}`,
            details: {
              day_index: it.day_index,
              item_id: it.item_id,
              requested_delta_minutes: delay,
            },
          });
        } else {
          swapped = res.updatedItem;
        }
      }
      updatedItems.push(swapped);
      effects.push({
        details: sortDict({
          previous_place_id: it.place_id ?? null,
          replacement_place_id: bc.place_id,
          replacement_title: bc.title,
          return_previous_to_backup: dec.return_to_backup,
        }),
        effect_type: "BACKUP_SWAP",
        reason_code: `DISRUPTION_${trigger}_SWAPPED`,
        target_id: it.item_id,
      });
      if (dec.return_to_backup && it.place_id) {
        effects.push({
          details: sortDict({
            day_trip_id: it.day_trip_id ?? null,
            item_id: it.item_id,
            leg_id: it.leg_id,
            place_id: it.place_id,
          }),
          effect_type: "BACKUP_RETURN",
          reason_code: `DISRUPTION_${trigger}_REPLACED`,
          target_id: it.place_id,
        });
      }
      continue;
    }

    const newDur =
      dec && dec.action === "SHORTEN" && dec.new_duration_minutes !== null
        ? dec.new_duration_minutes
        : it.duration_minutes;
    if (delay > 0 && it.time_basis === "FIXED_LOCAL") {
      const res = shiftFixedLocalItemTs({
        item: it,
        deltaMinutes: delay,
        newDurationMinutes: newDur,
        dstChoice: dstMap[it.item_id] ?? {},
        tzdbVersion,
      });
      if (res.dstError || !res.updatedItem) {
        unresolvedDst.push(it.item_id);
        extraDiags.push({
          affected_item_ids: [it.item_id],
          code: "UNRESOLVED_DST_TIME",
          detail_key: `dst:${it.item_id}:${res.dstError}`,
          details: { dst_status: res.dstError, item_id: it.item_id },
        });
        updatedItems.push(it);
      } else {
        updatedItems.push(res.updatedItem);
        if (res.overflowFinding) extraRed.push(res.overflowFinding);
      }
    } else if (delay > 0 && it.time_basis === "RELATIVE_DAY") {
      const res = shiftRelativeDayItemTs(it, delay, newDur);
      if (res.overflowFinding) extraRed.push(res.overflowFinding);
      if (res.unrepresentableStart || !res.updatedItem) {
        unrepresentableRelative.push(it.item_id);
        extraDiags.push({
          affected_item_ids: [it.item_id],
          code: "UNREPRESENTABLE_RELATIVE_DAY_START",
          detail_key: `rel_overflow:${it.item_id}:${it.day_index}`,
          details: {
            day_index: it.day_index,
            item_id: it.item_id,
            requested_delta_minutes: delay,
          },
        });
        updatedItems.push(it);
      } else {
        updatedItems.push(res.updatedItem);
      }
    } else {
      updatedItems.push({ ...it, duration_minutes: newDur });
    }

    if (
      trigger === "PLACE_CLOSED" &&
      request.disrupted_item_id === it.item_id &&
      (!dec || dec.action === "KEEP" || dec.action === "SHORTEN")
    ) {
      extraRed.push(
        makeConflictFindingTs({
          code: "PLACE_CLOSED",
          severity: "RED",
          affected_item_ids: [it.item_id],
          scope_key: `disruption_closed:${it.item_id}`,
          material_inputs: { disrupted_item_id: it.item_id, trigger: "PLACE_CLOSED" },
          details: { place_id: it.place_id ?? null, reason: "DISRUPTION_REPORTED_CLOSED" },
        })
      );
    }
  }

  const proposedContext: ExecutionScheduleContextDto = { ...context, items: updatedItems };
  const resultingConflicts = evaluateScheduleConflictsTs(proposedContext, {
    extra_red_findings: extraRed,
  });

  const redItemIds = new Set<string>();
  for (const rf of resultingConflicts.red_errors) {
    for (const iid of rf.affected_item_ids) redItemIds.add(iid);
  }

  const impactedIds = new Set<string>();
  const prioritizedMustGo: Array<{ startMs: number; itemId: string }> = [];
  const suggestions: DisruptionSuggestionDto[] = [];

  for (const it of proposedContext.items) {
    if (!eligibleIds.has(it.item_id)) continue;
    if ((it.schedule_status ?? "SCHEDULED") === "UNSCHEDULED") continue;
    if ((it.execution_status ?? "PLANNED") === "SKIPPED") continue;
    const res = resolveExecutionItemTs(it, bookingById);
    const avail =
      it.place_id && res.local_date
        ? availByKey.get(`${it.place_id}::${res.local_date}`)
        : undefined;
    const effIndoor =
      it.indoor_suitable !== undefined && it.indoor_suitable !== null
        ? it.indoor_suitable
        : (avail?.indoor_suitable ?? true);
    const isWeatherImpacted = trigger === "BAD_WEATHER" && !effIndoor;
    const isClosedImpacted = trigger === "PLACE_CLOSED" && request.disrupted_item_id === it.item_id;
    const isRedImpacted = redItemIds.has(it.item_id);

    if (isWeatherImpacted || isClosedImpacted || isRedImpacted) {
      impactedIds.add(it.item_id);
      if (isClosedImpacted || isWeatherImpacted) {
        const recAct: DisruptionItemActionKind =
          topBackupId !== null ? "SWAP_WITH_BACKUP" : "SKIP_TO_BACKUP";
        suggestions.push({
          item_id: it.item_id,
          reason_code: isClosedImpacted ? "PLACE_CLOSED_SWAP" : "OUTDOOR_BAD_WEATHER",
          recommended_action: recAct,
          suggested_backup_place_id: recAct === "SWAP_WITH_BACKUP" ? topBackupId : null,
        });
      } else if ((it.is_must_go ?? false) && it.duration_minutes > 30) {
        suggestions.push({
          item_id: it.item_id,
          reason_code: "PRESERVE_MUST_GO_BEFORE_CONFLICT",
          recommended_action: "SHORTEN",
          suggested_backup_place_id: null,
        });
      } else {
        suggestions.push({
          item_id: it.item_id,
          reason_code: "FLEXIBLE_CONFLICT_CLEARANCE",
          recommended_action: "SKIP_TO_BACKUP",
          suggested_backup_place_id: null,
        });
      }
    } else if ((it.is_must_go ?? false) && res.start_utc_ms !== null) {
      prioritizedMustGo.push({ startMs: res.start_utc_ms, itemId: it.item_id });
      suggestions.push({
        item_id: it.item_id,
        reason_code: "FEASIBLE_MUST_GO_PRIORITY",
        recommended_action: "KEEP",
        suggested_backup_place_id: null,
      });
    }
  }

  prioritizedMustGo.sort((a, b) => a.startMs - b.startMs || cmpStr(a.itemId, b.itemId));

  const blockingCodes: string[] = [];
  if (unresolvedDst.length > 0) blockingCodes.push("UNRESOLVED_DST_TIME");
  if (unrepresentableRelative.length > 0) {
    blockingCodes.push("UNREPRESENTABLE_RELATIVE_DAY_START");
  }
  for (const iid of redItemIds) {
    if (eligibleIds.has(iid)) {
      blockingCodes.push("RED_CONFLICTS_REQUIRE_DECISION");
      break;
    }
  }

  suggestions.sort((a, b) => cmpStr(a.item_id, b.item_id) || cmpStr(a.reason_code, b.reason_code));

  return {
    preview: {
      backup_anchor_item_id: anchor.itemId,
      backup_anchor_source: anchor.source,
      backup_rankings: backupRankings,
      blocking_reason_codes: Array.from(new Set(blockingCodes)).sort(cmpStr),
      can_apply: blockingCodes.length === 0,
      diagnostics: sortDiagsTs(extraDiags),
      impacted_item_ids: Array.from(impactedIds).sort(cmpStr),
      operation: "DISRUPTION_RECOVERY",
      plan_id: context.plan_id,
      preview_input_hash: previewHash,
      prioritized_must_go_item_ids: prioritizedMustGo.map((x) => x.itemId),
      proposed_effects: sortEffectsTs(effects),
      protected_item_ids: [...protectedIds].sort(cmpStr),
      resulting_conflicts: resultingConflicts,
      rule_set_version: EXECUTION_RULE_SET_VERSION,
      source_revisions: context.source_revisions,
      suggestions,
      trigger,
      trip_id: context.trip_id,
      tzdb_version: tzdbVersion,
      unresolved_dst_item_ids: [...unresolvedDst].sort(cmpStr),
    },
    proposedContext,
  };
}

export function previewDisruptionRecoveryTs(
  context: ExecutionScheduleContextDto,
  request: DisruptionRecoveryRequestDto
): DisruptionRecoveryPreviewDto {
  return computeDisruptionStateTs(context, request).preview;
}

export function applyDisruptionRecoveryTs(
  context: ExecutionScheduleContextDto,
  request: DisruptionRecoveryRequestDto,
  preview: DisruptionRecoveryPreviewDto
): ExecutionApplyResultDto {
  const { preview: fresh, proposedContext } = computeDisruptionStateTs(context, request);
  validatePreviewEnvelopeTs({
    expectedOperation: "DISRUPTION_RECOVERY",
    context,
    previewOperation: preview.operation,
    previewRuleSetVersion: preview.rule_set_version,
    previewTripId: preview.trip_id,
    previewPlanId: preview.plan_id,
    previewSourceRevisions: preview.source_revisions,
    previewInputHash: preview.preview_input_hash,
    freshInputHash: fresh.preview_input_hash,
  });
  if (!fresh.can_apply) {
    if (fresh.unresolved_dst_item_ids.length > 0) {
      throw new ExecutionDomainErrorTs(
        "UNRESOLVED_DST_TIME",
        `DST resolution required for items: ${fresh.unresolved_dst_item_ids.join(", ")}.`
      );
    }
    throw new ExecutionDomainErrorTs(
      "DECISION_REQUIRED",
      `Disruption Recovery blocked by: ${fresh.blocking_reason_codes.join(", ")}.`,
      { blocking_reason_codes: [...fresh.blocking_reason_codes] }
    );
  }
  return {
    operation: "DISRUPTION_RECOVERY",
    preview_input_hash: fresh.preview_input_hash,
    proposed_effects: fresh.proposed_effects,
    resulting_conflicts: fresh.resulting_conflicts,
    rule_set_version: EXECUTION_RULE_SET_VERSION,
    updated_context: proposedContext,
  };
}

// ---------------------------------------------------------------------------
// 3. Live Transport Switch (`BR-06.5`, `EC-06.4`, `EC-04.6`, `AC-06.2`)
// ---------------------------------------------------------------------------

export interface TransportSwitchRequestDto {
  readonly from_item_id: string;
  readonly to_item_id: string;
  readonly planned_mode: TransportMode;
  readonly new_mode: TransportMode;
  readonly planned_duration_minutes?: number | null;
  readonly new_duration_minutes?: number | null;
  readonly planned_cost_minor?: ExactMinorUnits | null;
  readonly planned_cost_currency?: string | null;
  readonly planned_fx_snapshot?: FxRateSnapshotWireDto | null;
  readonly realtime_quote_minor?: ExactMinorUnits | null;
  readonly realtime_quote_currency?: string | null;
  readonly realtime_quote_fx_snapshot?: FxRateSnapshotWireDto | null;
  readonly new_cost_minor?: ExactMinorUnits | null;
  readonly new_cost_currency?: string | null;
  readonly new_fx_snapshot?: FxRateSnapshotWireDto | null;
  readonly inter_leg_booking_id?: string | null;
  readonly new_check_in_buffer_minutes?: number | null;
  readonly apply_ripple_shift?: boolean;
  readonly confirm_hard_booking_detach?: boolean;
  readonly confirm_keep_needs_review?: boolean;
  readonly dst_resolutions?: Readonly<Record<string, LocalTimeResolutionChoiceDto>>;
}

export interface TransportSwitchPreviewDto {
  readonly operation: ExecutionOperationKind;
  readonly rule_set_version: string;
  readonly tzdb_version: string;
  readonly trip_id: string;
  readonly plan_id: string;
  readonly trip_currency: string;
  readonly source_revisions: SourceRevisionsDto;
  readonly preview_input_hash: string;
  readonly from_item_id: string;
  readonly to_item_id: string;
  readonly planned_mode: TransportMode;
  readonly new_mode: TransportMode;
  readonly planned_duration_minutes: number | null;
  readonly new_duration_minutes: number | null;
  readonly duration_delta_minutes: number | null;
  readonly planned_cost_trip_minor_str: string | null;
  readonly realtime_quote_trip_minor_str: string | null;
  readonly new_cost_trip_minor_str: string | null;
  readonly cost_delta_vs_planned_minor_str: string | null;
  readonly cost_delta_vs_realtime_quote_minor_str: string | null;
  readonly combined_ripple_eligible: boolean;
  readonly requires_hard_booking_detach_confirmation: boolean;
  readonly can_apply: boolean;
  readonly blocking_reason_codes: readonly string[];
  readonly shifted_items: readonly ShiftedItemDeltaDto[];
  readonly unresolved_dst_item_ids: readonly string[];
  readonly resulting_conflicts: ScheduleConflictEvaluationDto;
  readonly proposed_effects: readonly ProposedDomainEffectDto[];
  readonly diagnostics: readonly ExecutionDiagnosticDto[];
}

function computeTransportSwitchStateTs(
  context: ExecutionScheduleContextDto,
  request: TransportSwitchRequestDto
): {
  readonly preview: TransportSwitchPreviewDto;
  readonly proposedContext: ExecutionScheduleContextDto;
} {
  const { tzdb_version: tzdbVersion, warning_settings: settings } =
    validateExecutionContextTs(context);

  requireNonEmptyIdTs(request.from_item_id, "from_item_id");
  requireNonEmptyIdTs(request.to_item_id, "to_item_id");
  if (request.from_item_id === request.to_item_id) {
    throw new ExecutionDomainErrorTs(
      "INVALID_TRANSPORT_SWITCH",
      "from_item_id and to_item_id must be distinct."
    );
  }
  const plannedMode = requireEnumTs<TransportMode>(
    request.planned_mode,
    VALID_TRANSPORT_MODES,
    "planned_mode"
  );
  const newMode = requireEnumTs<TransportMode>(request.new_mode, VALID_TRANSPORT_MODES, "new_mode");
  const applyRipple = requireStrictBoolTs(
    request.apply_ripple_shift ?? false,
    "INVALID_DECISION",
    "apply_ripple_shift"
  );
  const confirmDetach = requireStrictBoolTs(
    request.confirm_hard_booking_detach ?? false,
    "INVALID_DECISION",
    "confirm_hard_booking_detach"
  );
  const confirmKeepNr = requireStrictBoolTs(
    request.confirm_keep_needs_review ?? false,
    "INVALID_DECISION",
    "confirm_keep_needs_review"
  );

  const itemById = new Map(context.items.map((it) => [it.item_id, it]));
  const fromItem = itemById.get(request.from_item_id);
  const toItem = itemById.get(request.to_item_id);
  if (!fromItem || !toItem) {
    throw new ExecutionDomainErrorTs(
      "CROSS_SCOPE_REFERENCE",
      `Transport switch segment (${request.from_item_id}->${request.to_item_id}) references unknown item.`
    );
  }

  const bookingById = new Map((context.bookings ?? []).map((bk) => [bk.booking_id, bk]));
  let interLegBk: BookingSnapshotDto | null = null;
  const interLegBookingId = request.inter_leg_booking_id ?? null;
  if (interLegBookingId !== null) {
    interLegBk = bookingById.get(interLegBookingId) ?? null;
    if (!interLegBk) {
      throw new ExecutionDomainErrorTs(
        "CROSS_SCOPE_REFERENCE",
        `Unknown inter_leg_booking_id: ${interLegBookingId}.`
      );
    }
  }

  if (
    request.new_check_in_buffer_minutes !== undefined &&
    request.new_check_in_buffer_minutes !== null
  ) {
    const nb = requireStrictIntTs(
      request.new_check_in_buffer_minutes,
      "INVALID_DURATION",
      "new_check_in_buffer_minutes"
    );
    if (nb < 0) {
      throw new ExecutionDomainErrorTs(
        "INVALID_DURATION",
        "new_check_in_buffer_minutes must be >= 0."
      );
    }
  }

  const estByKey = new Map<string, TravelEstimateDto>(
    (context.travel_estimates ?? []).map((te) => [
      `${te.from_item_id}::${te.to_item_id}::${te.mode}`,
      te,
    ])
  );
  const plannedEst = estByKey.get(`${request.from_item_id}::${request.to_item_id}::${plannedMode}`);
  const newEst = estByKey.get(`${request.from_item_id}::${request.to_item_id}::${newMode}`);

  let plannedDur: number | null =
    request.planned_duration_minutes !== undefined && request.planned_duration_minutes !== null
      ? request.planned_duration_minutes
      : (plannedEst?.duration_minutes ?? null);
  let newDur: number | null =
    request.new_duration_minutes !== undefined && request.new_duration_minutes !== null
      ? request.new_duration_minutes
      : (newEst?.duration_minutes ?? null);

  if (plannedDur !== null) {
    plannedDur = requireStrictIntTs(plannedDur, "INVALID_DURATION", "planned_duration_minutes");
    if (plannedDur < 0) {
      throw new ExecutionDomainErrorTs("INVALID_DURATION", "planned_duration_minutes must be >= 0.");
    }
  }
  if (newDur !== null) {
    newDur = requireStrictIntTs(newDur, "INVALID_DURATION", "new_duration_minutes");
    if (newDur < 0) {
      throw new ExecutionDomainErrorTs("INVALID_DURATION", "new_duration_minutes must be >= 0.");
    }
  }

  const durationDelta = plannedDur !== null && newDur !== null ? newDur - plannedDur : null;
  const diagnostics: ExecutionDiagnosticDto[] = [];
  if (durationDelta === null) {
    diagnostics.push({
      affected_item_ids: [request.from_item_id, request.to_item_id],
      code: "UNKNOWN_TRAVEL_DURATION",
      detail_key: `unknown_duration:${request.from_item_id}:${request.to_item_id}`,
      details: {
        new_duration_minutes: newDur,
        planned_duration_minutes: plannedDur,
      },
    });
  }

  const resolveTripMinor = (
    rawMinor: ExactMinorUnits | null | undefined,
    rawCurr: string | null | undefined,
    rawFx: FxRateSnapshotWireDto | null | undefined,
    fallbackEst: TravelEstimateDto | undefined,
    fieldPrefix: string
  ): bigint | null => {
    let m = rawMinor ?? null;
    let c = rawCurr ?? null;
    let fx = rawFx ?? null;
    if (m === null && fallbackEst && fallbackEst.cost_minor !== null && fallbackEst.cost_minor !== undefined) {
      m = fallbackEst.cost_minor;
      c = fallbackEst.cost_currency ?? null;
      fx = fallbackEst.fx_snapshot ?? null;
    }
    if (m === null) return null;
    const minorBi = parseExactMinorBigIntTs(m, `${fieldPrefix}_minor`);
    if (minorBi < 0n) {
      throw new ExecutionDomainErrorTs("INVALID_MONEY_VALUE", `${fieldPrefix}_minor must be >= 0.`);
    }
    const effCurr = c ?? context.trip_currency;
    return convertMinorToTripCurrencyTs({
      amountMinor: minorBi,
      currency: effCurr,
      tripCurrency: context.trip_currency,
      fxSnapshot: fx,
    });
  };

  const plannedTripMinor = resolveTripMinor(
    request.planned_cost_minor,
    request.planned_cost_currency,
    request.planned_fx_snapshot,
    plannedEst,
    "planned_cost"
  );
  const quoteTripMinor = resolveTripMinor(
    request.realtime_quote_minor,
    request.realtime_quote_currency,
    request.realtime_quote_fx_snapshot,
    undefined,
    "realtime_quote"
  );
  const newTripMinor = resolveTripMinor(
    request.new_cost_minor,
    request.new_cost_currency,
    request.new_fx_snapshot,
    newEst,
    "new_cost"
  );

  const costDeltaVsPlanned =
    newTripMinor !== null && plannedTripMinor !== null ? newTripMinor - plannedTripMinor : null;
  const costDeltaVsQuote =
    newTripMinor !== null && quoteTripMinor !== null ? newTripMinor - quoteTripMinor : null;

  if (newTripMinor === null || plannedTripMinor === null) {
    diagnostics.push({
      affected_item_ids: [request.from_item_id, request.to_item_id],
      code: "UNKNOWN_TRANSPORT_COST",
      detail_key: `unknown_cost:${request.from_item_id}:${request.to_item_id}`,
      details: {
        new_cost_known: newTripMinor !== null,
        planned_cost_known: plannedTripMinor !== null,
      },
    });
  }

  const toSs = toItem.schedule_status ?? "SCHEDULED";
  const toEs = toItem.execution_status ?? "PLANNED";
  const combinedRippleEligible =
    durationDelta !== null &&
    durationDelta > 0 &&
    toItem.fixity === "FLEXIBLE" &&
    toItem.time_basis !== "FIXED_INSTANT" &&
    toEs === "PLANNED" &&
    (toSs === "SCHEDULED" || toSs === "NEEDS_REVIEW");

  if (applyRipple && isProtectedItemTs(toItem)) {
    throw new ExecutionDomainErrorTs(
      "PROTECTED_ITEM_MUTATION_FORBIDDEN",
      `Cannot apply combined Ripple Shift to protected item ${toItem.item_id}.`
    );
  }

  const normMinorStr = (v: ExactMinorUnits | null | undefined, fname: string): string | null =>
    v !== undefined && v !== null ? parseExactMinorBigIntTs(v, fname).toString() : null;

  const canonicalRequest = {
    apply_ripple_shift: applyRipple,
    confirm_hard_booking_detach: confirmDetach,
    confirm_keep_needs_review: confirmKeepNr,
    dst_resolutions: serializeDstResolutionsTs(request.dst_resolutions),
    from_item_id: request.from_item_id,
    inter_leg_booking_id: request.inter_leg_booking_id ?? null,
    new_check_in_buffer_minutes: request.new_check_in_buffer_minutes ?? null,
    new_cost_currency: request.new_cost_currency ?? null,
    new_cost_minor: normMinorStr(request.new_cost_minor, "new_cost_minor"),
    new_duration_minutes: request.new_duration_minutes ?? null,
    new_fx_snapshot: serializeFxSnapshotCanonicalTs(request.new_fx_snapshot),
    new_mode: newMode,
    planned_cost_currency: request.planned_cost_currency ?? null,
    planned_cost_minor: normMinorStr(request.planned_cost_minor, "planned_cost_minor"),
    planned_duration_minutes: request.planned_duration_minutes ?? null,
    planned_fx_snapshot: serializeFxSnapshotCanonicalTs(request.planned_fx_snapshot),
    planned_mode: plannedMode,
    realtime_quote_currency: request.realtime_quote_currency ?? null,
    realtime_quote_minor: normMinorStr(request.realtime_quote_minor, "realtime_quote_minor"),
    realtime_quote_fx_snapshot: serializeFxSnapshotCanonicalTs(request.realtime_quote_fx_snapshot),
    to_item_id: request.to_item_id,
  };

  const previewHash = hashCanonicalPayloadTs({
    context: serializeContextCanonicalTs(context, settings, tzdbVersion),
    operation: "TRANSPORT_SWITCH",
    request: canonicalRequest,
    rule_set_version: EXECUTION_RULE_SET_VERSION,
  });

  const newEstimateRecord: TravelEstimateDto = {
    from_item_id: request.from_item_id,
    to_item_id: request.to_item_id,
    mode: newMode,
    duration_minutes: newDur,
    cost_minor: newTripMinor !== null ? newTripMinor.toString() : null,
    cost_currency: newTripMinor !== null ? context.trip_currency : null,
    source: "MANUAL_OVERRIDE",
    backtracking_detected: newEst?.backtracking_detected ?? null,
  };
  const updatedEstimates = [
    ...(context.travel_estimates ?? []).filter(
      (te) =>
        !(
          te.from_item_id === request.from_item_id &&
          te.to_item_id === request.to_item_id &&
          te.mode === newMode
        )
    ),
    newEstimateRecord,
  ];

  let workingCtx: ExecutionScheduleContextDto = {
    ...context,
    items: context.items.map((it) =>
      it.item_id === toItem.item_id ? { ...it, incoming_transport_mode: newMode } : it
    ),
    travel_estimates: updatedEstimates,
  };

  let evalCtx: ExecutionScheduleContextDto = workingCtx;
  if (
    request.new_check_in_buffer_minutes !== undefined &&
    request.new_check_in_buffer_minutes !== null
  ) {
    evalCtx = {
      ...workingCtx,
      items: workingCtx.items.map((it) =>
        it.item_id === toItem.item_id
          ? { ...it, check_in_buffer_minutes: request.new_check_in_buffer_minutes! }
          : it
      ),
    };
  }

  let shiftedItems: readonly ShiftedItemDeltaDto[] = [];
  let unresolvedDst: readonly string[] = [];
  let rippleUnrepresentableRelative = false;
  const extraRed: ScheduleConflictFindingDto[] = [];

  if (applyRipple && durationDelta !== null && durationDelta > 0) {
    const rippleOut = computeRippleStateTs(workingCtx, {
      anchor_item_id: toItem.item_id,
      delta_minutes: durationDelta,
      scope_leg_id: toItem.leg_id,
      scope_day_index: toItem.day_index,
      scope_day_trip_id: toItem.day_trip_id ?? null,
      dst_resolutions: request.dst_resolutions,
    });
    workingCtx = rippleOut.proposedContext;
    evalCtx = rippleOut.proposedContext;
    if (
      request.new_check_in_buffer_minutes !== undefined &&
      request.new_check_in_buffer_minutes !== null
    ) {
      evalCtx = {
        ...workingCtx,
        items: workingCtx.items.map((it) =>
          it.item_id === toItem.item_id
            ? { ...it, check_in_buffer_minutes: request.new_check_in_buffer_minutes! }
            : it
        ),
      };
    }
    shiftedItems = rippleOut.preview.shifted_items;
    unresolvedDst = rippleOut.preview.unresolved_dst_item_ids;
    rippleUnrepresentableRelative = rippleOut.preview.blocking_reason_codes.includes(
      "UNREPRESENTABLE_RELATIVE_DAY_START"
    );
    diagnostics.push(...rippleOut.preview.diagnostics);
    extraRed.push(
      ...rippleOut.preview.resulting_conflicts.red_errors.filter(
        (r) => r.code === "DAY_BOUNDARY_OVERFLOW"
      )
    );
  }

  let resultingConflicts = evaluateScheduleConflictsTs(evalCtx, {
    extra_red_findings: extraRed,
  });

  if (SELF_DRIVE_MODES.has(plannedMode) && !SELF_DRIVE_MODES.has(newMode)) {
    const hasSdWarn = resultingConflicts.yellow_warnings.some(
      (w) => w.code === "SELF_DRIVE_VEHICLE_LEFT_BEHIND"
    );
    if (!hasSdWarn) {
      const sdFinding = makeConflictFindingTs({
        code: "SELF_DRIVE_VEHICLE_LEFT_BEHIND",
        severity: "YELLOW",
        affected_item_ids: [request.from_item_id, request.to_item_id],
        scope_key: `self_drive_switch:${request.from_item_id}:${request.to_item_id}`,
        material_inputs: {
          new_mode: newMode,
          parked_item_id: request.from_item_id,
          previous_mode: plannedMode,
        },
        details: {
          new_mode: newMode,
          parked_item_id: request.from_item_id,
          previous_mode: plannedMode,
        },
      });
      resultingConflicts = {
        ...resultingConflicts,
        yellow_warnings: [...resultingConflicts.yellow_warnings, sdFinding].sort(
          (a, b) =>
            cmpStr(a.code, b.code) ||
            cmpStrArray(a.affected_item_ids, b.affected_item_ids) ||
            cmpStr(a.finding_fingerprint, b.finding_fingerprint)
        ),
      };
    }
  }

  const requiresDetach =
    interLegBk !== null &&
    interLegBk.is_hard_booking &&
    (interLegBk.status ?? "ACTIVE") === "ACTIVE";
  const blockingCodes: string[] = [];
  if (unresolvedDst.length > 0) blockingCodes.push("UNRESOLVED_DST_TIME");
  if (rippleUnrepresentableRelative) {
    blockingCodes.push("UNREPRESENTABLE_RELATIVE_DAY_START");
  }
  if (requiresDetach && !confirmDetach) {
    blockingCodes.push("HARD_BOOKING_DETACH_CONFIRMATION_REQUIRED");
  }
  if (resultingConflicts.red_errors.length > 0 && !confirmKeepNr) {
    blockingCodes.push("RED_CONFLICTS_REQUIRE_DECISION");
  }

  const effects: ProposedDomainEffectDto[] = [
    {
      details: sortDict({
        from_item_id: request.from_item_id,
        new_duration_minutes: newDur,
        new_mode: newMode,
        planned_mode: plannedMode,
        to_item_id: request.to_item_id,
      }),
      effect_type: "SEGMENT_TRANSPORT_UPDATE",
      reason_code: "LIVE_TRANSPORT_SWITCH",
      target_id: `${request.from_item_id}->${request.to_item_id}`,
    },
  ];
  if (newTripMinor !== null || costDeltaVsPlanned !== null) {
    effects.push({
      details: sortDict({
        cost_delta_vs_planned_minor_str:
          costDeltaVsPlanned !== null ? costDeltaVsPlanned.toString() : null,
        cost_delta_vs_realtime_quote_minor_str:
          costDeltaVsQuote !== null ? costDeltaVsQuote.toString() : null,
        currency: context.trip_currency,
        new_cost_minor_str: newTripMinor !== null ? newTripMinor.toString() : null,
      }),
      effect_type: "BUDGET_COST_IMPACT",
      reason_code: "TRANSPORT_SWITCH_COST_DELTA",
      target_id: `${request.from_item_id}->${request.to_item_id}`,
    });
  }
  if (requiresDetach && confirmDetach && interLegBk !== null) {
    effects.push({
      details: sortDict({
        booking_id: interLegBk.booking_id,
        external_vendor_cancelled: false,
        target_status: "NEEDS_REVIEW",
      }),
      effect_type: "BOOKING_DETACH_INTENT",
      reason_code: "INTER_LEG_TRANSPORT_SWITCH",
      target_id: interLegBk.booking_id,
    });
  }
  if (resultingConflicts.red_errors.length > 0 && confirmKeepNr) {
    effects.push({
      details: sortDict({
        conflict_codes: Array.from(
          new Set(resultingConflicts.red_errors.map((r) => r.code))
        ).sort(cmpStr),
        item_id: request.to_item_id,
      }),
      effect_type: "NEEDS_REVIEW_FLAG",
      reason_code: "TRANSPORT_SWITCH_KEEP_NEEDS_REVIEW",
      target_id: request.to_item_id,
    });
  }

  return {
    preview: {
      blocking_reason_codes: Array.from(new Set(blockingCodes)).sort(cmpStr),
      can_apply: blockingCodes.length === 0,
      combined_ripple_eligible: combinedRippleEligible,
      cost_delta_vs_planned_minor_str:
        costDeltaVsPlanned !== null ? costDeltaVsPlanned.toString() : null,
      cost_delta_vs_realtime_quote_minor_str:
        costDeltaVsQuote !== null ? costDeltaVsQuote.toString() : null,
      diagnostics: sortDiagsTs(diagnostics),
      duration_delta_minutes: durationDelta,
      from_item_id: request.from_item_id,
      new_cost_trip_minor_str: newTripMinor !== null ? newTripMinor.toString() : null,
      new_duration_minutes: newDur,
      new_mode: newMode,
      operation: "TRANSPORT_SWITCH",
      plan_id: context.plan_id,
      planned_cost_trip_minor_str: plannedTripMinor !== null ? plannedTripMinor.toString() : null,
      planned_duration_minutes: plannedDur,
      planned_mode: plannedMode,
      preview_input_hash: previewHash,
      proposed_effects: sortEffectsTs(effects),
      realtime_quote_trip_minor_str: quoteTripMinor !== null ? quoteTripMinor.toString() : null,
      requires_hard_booking_detach_confirmation: requiresDetach,
      resulting_conflicts: resultingConflicts,
      rule_set_version: EXECUTION_RULE_SET_VERSION,
      shifted_items: shiftedItems,
      source_revisions: context.source_revisions,
      to_item_id: request.to_item_id,
      trip_currency: context.trip_currency,
      trip_id: context.trip_id,
      tzdb_version: tzdbVersion,
      unresolved_dst_item_ids: unresolvedDst,
    },
    proposedContext: workingCtx,
  };
}

export function previewTransportSwitchTs(
  context: ExecutionScheduleContextDto,
  request: TransportSwitchRequestDto
): TransportSwitchPreviewDto {
  return computeTransportSwitchStateTs(context, request).preview;
}

export function applyTransportSwitchTs(
  context: ExecutionScheduleContextDto,
  request: TransportSwitchRequestDto,
  preview: TransportSwitchPreviewDto
): ExecutionApplyResultDto {
  const { preview: fresh, proposedContext } = computeTransportSwitchStateTs(context, request);
  validatePreviewEnvelopeTs({
    expectedOperation: "TRANSPORT_SWITCH",
    context,
    previewOperation: preview.operation,
    previewRuleSetVersion: preview.rule_set_version,
    previewTripId: preview.trip_id,
    previewPlanId: preview.plan_id,
    previewSourceRevisions: preview.source_revisions,
    previewInputHash: preview.preview_input_hash,
    freshInputHash: fresh.preview_input_hash,
  });
  if (!fresh.can_apply) {
    if (fresh.blocking_reason_codes.includes("HARD_BOOKING_DETACH_CONFIRMATION_REQUIRED")) {
      throw new ExecutionDomainErrorTs(
        "HARD_BOOKING_DETACH_CONFIRMATION_REQUIRED",
        "Booked inter-leg transit switch requires explicit detachment confirmation."
      );
    }
    if (fresh.unresolved_dst_item_ids.length > 0) {
      throw new ExecutionDomainErrorTs(
        "UNRESOLVED_DST_TIME",
        `DST resolution required for items: ${fresh.unresolved_dst_item_ids.join(", ")}.`
      );
    }
    throw new ExecutionDomainErrorTs(
      "DECISION_REQUIRED",
      `Transport Switch blocked by: ${fresh.blocking_reason_codes.join(", ")}.`,
      { blocking_reason_codes: [...fresh.blocking_reason_codes] }
    );
  }
  return {
    operation: "TRANSPORT_SWITCH",
    preview_input_hash: fresh.preview_input_hash,
    proposed_effects: fresh.proposed_effects,
    resulting_conflicts: fresh.resulting_conflicts,
    rule_set_version: EXECUTION_RULE_SET_VERSION,
    updated_context: proposedContext,
  };
}
