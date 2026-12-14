import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import vm from "node:vm";

import ts from "typescript";

import {
  EXECUTION_RULE_SET_VERSION,
  ExecutionDomainErrorTs,
  MAX_SCHEDULE_ITEMS_PER_TRIP,
  TimeDomainErrorTs,
  canonicalizeJcs,
  computeEffectiveTripStateTs,
  computeJcsSha256,
  evaluateScheduleConflictsTs,
  normalizeWarningSettingsTs,
  resolveLocalTimeTs,
  serializeContextCanonicalTs,
  type DisruptionRecoveryRequestDto,
  type ExecutionScheduleContextDto,
  type ExecutionScheduleItemDto,
} from "@/domain";

describe("R1.2-B1 Stage A — Pure TS conflicts, DST resolution, and effective trip state", () => {
  it("evaluates computeEffectiveTripStateTs identically to Python oracle across device zones", () => {
    const startUtc = "2026-05-10T13:00:00Z"; // 20:00 +07:00
    const endUtc = "2026-05-15T13:00:00Z";

    for (const tz of ["UTC", "Pacific/Pago_Pago", "Pacific/Kiritimati", "America/New_York"]) {
      expect(
        computeEffectiveTripStateTs({
          stored_state: "PLANNING",
          start_boundary_utc: startUtc,
          end_boundary_utc: endUtc,
          now_utc: "2026-05-10T12:59:59Z",
          device_timezone: tz,
        })
      ).toBe("PLANNING");

      expect(
        computeEffectiveTripStateTs({
          stored_state: "PLANNING",
          start_boundary_utc: startUtc,
          end_boundary_utc: endUtc,
          now_utc: startUtc,
          device_timezone: tz,
        })
      ).toBe("ACTIVE");

      expect(
        computeEffectiveTripStateTs({
          stored_state: "ACTIVE",
          start_boundary_utc: startUtc,
          end_boundary_utc: endUtc,
          now_utc: endUtc,
          device_timezone: tz,
        })
      ).toBe("COMPLETED");

      // Non-regression: ACTIVE never reverts to PLANNING; COMPLETED never reverts to ACTIVE.
      expect(
        computeEffectiveTripStateTs({
          stored_state: "ACTIVE",
          start_boundary_utc: startUtc,
          end_boundary_utc: endUtc,
          now_utc: "2026-05-01T00:00:00Z",
          device_timezone: tz,
        })
      ).toBe("ACTIVE");

      expect(
        computeEffectiveTripStateTs({
          stored_state: "COMPLETED",
          start_boundary_utc: startUtc,
          end_boundary_utc: endUtc,
          now_utc: "2026-05-12T00:00:00Z",
          device_timezone: tz,
        })
      ).toBe("COMPLETED");
    }

    expect(() =>
      computeEffectiveTripStateTs({
        stored_state: "PLANNING",
        start_boundary_utc: startUtc,
        end_boundary_utc: endUtc,
        now_utc: "2026-05-10T20:00:00+07:00",
      })
    ).toThrow(TimeDomainErrorTs);
  });

  it("resolves both DST spring-forward gap policies and fall-back fold policies", () => {
    expect(() => resolveLocalTimeTs("2026-03-08", "02:30", "America/New_York")).toThrow(
      TimeDomainErrorTs
    );
    expect(
      resolveLocalTimeTs("2026-03-08", "02:30", "America/New_York", {
        nonexistent_policy: "NEXT_VALID",
      }).utc_iso
    ).toBe("2026-03-08T07:00:00Z");
    expect(
      resolveLocalTimeTs("2026-03-08", "02:30", "America/New_York", {
        nonexistent_policy: "SHIFT_FORWARD",
      }).utc_iso
    ).toBe("2026-03-08T07:30:00Z");

    expect(() => resolveLocalTimeTs("2026-11-01", "01:30", "America/New_York")).toThrow(
      TimeDomainErrorTs
    );
    expect(
      resolveLocalTimeTs("2026-11-01", "01:30", "America/New_York", {
        ambiguous_policy: "EARLIER",
      }).utc_iso
    ).toBe("2026-11-01T05:30:00Z");
    expect(
      resolveLocalTimeTs("2026-11-01", "01:30", "America/New_York", {
        ambiguous_policy: "LATER",
      }).utc_iso
    ).toBe("2026-11-01T06:30:00Z");
  });

  it("evaluates Red/Yellow conflicts, trip overrides, and non-dismissible Red errors", () => {
    const ctx: ExecutionScheduleContextDto = {
      trip_id: "trip-1",
      plan_id: "plan-1",
      trip_currency: "JPY",
      tzdb_version: "iana-2026f",
      source_revisions: {
        trip_version: 1,
        plan_revision: 1,
        settings_revision: 1,
        item_revisions: { "i-shrine": 1 },
        booking_revisions: {},
        availability_revision: "avail-v1",
        travel_estimates_revision: "travel-v1",
      },
      legs: [
        {
          leg_id: "leg-tyo",
          city_code: "TYO",
          country_code: "JP",
          iana_timezone: "Asia/Tokyo",
          start_day: 1,
          end_day: 5,
        },
      ],
      items: [
        {
          item_id: "i-shrine",
          title: "Meiji Shrine",
          kind: "SINGLE_PLACE",
          fixity: "FLEXIBLE",
          leg_id: "leg-tyo",
          day_index: 1,
          time_basis: "FIXED_LOCAL",
          iana_timezone: "Asia/Tokyo",
          local_date: "2026-05-10",
          local_time: "09:00:00",
          duration_minutes: 60,
          place_id: "pl-shrine",
        },
      ],
      place_availabilities: [
        {
          place_id: "pl-shrine",
          local_date: "2026-05-10",
          status: "KNOWN_CLOSED_HOLIDAY",
        },
      ],
    };

    const res = evaluateScheduleConflictsTs(ctx);
    expect(res.rule_set_version).toBe(EXECUTION_RULE_SET_VERSION);
    expect(res.red_errors.map((r) => r.code)).toEqual(["PLACE_CLOSED"]);
    expect(res.red_errors[0]!.dismissible).toBe(false);

    const resOverride = evaluateScheduleConflictsTs({
      ...ctx,
      opening_overrides: [
        {
          place_id: "pl-shrine",
          local_date: "2026-05-10",
          reason: "Special holiday opening",
          is_closed: false,
          windows: [{ start_minute: 540, end_minute: 600 }],
        },
      ],
    });
    expect(resOverride.red_errors).toEqual([]);

    expect(() =>
      evaluateScheduleConflictsTs({
        ...ctx,
        warning_settings: { long_travel_minutes: 14 },
      })
    ).toThrow(ExecutionDomainErrorTs);
  });
});

import {
  applyDisruptionRecoveryTs,
  applyRippleShiftTs,
  applyTransportSwitchTs,
  previewDisruptionRecoveryTs,
  previewRippleShiftTs,
  previewTransportSwitchTs,
  type RippleShiftRequestDto,
  type TransportSwitchRequestDto,
} from "@/domain";

describe("R1.2-B1 Stage B — Ripple Shift, Disruption Recovery, and Transport Switch TS mirrors", () => {
  it("matches AC-06.1 Ripple Shift encroachment, KEEP_NEEDS_REVIEW, and stale revision rejection", () => {
    const ctx: ExecutionScheduleContextDto = {
      trip_id: "trip-ac061",
      plan_id: "plan-ac061",
      trip_currency: "JPY",
      tzdb_version: "iana-2026f",
      source_revisions: {
        trip_version: 1,
        plan_revision: 1,
        settings_revision: 1,
        item_revisions: { "i-cafe": 1, "i-museum": 1, "i-walk": 1 },
        booking_revisions: { "bk-museum": 1 },
        availability_revision: "avail-v1",
        travel_estimates_revision: "travel-v1",
      },
      legs: [
        {
          leg_id: "leg-tyo",
          city_code: "TYO",
          country_code: "JP",
          iana_timezone: "Asia/Tokyo",
          start_day: 1,
          end_day: 5,
          default_transport_mode: "PUBLIC_TRANSIT",
        },
      ],
      bookings: [
        {
          booking_id: "bk-museum",
          title: "Tokyo National Museum Ticket",
          is_hard_booking: true,
          target_kind: "LEG",
          target_id: "leg-tyo",
          status: "ACTIVE",
          time_basis: "FIXED_LOCAL",
          iana_timezone: "Asia/Tokyo",
          local_date: "2026-05-10",
          local_time: "13:30:00",
          check_in_buffer_minutes: 0,
        },
      ],
      items: [
        {
          item_id: "i-cafe",
          title: "Coffee",
          kind: "SINGLE_PLACE",
          fixity: "FLEXIBLE",
          leg_id: "leg-tyo",
          day_index: 1,
          time_basis: "FIXED_LOCAL",
          iana_timezone: "Asia/Tokyo",
          local_date: "2026-05-10",
          local_time: "10:00:00",
          duration_minutes: 60,
          place_id: "pl-cafe",
        },
        {
          item_id: "i-walk",
          title: "City Walk",
          kind: "SINGLE_PLACE",
          fixity: "FLEXIBLE",
          leg_id: "leg-tyo",
          day_index: 1,
          time_basis: "FIXED_LOCAL",
          iana_timezone: "Asia/Tokyo",
          local_date: "2026-05-10",
          local_time: "11:30:00",
          duration_minutes: 90,
          place_id: "pl-walk",
        },
        {
          item_id: "i-museum",
          title: "Museum Ticket",
          kind: "SINGLE_PLACE",
          fixity: "HARD_BOOKING",
          leg_id: "leg-tyo",
          day_index: 1,
          time_basis: "FIXED_LOCAL",
          iana_timezone: "Asia/Tokyo",
          local_date: "2026-05-10",
          local_time: "13:30:00",
          duration_minutes: 120,
          place_id: "pl-museum",
          booking_id: "bk-museum",
        },
      ],
      place_availabilities: [
        {
          place_id: "pl-cafe",
          local_date: "2026-05-10",
          status: "KNOWN_OPEN",
          opening_windows: [{ start_minute: 480, end_minute: 1080 }],
        },
        {
          place_id: "pl-walk",
          local_date: "2026-05-10",
          status: "KNOWN_OPEN",
          opening_windows: [{ start_minute: 480, end_minute: 1200 }],
        },
        {
          place_id: "pl-museum",
          local_date: "2026-05-10",
          status: "KNOWN_OPEN",
          opening_windows: [{ start_minute: 540, end_minute: 1080 }],
        },
      ],
      travel_estimates: [
        { from_item_id: "i-cafe", to_item_id: "i-walk", mode: "PUBLIC_TRANSIT", duration_minutes: 15 },
        { from_item_id: "i-walk", to_item_id: "i-museum", mode: "PUBLIC_TRANSIT", duration_minutes: 0 },
      ],
    };

    const req: RippleShiftRequestDto = {
      anchor_item_id: "i-cafe",
      delta_minutes: 60,
      scope_leg_id: "leg-tyo",
      scope_day_index: 1,
    };
    const prev = previewRippleShiftTs(ctx, req);
    expect(prev.can_apply).toBe(false);
    expect(prev.resulting_conflicts.red_errors.map((r) => r.code)).toEqual([
      "HARD_BOOKING_ENCROACHMENT",
    ]);
    expect(prev.resulting_conflicts.red_errors[0]!.details.encroachment_minutes).toBe(30);

    const reqKnr: RippleShiftRequestDto = {
      ...req,
      decisions: { item_actions: { "i-walk": { action: "KEEP_NEEDS_REVIEW" } } },
    };
    const prevKnr = previewRippleShiftTs(ctx, reqKnr);
    expect(prevKnr.can_apply).toBe(true);
    const applied = applyRippleShiftTs(ctx, reqKnr, prevKnr);
    expect(applied.updated_context.items[2]).toEqual(ctx.items[2]);
    expect(applied.resulting_conflicts.red_errors.map((r) => r.code)).toEqual([
      "HARD_BOOKING_ENCROACHMENT",
    ]);

    expect(() =>
      applyRippleShiftTs(
        { ...ctx, source_revisions: { ...ctx.source_revisions, plan_revision: 2 } },
        reqKnr,
        prevKnr
      )
    ).toThrow(ExecutionDomainErrorTs);
  });

  it("matches AC-06.2 Transport Switch signed deltas, 10m lateness, and Disruption backup swap", () => {
    const ctx: ExecutionScheduleContextDto = {
      trip_id: "trip-ac062",
      plan_id: "plan-ac062",
      trip_currency: "VND",
      tzdb_version: "iana-2026f",
      source_revisions: {
        trip_version: 1,
        plan_revision: 1,
        settings_revision: 1,
        item_revisions: { "i-hotel": 1, "i-train": 1 },
        booking_revisions: { "bk-train": 1 },
        availability_revision: "avail-v1",
        travel_estimates_revision: "travel-v1",
      },
      legs: [
        {
          leg_id: "leg-sgn",
          city_code: "SGN",
          country_code: "VN",
          iana_timezone: "Asia/Ho_Chi_Minh",
          start_day: 1,
          end_day: 3,
          default_transport_mode: "TAXI",
          day_trip_ids: ["dt-cuchi"],
        },
      ],
      bookings: [
        {
          booking_id: "bk-train",
          title: "Express Train",
          is_hard_booking: true,
          target_kind: "TRANSIT",
          target_id: "tr-1",
          status: "ACTIVE",
          time_basis: "FIXED_INSTANT",
          iana_timezone: "Asia/Ho_Chi_Minh",
          start_utc: "2026-05-10T03:45:00Z",
          end_utc: "2026-05-10T05:45:00Z",
          check_in_buffer_minutes: 15,
        },
      ],
      items: [
        {
          item_id: "i-hotel",
          title: "Checkout",
          kind: "SINGLE_PLACE",
          fixity: "FLEXIBLE",
          leg_id: "leg-sgn",
          day_index: 1,
          time_basis: "FIXED_LOCAL",
          iana_timezone: "Asia/Ho_Chi_Minh",
          local_date: "2026-05-10",
          local_time: "09:00:00",
          duration_minutes: 60,
          place_id: "pl-hotel",
          location: { lat: "10.7769", lon: "106.7009" },
        },
        {
          item_id: "i-train",
          title: "Express Train",
          kind: "SINGLE_PLACE",
          fixity: "HARD_BOOKING",
          leg_id: "leg-sgn",
          day_index: 1,
          time_basis: "FIXED_INSTANT",
          iana_timezone: "Asia/Ho_Chi_Minh",
          start_utc: "2026-05-10T03:45:00Z",
          end_utc: "2026-05-10T05:45:00Z",
          duration_minutes: 120,
          place_id: "pl-station",
          booking_id: "bk-train",
          incoming_transport_mode: "TAXI",
        },
      ],
      place_availabilities: [
        {
          place_id: "pl-hotel",
          local_date: "2026-05-10",
          status: "KNOWN_OPEN",
          opening_windows: [{ start_minute: 0, end_minute: 1440 }],
        },
        {
          place_id: "pl-station",
          local_date: "2026-05-10",
          status: "KNOWN_OPEN",
          opening_windows: [{ start_minute: 0, end_minute: 1440 }],
        },
      ],
      travel_estimates: [
        {
          from_item_id: "i-hotel",
          to_item_id: "i-train",
          mode: "TAXI",
          duration_minutes: 15,
          cost_minor: "150000",
          cost_currency: "VND",
        },
        {
          from_item_id: "i-hotel",
          to_item_id: "i-train",
          mode: "BUS",
          duration_minutes: 40,
          cost_minor: "20000",
          cost_currency: "VND",
        },
      ],
      backup_candidates: [
        {
          place_id: "pl-b2",
          title: "Central Cafe",
          leg_id: "leg-sgn",
          location: { lat: "10.7750", lon: "106.7000" },
        },
      ],
    };

    const swReq: TransportSwitchRequestDto = {
      from_item_id: "i-hotel",
      to_item_id: "i-train",
      planned_mode: "TAXI",
      new_mode: "BUS",
      realtime_quote_minor: "350000",
      realtime_quote_currency: "VND",
      inter_leg_booking_id: "bk-train",
    };
    const swPrev = previewTransportSwitchTs(ctx, swReq);
    expect(swPrev.duration_delta_minutes).toBe(25);
    expect(swPrev.cost_delta_vs_planned_minor_str).toBe("-130000");
    expect(swPrev.cost_delta_vs_realtime_quote_minor_str).toBe("-330000");
    expect(swPrev.resulting_conflicts.red_errors[0]!.details.encroachment_minutes).toBe(10);

    const swReqOk: TransportSwitchRequestDto = {
      ...swReq,
      confirm_hard_booking_detach: true,
      confirm_keep_needs_review: true,
    };
    const swApplied = applyTransportSwitchTs(ctx, swReqOk, previewTransportSwitchTs(ctx, swReqOk));
    expect(swApplied.updated_context.bookings).toEqual(ctx.bookings);

    const disReq = {
      trigger: "PLACE_CLOSED" as const,
      scope_leg_id: "leg-sgn",
      scope_day_index: 1,
      resume_after_utc: "2026-05-10T01:00:00Z",
      disrupted_item_id: "i-hotel",
      decisions: {
        item_actions: {
          "i-hotel": {
            action: "SWAP_WITH_BACKUP" as const,
            backup_place_id: "pl-b2",
            return_to_backup: true,
          },
        },
      },
    };
    const disPrev = previewDisruptionRecoveryTs(ctx, disReq);
    expect(disPrev.can_apply).toBe(true);
    const disApplied = applyDisruptionRecoveryTs(ctx, disReq, disPrev);
    expect(disApplied.updated_context.items[0]!.place_id).toBe("pl-b2");
    expect(disApplied.updated_context.items[1]).toEqual(ctx.items[1]);
  });
});


// ---------------------------------------------------------------------------
// Stage C — Shared Conformance Suite (`contracts/conformance/execution-v1.json`)
// ---------------------------------------------------------------------------

const REPO_ROOT = path.resolve(__dirname, "..", "..", "..");
const MOBILE_ROOT = path.resolve(__dirname, "..");
const CONFORMANCE_PATH = path.join(REPO_ROOT, "contracts", "conformance", "execution-v1.json");

const EXPECTED_TOP_KEYS = new Set([
  "fixture_version",
  "rule_set_version",
  "provenance",
  "jcs_hash_vectors",
  "effective_trip_state_vectors",
  "dst_resolution_vectors",
  "conflict_evaluation_vectors",
  "ripple_shift_vectors",
  "disruption_recovery_vectors",
  "transport_switch_vectors",
  "validation_and_bounds_vectors",
  "seeded_cross_language_parity_vectors",
]);

function deepCloneJson<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function sortByItemId<T extends { readonly item_id: string }>(arr: readonly T[]): T[] {
  return [...arr].sort((a, b) => (a.item_id < b.item_id ? -1 : a.item_id > b.item_id ? 1 : 0));
}

function captureErrorCode(fn: () => unknown): string {
  try {
    fn();
  } catch (err) {
    if (err instanceof ExecutionDomainErrorTs || err instanceof TimeDomainErrorTs) {
      return err.code;
    }
    throw err;
  }
  throw new Error("Expected domain error, but call succeeded.");
}

describe("R1.2-B1 Stage C — Shared execution-v1.json full cross-language parity", () => {
  const rawDoc = JSON.parse(fs.readFileSync(CONFORMANCE_PATH, "utf-8")) as Record<string, unknown>;

  it("loads execution-v1.json with exact expected sections and evaluates all 126 vectors without skips", () => {
    const actualKeys = new Set(Object.keys(rawDoc));
    expect(actualKeys).toEqual(EXPECTED_TOP_KEYS);
    expect(rawDoc.fixture_version).toBe("execution-conformance/v1");
    expect(rawDoc.rule_set_version).toBe(EXECUTION_RULE_SET_VERSION);

    let executed = 0;

    // 1. JCS hash parity vectors
    const jcsVecs = rawDoc.jcs_hash_vectors as Array<{
      name: string;
      payload: Record<string, unknown>;
      expected_jcs: string;
      expected_sha256: string;
    }>;
    expect(jcsVecs.length).toBeGreaterThanOrEqual(2);
    for (const v of jcsVecs) {
      expect(canonicalizeJcs(v.payload)).toBe(v.expected_jcs);
      expect(computeJcsSha256(v.payload)).toBe(v.expected_sha256);
      executed += 1;
    }

    // 2. Effective trip state vectors
    const stateVecs = rawDoc.effective_trip_state_vectors as Array<{
      name: string;
      input: {
        stored_state: "PLANNING" | "ACTIVE" | "COMPLETED";
        start_boundary_utc: string;
        end_boundary_utc: string;
        now_utc: string;
        device_timezone: string;
      };
      expected_state?: string;
      expected_error_code?: string;
    }>;
    expect(stateVecs.length).toBeGreaterThanOrEqual(9);
    for (const v of stateVecs) {
      if (v.expected_error_code) {
        expect(captureErrorCode(() => computeEffectiveTripStateTs(v.input))).toBe(
          v.expected_error_code
        );
      } else {
        expect(computeEffectiveTripStateTs(v.input)).toBe(v.expected_state);
      }
      executed += 1;
    }

    // 3. DST resolution vectors
    const dstVecs = rawDoc.dst_resolution_vectors as Array<{
      name: string;
      input: {
        local_date: string;
        local_time: string;
        iana_timezone: string;
        ambiguous_policy?: "REJECT" | "EARLIER" | "LATER";
        nonexistent_policy?: "REJECT" | "NEXT_VALID" | "SHIFT_FORWARD";
      };
      expected?: {
        utc_iso: string;
        local_date: string;
        local_time: string;
        offset_seconds: number;
        fold: 0 | 1;
      };
      expected_error_code?: string;
    }>;
    expect(dstVecs.length).toBeGreaterThanOrEqual(6);
    for (const v of dstVecs) {
      const inp = v.input;
      if (v.expected_error_code) {
        expect(
          captureErrorCode(() =>
            resolveLocalTimeTs(inp.local_date, inp.local_time, inp.iana_timezone, {
              ambiguous_policy: inp.ambiguous_policy ?? "REJECT",
              nonexistent_policy: inp.nonexistent_policy ?? "REJECT",
            })
          )
        ).toBe(v.expected_error_code);
      } else {
        const cand = resolveLocalTimeTs(inp.local_date, inp.local_time, inp.iana_timezone, {
          ambiguous_policy: inp.ambiguous_policy ?? "REJECT",
          nonexistent_policy: inp.nonexistent_policy ?? "REJECT",
        });
        expect({
          utc_iso: cand.utc_iso,
          local_date: cand.local_date,
          local_time: cand.local_time,
          offset_seconds: cand.offset_seconds,
          fold: cand.fold,
        }).toEqual(v.expected);
      }
      executed += 1;
    }

    // 4. Conflict evaluation vectors
    const conVecs = rawDoc.conflict_evaluation_vectors as Array<{
      name: string;
      context: ExecutionScheduleContextDto;
      expected: {
        red_errors: unknown[];
        yellow_warnings: unknown[];
        dismissed_warnings: unknown[];
        diagnostics: unknown[];
      };
    }>;
    expect(conVecs.length).toBeGreaterThanOrEqual(18);
    for (const v of conVecs) {
      const cloned = deepCloneJson(v.context);
      const res = evaluateScheduleConflictsTs(cloned);
      expect(cloned).toEqual(v.context);
      expect({
        red_errors: res.red_errors,
        yellow_warnings: res.yellow_warnings,
        dismissed_warnings: res.dismissed_warnings,
        diagnostics: res.diagnostics,
      }).toEqual(v.expected);

      // Device timezone invariance across Pacific extremes
      const resKiri = evaluateScheduleConflictsTs({
        ...v.context,
        device_timezone: "Pacific/Kiritimati",
      });
      const resPago = evaluateScheduleConflictsTs({
        ...v.context,
        device_timezone: "Pacific/Pago_Pago",
      });
      expect(resKiri).toEqual(resPago);
      executed += 1;
    }

    // 5. Ripple Shift vectors
    const ripVecs = rawDoc.ripple_shift_vectors as Array<{
      name: string;
      context: ExecutionScheduleContextDto;
      request: RippleShiftRequestDto;
      apply_override?: {
        context?: ExecutionScheduleContextDto;
        request?: RippleShiftRequestDto;
        tamper_hash?: string;
      } | null;
      expected_preview_error_code?: string;
      expected_preview?: Record<string, unknown>;
      expected_apply?: {
        expected_error_code?: string;
        preview_input_hash?: string;
        proposed_effects?: unknown[];
        updated_items?: Array<Record<string, unknown> & { readonly item_id: string }>;
      };
    }>;
    expect(ripVecs.length).toBeGreaterThanOrEqual(28);
    for (const v of ripVecs) {
      const clonedCtx = deepCloneJson(v.context);
      const clonedReq = deepCloneJson(v.request);
      if (v.expected_preview_error_code) {
        expect(captureErrorCode(() => previewRippleShiftTs(clonedCtx, clonedReq))).toBe(
          v.expected_preview_error_code
        );
        expect(clonedCtx).toEqual(v.context);
        executed += 1;
        continue;
      }
      const prev = previewRippleShiftTs(clonedCtx, clonedReq);
      expect(prev).toEqual(v.expected_preview);
      // Deterministic repeat preview
      expect(previewRippleShiftTs(clonedCtx, clonedReq)).toEqual(v.expected_preview);
      expect(clonedCtx).toEqual(v.context);
      expect(clonedReq).toEqual(v.request);

      const ov = v.apply_override ?? {};
      const applyCtx = deepCloneJson(ov.context ?? v.context);
      const applyCtxSnap = deepCloneJson(applyCtx);
      const applyReq = deepCloneJson(ov.request ?? v.request);
      const applyPrev = ov.tamper_hash ? { ...prev, preview_input_hash: ov.tamper_hash } : prev;
      const expApply = v.expected_apply!;
      if (expApply.expected_error_code) {
        expect(captureErrorCode(() => applyRippleShiftTs(applyCtx, applyReq, applyPrev))).toBe(
          expApply.expected_error_code
        );
        expect(applyCtx).toEqual(applyCtxSnap);
      } else {
        const applied = applyRippleShiftTs(applyCtx, applyReq, applyPrev);
        expect(applyCtx).toEqual(applyCtxSnap);
        expect(applied.preview_input_hash).toBe(expApply.preview_input_hash);
        expect(applied.proposed_effects).toEqual(expApply.proposed_effects);
        expect(applied.updated_context.items.map((it) => it.item_id)).toEqual(
          expApply.updated_items!.map((it) => it.item_id)
        );
        expect(
          serializeContextCanonicalTs(
            applied.updated_context,
            normalizeWarningSettingsTs(applyCtx.warning_settings),
            applyCtx.tzdb_version ?? "iana-2026f"
          ).items
        ).toEqual(sortByItemId(expApply.updated_items!));
      }
      executed += 1;
    }

    // 6. Disruption Recovery vectors
    const disVecs = rawDoc.disruption_recovery_vectors as Array<{
      name: string;
      context: ExecutionScheduleContextDto;
      request: DisruptionRecoveryRequestDto;
      expected_preview_error_code?: string;
      expected_preview?: Record<string, unknown>;
      expected_apply?: {
        expected_error_code?: string;
        preview_input_hash?: string;
        proposed_effects?: unknown[];
        updated_items?: Array<Record<string, unknown> & { readonly item_id: string }>;
      };
    }>;
    expect(disVecs.length).toBeGreaterThanOrEqual(14);
    for (const v of disVecs) {
      const clonedCtx = deepCloneJson(v.context);
      if (v.expected_preview_error_code) {
        expect(captureErrorCode(() => previewDisruptionRecoveryTs(clonedCtx, v.request))).toBe(
          v.expected_preview_error_code
        );
        expect(clonedCtx).toEqual(v.context);
        executed += 1;
        continue;
      }
      const prev = previewDisruptionRecoveryTs(clonedCtx, v.request);
      expect(prev).toEqual(v.expected_preview);
      expect(clonedCtx).toEqual(v.context);

      const expApply = v.expected_apply!;
      if (expApply.expected_error_code) {
        expect(captureErrorCode(() => applyDisruptionRecoveryTs(clonedCtx, v.request, prev))).toBe(
          expApply.expected_error_code
        );
        expect(clonedCtx).toEqual(v.context);
      } else {
        const applied = applyDisruptionRecoveryTs(clonedCtx, v.request, prev);
        expect(clonedCtx).toEqual(v.context);
        expect(applied.preview_input_hash).toBe(expApply.preview_input_hash);
        expect(applied.proposed_effects).toEqual(expApply.proposed_effects);
        expect(applied.updated_context.items.map((it) => it.item_id)).toEqual(
          expApply.updated_items!.map((it) => it.item_id)
        );
        expect(
          serializeContextCanonicalTs(
            applied.updated_context,
            normalizeWarningSettingsTs(clonedCtx.warning_settings),
            clonedCtx.tzdb_version ?? "iana-2026f"
          ).items
        ).toEqual(sortByItemId(expApply.updated_items!));
      }
      executed += 1;
    }

    // 7. Transport Switch vectors
    const trnVecs = rawDoc.transport_switch_vectors as Array<{
      name: string;
      context: ExecutionScheduleContextDto;
      request: TransportSwitchRequestDto;
      expected_preview_error_code?: string;
      expected_preview?: Record<string, unknown>;
      expected_apply?: {
        expected_error_code?: string;
        preview_input_hash?: string;
        proposed_effects?: unknown[];
        updated_items?: Array<Record<string, unknown> & { readonly item_id: string }>;
      };
    }>;
    expect(trnVecs.length).toBeGreaterThanOrEqual(11);
    for (const v of trnVecs) {
      const clonedCtx = deepCloneJson(v.context);
      if (v.expected_preview_error_code) {
        expect(captureErrorCode(() => previewTransportSwitchTs(clonedCtx, v.request))).toBe(
          v.expected_preview_error_code
        );
        expect(clonedCtx).toEqual(v.context);
        executed += 1;
        continue;
      }
      const prev = previewTransportSwitchTs(clonedCtx, v.request);
      expect(prev).toEqual(v.expected_preview);
      expect(clonedCtx).toEqual(v.context);

      const expApply = v.expected_apply!;
      if (expApply.expected_error_code) {
        expect(captureErrorCode(() => applyTransportSwitchTs(clonedCtx, v.request, prev))).toBe(
          expApply.expected_error_code
        );
        expect(clonedCtx).toEqual(v.context);
      } else {
        const applied = applyTransportSwitchTs(clonedCtx, v.request, prev);
        expect(clonedCtx).toEqual(v.context);
        expect(applied.preview_input_hash).toBe(expApply.preview_input_hash);
        expect(applied.proposed_effects).toEqual(expApply.proposed_effects);
        expect(applied.updated_context.items.map((it) => it.item_id)).toEqual(
          expApply.updated_items!.map((it) => it.item_id)
        );
        expect(
          serializeContextCanonicalTs(
            applied.updated_context,
            normalizeWarningSettingsTs(clonedCtx.warning_settings),
            clonedCtx.tzdb_version ?? "iana-2026f"
          ).items
        ).toEqual(sortByItemId(expApply.updated_items!));
      }
      executed += 1;
    }

    // 8. Validation and boundary vectors
    const valVecs = rawDoc.validation_and_bounds_vectors as Array<{
      name: string;
      context: ExecutionScheduleContextDto;
      expected_valid?: boolean;
      expected_error_code?: string;
    }>;
    expect(valVecs.length).toBeGreaterThanOrEqual(13);
    for (const v of valVecs) {
      if (v.expected_valid) {
        const res = evaluateScheduleConflictsTs(v.context);
        expect(res.red_errors).toEqual([]);
      } else {
        expect(captureErrorCode(() => evaluateScheduleConflictsTs(v.context))).toBe(
          v.expected_error_code
        );
      }
      executed += 1;
    }

    // 9. Seeded cross-language randomized parity vectors (exact preview + hash parity)
    const seedVecs = rawDoc.seeded_cross_language_parity_vectors as Array<{
      name: string;
      operation: "RIPPLE_SHIFT" | "DISRUPTION_RECOVERY";
      context: ExecutionScheduleContextDto;
      request: RippleShiftRequestDto | DisruptionRecoveryRequestDto;
      expected_preview: Record<string, unknown>;
    }>;
    expect(seedVecs.length).toBe(20);
    for (const v of seedVecs) {
      if (v.operation === "RIPPLE_SHIFT") {
        expect(previewRippleShiftTs(v.context, v.request as RippleShiftRequestDto)).toEqual(
          v.expected_preview
        );
      } else if (v.operation === "DISRUPTION_RECOVERY") {
        expect(
          previewDisruptionRecoveryTs(v.context, v.request as DisruptionRecoveryRequestDto)
        ).toEqual(v.expected_preview);
      } else {
        throw new Error(`Unknown seeded operation: ${String(v.operation)}`);
      }
      executed += 1;
    }

    const expectedTotal = Object.values(rawDoc)
      .filter((val) => Array.isArray(val))
      .reduce((acc, arr) => acc + (arr as unknown[]).length, 0);
    expect(executed).toBe(expectedTotal);
    expect(executed).toBe(126);
  });

  it("enforces F1 (DST fold whole-visit), F2 (no relative-day clamping + seconds), and F3 (Day-Trip scope) invariants", () => {
    const conVecs = rawDoc.conflict_evaluation_vectors as Array<{
      name: string;
      context: ExecutionScheduleContextDto;
    }>;
    const ripVecs = rawDoc.ripple_shift_vectors as Array<{
      name: string;
      context: ExecutionScheduleContextDto;
      request: RippleShiftRequestDto;
    }>;
    const disVecs = rawDoc.disruption_recovery_vectors as Array<{
      name: string;
      context: ExecutionScheduleContextDto;
      request: DisruptionRecoveryRequestDto;
    }>;

    // F1: DST fold visit 01:45 EARLIER + 30m -> 05:45Z..06:15Z fails 01:30-01:50 window
    const foldCtx = conVecs.find(
      (v) => v.name === "dst_fold_visit_crosses_closing_time_place_closed"
    )!.context;
    const foldRes = evaluateScheduleConflictsTs(foldCtx);
    expect(foldRes.red_errors.map((r) => r.code)).toEqual(["PLACE_CLOSED"]);

    // F1 peak across fold = 5 real minutes
    const peakCtx = conVecs.find(
      (v) => v.name === "dst_fold_visit_contained_in_overnight_tail_with_5m_peak_overlap"
    )!.context;
    const peakRes = evaluateScheduleConflictsTs(peakCtx);
    expect(peakRes.red_errors).toEqual([]);
    expect(peakRes.yellow_warnings.map((y) => y.code)).toEqual(["PEAK_HOURS_OVERLAP"]);
    expect(peakRes.yellow_warnings[0]!.details.overlap_minutes).toBe(5);

    // F2: Positive & negative RELATIVE_DAY start overflows fail closed even with KEEP_NEEDS_REVIEW
    for (const vecName of [
      "ripple_relative_day_positive_start_overflow_blocks_keep_needs_review",
      "ripple_relative_day_negative_start_overflow_blocks_keep_needs_review",
    ]) {
      const vec = ripVecs.find((v) => v.name === vecName)!;
      const prev = previewRippleShiftTs(vec.context, vec.request);
      expect(prev.can_apply).toBe(false);
      expect(prev.blocking_reason_codes).toContain("UNREPRESENTABLE_RELATIVE_DAY_START");
      expect(prev.shifted_items).toEqual([]);
      expect(captureErrorCode(() => applyRippleShiftTs(vec.context, vec.request, prev))).toBe(
        "DECISION_REQUIRED"
      );
    }

    // F2: Representable start + end-only overflow preserves exact time, seconds, and undated fields
    const repVec = ripVecs.find(
      (v) =>
        v.name ===
        "ripple_relative_day_representable_start_end_overflow_keep_needs_review_preserves_seconds"
    )!;
    const repPrev = previewRippleShiftTs(repVec.context, repVec.request);
    expect(repPrev.can_apply).toBe(true);
    const repApplied = applyRippleShiftTs(repVec.context, repVec.request, repPrev);
    const upd = repApplied.updated_context.items[0]!;
    expect(upd.local_time).toBe("23:30:15");
    expect(upd.day_index).toBe(1);
    expect(upd.duration_minutes).toBe(60);
    expect(upd.local_date ?? null).toBeNull();
    expect(upd.start_utc ?? null).toBeNull();
    expect(upd.end_utc ?? null).toBeNull();
    expect(upd.schedule_status).toBe("NEEDS_REVIEW");
    expect(repApplied.resulting_conflicts.red_errors.map((r) => r.code)).toEqual([
      "DAY_BOUNDARY_OVERFLOW",
    ]);

    // F3: Foreign Day-Trip disrupted_item_id rejected with CROSS_SCOPE_REFERENCE & zero mutation
    const f3Vec = disVecs.find(
      (v) => v.name === "disruption_foreign_day_trip_disrupted_item_rejected_cross_scope"
    )!;
    const f3Snap = deepCloneJson(f3Vec.context);
    expect(captureErrorCode(() => previewDisruptionRecoveryTs(f3Snap, f3Vec.request))).toBe(
      "CROSS_SCOPE_REFERENCE"
    );
    expect(f3Snap).toEqual(f3Vec.context);
  });

  it("enforces F4 (empty vs null/omitted IDs), F5 (existing overnight), F6 (seconds anchor), and F7 (relative transport/swap) invariants", () => {
    const ripVecs = rawDoc.ripple_shift_vectors as Array<{
      name: string;
      context: ExecutionScheduleContextDto;
      request: RippleShiftRequestDto;
    }>;
    const disVecs = rawDoc.disruption_recovery_vectors as Array<{
      name: string;
      context: ExecutionScheduleContextDto;
      request: DisruptionRecoveryRequestDto;
    }>;
    const trnVecs = rawDoc.transport_switch_vectors as Array<{
      name: string;
      context: ExecutionScheduleContextDto;
      request: TransportSwitchRequestDto;
    }>;

    // F4: empty string scope_day_trip_id rejected (never widened), omitted/null widens, valid dt-nara isolates
    const f4EmptyVec = disVecs.find(
      (v) => v.name === "disruption_empty_scope_day_trip_id_rejected_cross_scope"
    )!;
    const f4Snap = deepCloneJson(f4EmptyVec.context);
    expect(captureErrorCode(() => previewDisruptionRecoveryTs(f4Snap, f4EmptyVec.request))).toBe(
      "CROSS_SCOPE_REFERENCE"
    );
    expect(f4Snap).toEqual(f4EmptyVec.context);

    // Omitted scope_day_trip_id key intentionally widens scope to include base-leg item
    const f4OmittedReq: DisruptionRecoveryRequestDto = {
      trigger: "DELAY",
      scope_leg_id: "leg-osa",
      scope_day_index: 1,
      resume_after_utc: "2026-05-10T01:30:00Z",
      delay_minutes: 10,
    };
    const f4OmittedPrev = previewDisruptionRecoveryTs(f4EmptyVec.context, f4OmittedReq);
    expect(f4OmittedPrev.can_apply).toBe(true);
    const f4OmittedApplied = applyDisruptionRecoveryTs(
      f4EmptyVec.context,
      f4OmittedReq,
      f4OmittedPrev
    );
    expect(
      f4OmittedApplied.updated_context.items.find((it) => it.item_id === "i-base-osa")!.local_time
    ).toBe("15:10:00");

    // Valid Day-Trip scope leaves base-leg item untouched at 15:00:00
    const f4DtReq: DisruptionRecoveryRequestDto = {
      ...f4OmittedReq,
      scope_day_trip_id: "dt-nara",
    };
    const f4DtPrev = previewDisruptionRecoveryTs(f4EmptyVec.context, f4DtReq);
    const f4DtApplied = applyDisruptionRecoveryTs(f4EmptyVec.context, f4DtReq, f4DtPrev);
    expect(
      f4DtApplied.updated_context.items.find((it) => it.item_id === "i-base-osa")!.local_time
    ).toBe("15:00:00");

    // Empty disrupted_item_id -> CROSS_SCOPE_REFERENCE; omitted/null -> INVALID_DISRUPTION_TRIGGER
    expect(
      captureErrorCode(() =>
        previewDisruptionRecoveryTs(f4EmptyVec.context, {
          trigger: "PLACE_CLOSED",
          scope_leg_id: "leg-osa",
          scope_day_index: 1,
          scope_day_trip_id: "dt-nara",
          resume_after_utc: "2026-05-10T01:30:00Z",
          disrupted_item_id: "",
        })
      )
    ).toBe("CROSS_SCOPE_REFERENCE");
    expect(
      captureErrorCode(() =>
        previewDisruptionRecoveryTs(f4EmptyVec.context, {
          trigger: "PLACE_CLOSED",
          scope_leg_id: "leg-osa",
          scope_day_index: 1,
          scope_day_trip_id: "dt-nara",
          resume_after_utc: "2026-05-10T01:30:00Z",
        })
      )
    ).toBe("INVALID_DISRUPTION_TRIGGER");

    // F5: Existing overnight RELATIVE_DAY shifted -30m produces no DAY_BOUNDARY_OVERFLOW; +30m still blocks
    const f5OvVec = ripVecs.find(
      (v) => v.name === "ripple_relative_day_existing_overnight_reduced_minus_30m_no_overflow"
    )!;
    const f5OvPrev = previewRippleShiftTs(f5OvVec.context, f5OvVec.request);
    expect(f5OvPrev.can_apply).toBe(true);
    expect(f5OvPrev.resulting_conflicts.red_errors).toEqual([]);
    const f5OvApplied = applyRippleShiftTs(f5OvVec.context, f5OvVec.request, f5OvPrev);
    const ovItem = f5OvApplied.updated_context.items[0]!;
    expect(ovItem.local_time).toBe("23:00:15");
    expect(ovItem.day_index).toBe(1);
    expect(ovItem.start_utc ?? null).toBeNull();
    expect(ovItem.end_utc ?? null).toBeNull();

    const f5OvUnrep = previewRippleShiftTs(f5OvVec.context, {
      anchor_item_id: "i-rel-ov",
      delta_minutes: 30,
      scope_leg_id: "leg-nyc",
      scope_day_index: 1,
    });
    expect(f5OvUnrep.can_apply).toBe(false);
    expect(f5OvUnrep.blocking_reason_codes).toContain("UNREPRESENTABLE_RELATIVE_DAY_START");

    // F6: RELATIVE_DAY anchor eligibility and conflict ordering compare complete local seconds
    const f6Vec = ripVecs.find(
      (v) => v.name === "ripple_relative_day_anchor_seconds_eligibility_before_equal_after"
    )!;
    const f6Base = evaluateScheduleConflictsTs(f6Vec.context);
    expect(f6Base.ordered_item_ids).toEqual(["i-before", "i-anchor", "i-equal", "i-after"]);
    const f6Prev = previewRippleShiftTs(f6Vec.context, f6Vec.request);
    expect(f6Prev.can_apply).toBe(true);
    expect(f6Prev.shifted_items.map((s) => s.item_id)).toEqual(["i-after", "i-anchor", "i-equal"]);
    const f6Applied = applyRippleShiftTs(f6Vec.context, f6Vec.request, f6Prev);
    const byId = Object.fromEntries(
      f6Applied.updated_context.items.map((it) => [it.item_id, it.local_time])
    );
    expect(byId).toEqual({
      "i-before": "10:00:05",
      "i-anchor": "10:10:45",
      "i-equal": "10:10:45",
      "i-after": "10:10:55",
    });

    // F7: Combined Transport Switch + Ripple on RELATIVE_DAY and delayed Backup swap fail closed
    const f7TrnVec = trnVecs.find(
      (v) =>
        v.name ===
        "transport_combined_ripple_unrepresentable_relative_day_blocks_confirm_keep_needs_review"
    )!;
    const f7TrnPrev = previewTransportSwitchTs(f7TrnVec.context, f7TrnVec.request);
    expect(f7TrnPrev.can_apply).toBe(false);
    expect(f7TrnPrev.blocking_reason_codes).toContain("UNREPRESENTABLE_RELATIVE_DAY_START");
    expect(
      captureErrorCode(() => applyTransportSwitchTs(f7TrnVec.context, f7TrnVec.request, f7TrnPrev))
    ).toBe("DECISION_REQUIRED");

    const f7DisVec = disVecs.find(
      (v) => v.name === "disruption_delay_unrepresentable_relative_day_backup_swap_blocked"
    )!;
    const f7DisPrev = previewDisruptionRecoveryTs(f7DisVec.context, f7DisVec.request);
    expect(f7DisPrev.can_apply).toBe(false);
    expect(f7DisPrev.blocking_reason_codes).toContain("UNREPRESENTABLE_RELATIVE_DAY_START");
    expect(
      captureErrorCode(() => applyDisruptionRecoveryTs(f7DisVec.context, f7DisVec.request, f7DisPrev))
    ).toBe("DECISION_REQUIRED");
  });

  it("enforces ASR-14 0 / 1 / 1,000 / 1,001 item bounds in TypeScript without truncation", () => {
    const makeCtx = (n: number): ExecutionScheduleContextDto => {
      const items: ExecutionScheduleItemDto[] = [];
      for (let i = 0; i < n; i += 1) {
        items.push({
          item_id: `ts-it-${String(i).padStart(4, "0")}`,
          title: `Item ${i}`,
          kind: "FREE_REST",
          fixity: "FLEXIBLE",
          leg_id: "leg-tyo",
          day_index: 1 + (i % 5),
          time_basis: "RELATIVE_DAY",
          iana_timezone: "Asia/Tokyo",
          local_time: "09:00:00",
          duration_minutes: 30,
        });
      }
      return {
        trip_id: "trip-bounds",
        plan_id: "plan-bounds",
        trip_currency: "JPY",
        tzdb_version: "iana-2026f",
        source_revisions: {
          trip_version: 1,
          plan_revision: 1,
          settings_revision: 1,
          item_revisions: {},
          booking_revisions: {},
          availability_revision: "avail-v1",
          travel_estimates_revision: "travel-v1",
        },
        legs: [
          {
            leg_id: "leg-tyo",
            city_code: "TYO",
            country_code: "JP",
            iana_timezone: "Asia/Tokyo",
            start_day: 1,
            end_day: 5,
          },
        ],
        items,
      };
    };

    expect(evaluateScheduleConflictsTs(makeCtx(0)).ordered_item_ids).toEqual([]);
    expect(evaluateScheduleConflictsTs(makeCtx(1)).red_errors).toEqual([]);
    expect(
      evaluateScheduleConflictsTs(makeCtx(MAX_SCHEDULE_ITEMS_PER_TRIP)).red_errors
    ).toEqual([]);
    expect(
      captureErrorCode(() => evaluateScheduleConflictsTs(makeCtx(MAX_SCHEDULE_ITEMS_PER_TRIP + 1)))
    ).toBe("SCHEDULE_ITEM_LIMIT_EXCEEDED");
  });
});

describe("R1.2-B1 Stage C — TypeScript Compiler AST dependency, purity, and acyclicity (B1-ARCH-01)", () => {
  const domainRoot = path.join(MOBILE_ROOT, "src", "domain");
  const scheduleAndTimeFiles = [
    path.join(domainRoot, "time", "index.ts"),
    path.join(domainRoot, "schedule", "types.ts"),
    path.join(domainRoot, "schedule", "conflicts.ts"),
    path.join(domainRoot, "schedule", "transforms.ts"),
    path.join(domainRoot, "schedule", "index.ts"),
  ];
  const allDomainFiles = [
    ...scheduleAndTimeFiles,
    path.join(domainRoot, "money", "index.ts"),
    path.join(domainRoot, "route", "index.ts"),
    path.join(domainRoot, "index.ts"),
  ];

  const FORBIDDEN_IMPORT_PREFIXES = [
    "react",
    "react-native",
    "expo",
    "@react-",
    "node:",
    "fs",
    "path",
    "crypto",
    "buffer",
    "process",
    "http",
    "https",
    "net",
    "os",
    "vm",
    "sqlite",
    "axios",
    "@/components",
    "@/features",
    "@/app",
    "@/theme",
    "@/tokens",
    "@/platform/storage",
    "@/platform/api",
  ];

  const FORBIDDEN_GLOBAL_IDENTIFIERS = new Set([
    "Buffer",
    "process",
    "require",
    "fetch",
    "window",
    "document",
    "localStorage",
    "sessionStorage",
    "global",
  ]);

  function resolveLocalTsFile(fromFile: string, specifier: string): string | null {
    if (!specifier.startsWith(".")) return null;
    const base = path.resolve(path.dirname(fromFile), specifier);
    for (const cand of [`${base}.ts`, path.join(base, "index.ts")]) {
      if (fs.existsSync(cand)) return cand;
    }
    return null;
  }

  it("proves via TS AST zero forbidden imports, zero ambient clocks/Node globals, and zero cycles", () => {
    const graph = new Map<string, Set<string>>();

    for (const filePath of allDomainFiles) {
      expect(fs.existsSync(filePath)).toBe(true);
      const sourceText = fs.readFileSync(filePath, "utf-8");
      const sf = ts.createSourceFile(filePath, sourceText, ts.ScriptTarget.Latest, true);
      const edges = new Set<string>();
      graph.set(filePath, edges);

      const isScheduleOrTime = scheduleAndTimeFiles.includes(filePath);

      const visit = (node: ts.Node): void => {
        // Check static import / export module specifiers
        if (
          (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) &&
          node.moduleSpecifier &&
          ts.isStringLiteral(node.moduleSpecifier)
        ) {
          const spec = node.moduleSpecifier.text;
          for (const bad of FORBIDDEN_IMPORT_PREFIXES) {
            if (spec === bad || spec.startsWith(`${bad}/`) || spec.startsWith(bad)) {
              throw new Error(`Forbidden import '${spec}' in ${path.relative(MOBILE_ROOT, filePath)}`);
            }
          }
          if (isScheduleOrTime && !spec.startsWith(".")) {
            throw new Error(
              `Schedule/time pure mirror must only import relative pure domain modules; found '${spec}' in ${path.relative(MOBILE_ROOT, filePath)}`
            );
          }
          const resolved = resolveLocalTsFile(filePath, spec);
          if (resolved && allDomainFiles.includes(resolved)) {
            edges.add(resolved);
          }
        }

        // Check dynamic import() or require() calls
        if (ts.isCallExpression(node)) {
          if (node.expression.kind === ts.SyntaxKind.ImportKeyword) {
            throw new Error(`Dynamic import() forbidden in ${path.relative(MOBILE_ROOT, filePath)}`);
          }
          if (ts.isIdentifier(node.expression) && node.expression.text === "require") {
            throw new Error(`require() forbidden in ${path.relative(MOBILE_ROOT, filePath)}`);
          }
          // Forbid Date.now() and Math.random() in schedule/time pure mirrors
          if (isScheduleOrTime && ts.isPropertyAccessExpression(node.expression)) {
            const obj = node.expression.expression;
            const prop = node.expression.name.text;
            if (ts.isIdentifier(obj) && obj.text === "Date" && prop === "now") {
              throw new Error(`Ambient Date.now() forbidden in ${path.relative(MOBILE_ROOT, filePath)}`);
            }
            if (ts.isIdentifier(obj) && obj.text === "Math" && prop === "random") {
              throw new Error(
                `Non-deterministic Math.random() forbidden in ${path.relative(MOBILE_ROOT, filePath)}`
              );
            }
          }
        }

        // Forbid zero-arg `new Date()` ambient clock in schedule/time mirrors
        if (
          isScheduleOrTime &&
          ts.isNewExpression(node) &&
          ts.isIdentifier(node.expression) &&
          node.expression.text === "Date" &&
          (!node.arguments || node.arguments.length === 0)
        ) {
          throw new Error(`Ambient new Date() forbidden in ${path.relative(MOBILE_ROOT, filePath)}`);
        }

        // Forbid Node / browser globals in schedule/time mirrors (skip property names and type refs)
        if (isScheduleOrTime && ts.isIdentifier(node) && FORBIDDEN_GLOBAL_IDENTIFIERS.has(node.text)) {
          const parent = node.parent;
          const isPropertyName =
            (ts.isPropertyAccessExpression(parent) && parent.name === node) ||
            (ts.isPropertyAssignment(parent) && parent.name === node) ||
            (ts.isPropertySignature(parent) && parent.name === node);
          if (!isPropertyName) {
            throw new Error(
              `Forbidden global identifier '${node.text}' in ${path.relative(MOBILE_ROOT, filePath)}`
            );
          }
        }

        ts.forEachChild(node, visit);
      };

      visit(sf);
    }

    // DFS cycle check across the entire pure domain module graph
    const visiting = new Set<string>();
    const visited = new Set<string>();
    const dfs = (node: string, stack: string[]): void => {
      visiting.add(node);
      stack.push(node);
      for (const nxt of graph.get(node) ?? []) {
        if (visiting.has(nxt)) {
          const cycle = [...stack.slice(stack.indexOf(nxt)), nxt]
            .map((p) => path.relative(domainRoot, p))
            .join(" -> ");
          throw new Error(`Import cycle detected in pure TS domain: ${cycle}`);
        }
        if (!visited.has(nxt)) dfs(nxt, stack);
      }
      stack.pop();
      visiting.delete(node);
      visited.add(node);
    };
    for (const node of allDomainFiles) {
      if (!visited.has(node)) dfs(node, []);
    }
  });
});

describe("R1.2-B1 Stage C — Hermes compiler (hermesc) & Node-global-free VM runtime proof", () => {
  it("compiles the pure domain bundle to Hermes bytecode and executes AC-06.1/AC-06.2 with zero Node globals", () => {
    const pureClosureRel = [
      "src/platform/security/primitives.ts",
      "src/platform/sync/cursor.ts",
      "src/domain/money/index.ts",
      "src/domain/time/index.ts",
      "src/domain/route/index.ts",
      "src/domain/schedule/types.ts",
      "src/domain/schedule/conflicts.ts",
      "src/domain/schedule/transforms.ts",
      "src/domain/schedule/index.ts",
      "src/domain/index.ts",
    ];

    const resolveModuleId = (fromRel: string, spec: string): string => {
      if (spec.startsWith("@/")) {
        const stripped = `src/${spec.slice(2)}`;
        for (const cand of [`${stripped}.ts`, `${stripped}/index.ts`]) {
          if (pureClosureRel.includes(cand)) return cand;
        }
      } else if (spec.startsWith(".")) {
        const base = path
          .posix.normalize(path.posix.join(path.posix.dirname(fromRel), spec))
          .replace(/\\/g, "/");
        for (const cand of [`${base}.ts`, `${base}/index.ts`]) {
          if (pureClosureRel.includes(cand)) return cand;
        }
      }
      throw new Error(`Unmapped or external module '${spec}' required by '${fromRel}'`);
    };

    // Transpile via the exact Expo/Hermes Babel preset (`babel-preset-expo`) with inline
    // helpers (`enableBabelRuntime: false`) so zero external runtime or Node imports exist.
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const babel = require("@babel/core") as {
      transformSync: (
        code: string,
        opts: Record<string, unknown>
      ) => { code?: string | null } | null;
    };

    const moduleDefs: string[] = [];
    for (const rel of pureClosureRel) {
      const absPath = path.join(MOBILE_ROOT, rel);
      const src = fs.readFileSync(absPath, "utf-8");
      const transformed = babel.transformSync(src, {
        filename: absPath,
        babelrc: false,
        configFile: false,
        sourceMaps: false,
        ast: false,
        compact: true,
        presets: [
          [
            "babel-preset-expo",
            {
              enableBabelRuntime: false,
              jsxRuntime: "automatic",
            },
          ],
        ],
        caller: {
          name: "metro",
          platform: "android",
          engine: "hermes",
          isDev: false,
        },
      });
      if (!transformed?.code) {
        throw new Error(`Babel transform returned empty code for ${rel}`);
      }
      // Rewrite static require("...") calls to canonical pure-closure IDs
      const rewritten = transformed.code.replace(
        /require\((["'])([^"']+)\1\)/g,
        (_match, _quote: string, spec: string) => {
          const targetId = resolveModuleId(rel, spec);
          return `__tpRequire(${JSON.stringify(targetId)})`;
        }
      );
      moduleDefs.push(
        `${JSON.stringify(rel)}: function(exports, module, __tpRequire) {\n${rewritten}\n}`
      );
    }

    const bundleSource = `
(function() {
  var __modules = {\n${moduleDefs.join(",\n")}\n  };
  var __cache = Object.create(null);
  function __tpRequire(id) {
    if (__cache[id]) return __cache[id].exports;
    if (!__modules[id]) throw new Error("Missing pure module: " + id);
    var mod = { exports: {} };
    __cache[id] = mod;
    __modules[id](mod.exports, mod, __tpRequire);
    return mod.exports;
  }
  return __tpRequire("src/domain/index.ts");
})();
`;

    // 1. Real Hermes compiler bytecode verification (`hermesc -emit-binary`)
    const hermescCandidates: Record<string, string> = {
      win32: path.join(
        MOBILE_ROOT,
        "node_modules",
        "react-native",
        "sdks",
        "hermesc",
        "win64-bin",
        "hermesc.exe"
      ),
      linux: path.join(
        MOBILE_ROOT,
        "node_modules",
        "react-native",
        "sdks",
        "hermesc",
        "linux64-bin",
        "hermesc"
      ),
      darwin: path.join(
        MOBILE_ROOT,
        "node_modules",
        "react-native",
        "sdks",
        "hermesc",
        "osx-bin",
        "hermesc"
      ),
    };
    const hermescPath = hermescCandidates[process.platform];
    expect(hermescPath && fs.existsSync(hermescPath)).toBe(true);

    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "tp-hermes-domain-"));
    try {
      const jsPath = path.join(tmpDir, "pure-domain-bundle.js");
      const hbcPath = path.join(tmpDir, "pure-domain-bundle.hbc");
      fs.writeFileSync(jsPath, bundleSource, "utf-8");
      const res = spawnSync(hermescPath!, ["-emit-binary", "-out", hbcPath, jsPath], {
        encoding: "utf-8",
      });
      expect(res.error).toBeUndefined();
      if (res.status !== 0) {
        throw new Error(`hermesc exited ${res.status}: ${res.stderr || res.stdout}`);
      }
      expect(res.status).toBe(0);
      const hbcStat = fs.statSync(hbcPath);
      expect(hbcStat.size).toBeGreaterThan(10_000);
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }

    // 2. Node-global-stripped VM execution proof (ZERO Buffer/process/require/global/crypto/fetch)
    const pureSandbox = vm.createContext({
      Intl,
      Math,
      Date,
      JSON,
      Object,
      Array,
      Map,
      Set,
      BigInt,
      Number,
      String,
      Boolean,
      Error,
      TypeError,
      RangeError,
      RegExp,
      Uint8Array,
      Uint32Array,
      Int16Array,
      Int32Array,
      DataView,
      ArrayBuffer,
      Symbol,
      encodeURIComponent,
      decodeURIComponent,
      isFinite,
      isNaN,
      parseInt,
      parseFloat,
    });
    const domainExports = vm.runInContext(bundleSource, pureSandbox) as {
      computeEffectiveTripStateTs: typeof computeEffectiveTripStateTs;
      evaluateScheduleConflictsTs: typeof evaluateScheduleConflictsTs;
      previewRippleShiftTs: typeof previewRippleShiftTs;
      applyRippleShiftTs: typeof applyRippleShiftTs;
      previewDisruptionRecoveryTs: typeof previewDisruptionRecoveryTs;
      previewTransportSwitchTs: typeof previewTransportSwitchTs;
    };

    const doc = JSON.parse(fs.readFileSync(CONFORMANCE_PATH, "utf-8")) as {
      ripple_shift_vectors: Array<{
        name: string;
        context: ExecutionScheduleContextDto;
        request: RippleShiftRequestDto;
        expected_preview: Record<string, unknown>;
      }>;
      transport_switch_vectors: Array<{
        name: string;
        context: ExecutionScheduleContextDto;
        request: TransportSwitchRequestDto;
        expected_preview: Record<string, unknown>;
      }>;
    };

    const ac061 = doc.ripple_shift_vectors.find(
      (v) => v.name === "ac06_1_preview_30m_encroachment_blocked"
    )!;
    const ac062 = doc.transport_switch_vectors.find(
      (v) => v.name === "ac06_2_taxi_to_bus_exact_deltas_and_10m_lateness"
    )!;

    expect(
      domainExports.computeEffectiveTripStateTs({
        stored_state: "PLANNING",
        start_boundary_utc: "2026-05-10T13:00:00Z",
        end_boundary_utc: "2026-05-15T13:00:00Z",
        now_utc: "2026-05-10T13:00:00Z",
        device_timezone: "Pacific/Kiritimati",
      })
    ).toBe("ACTIVE");

    const vmAc061 = domainExports.previewRippleShiftTs(ac061.context, ac061.request);
    expect(vmAc061).toEqual(ac061.expected_preview);

    const vmAc062 = domainExports.previewTransportSwitchTs(ac062.context, ac062.request);
    expect(vmAc062).toEqual(ac062.expected_preview);
  }, 60_000);
});
