import {
  EXECUTION_RULE_SET_VERSION,
  ExecutionDomainErrorTs,
  TimeDomainErrorTs,
  computeEffectiveTripStateTs,
  evaluateScheduleConflictsTs,
  resolveLocalTimeTs,
  type ExecutionScheduleContextDto,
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
