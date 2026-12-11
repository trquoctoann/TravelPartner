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
