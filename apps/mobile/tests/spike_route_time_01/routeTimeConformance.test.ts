import fs from "node:fs";
import path from "node:path";

import {
  type CandidateRouteDto,
  canonicalizeJcs,
  computeJcsSha256,
  evaluateDatelineTransitTs,
  probeLocalTimeTs,
  validateCandidateRouteTs,
} from "./routeTimePreview";

interface ConformanceDoc {
  fixture_version: string;
  jcs_preview_hash_vectors: Array<{
    name: string;
    payload: Record<string, unknown>;
    expected_jcs: string;
    expected_sha256: string;
  }>;
  route_validation_vectors: Array<{
    name: string;
    route: CandidateRouteDto;
    expected: {
      is_structurally_valid: boolean;
      is_complete_for_standard_finalize: boolean;
      estimate_status: "COMPLETE" | "INCOMPLETE_ESTIMATE";
      distinct_countries?: string[];
      country_reentry_warnings?: string[];
      total_allocated_nights?: number;
      expected_nights?: number;
      required_structural_error_prefixes?: string[];
    };
  }>;
  time_probe_vectors: Array<{
    name: string;
    local_date: string;
    local_time: string;
    iana_timezone: string;
    expected_status: "UNAMBIGUOUS" | "AMBIGUOUS_LOCAL_TIME" | "NONEXISTENT_LOCAL_TIME";
    expected_utc_candidates?: string[];
    expected_offset_seconds?: number[];
    expected_next_valid_utc?: string;
    expected_gap_duration_seconds?: number;
  }>;
  dateline_transit_vectors: Array<{
    name: string;
    departure: { local_date: string; local_time: string; iana_timezone: string };
    arrival: { local_date: string; local_time: string; iana_timezone: string };
    expected_elapsed_minutes: number;
    expected_local_calendar_day_delta: number;
    expected_badge: string;
  }>;
}

const FIXTURE_PATH = path.resolve(
  __dirname,
  "../../../../backend/tests/unit/spike_route_time_01/conformance_vectors_v1.json"
);

function loadConformanceDoc(): ConformanceDoc {
  return JSON.parse(fs.readFileSync(FIXTURE_PATH, "utf8")) as ConformanceDoc;
}

describe("ROUTE-01 & TIME-01 Python <-> TypeScript conformance (v1)", () => {
  const doc = loadConformanceDoc();

  test("produces byte-identical RFC 8785 JCS preview_input_hash digests across Python and TypeScript", () => {
    expect(doc.fixture_version).toBe("route-time-conformance/v1");
    for (const vec of doc.jcs_preview_hash_vectors) {
      expect(canonicalizeJcs(vec.payload)).toBe(vec.expected_jcs);
      expect(computeJcsSha256(vec.payload)).toBe(vec.expected_sha256);
    }
  });

  test("matches Python ROUTE-01 validation, N-1 continuity, duplicate-city rejection, and country re-entry warnings", () => {
    for (const vec of doc.route_validation_vectors) {
      const actual = validateCandidateRouteTs(vec.route);
      expect(actual.is_structurally_valid).toBe(vec.expected.is_structurally_valid);
      expect(actual.is_complete_for_standard_finalize).toBe(
        vec.expected.is_complete_for_standard_finalize
      );
      expect(actual.estimate_status).toBe(vec.expected.estimate_status);
      if (vec.expected.distinct_countries !== undefined) {
        expect(actual.distinct_countries).toEqual(vec.expected.distinct_countries);
      }
      if (vec.expected.country_reentry_warnings !== undefined) {
        expect(actual.country_reentry_warnings).toEqual(vec.expected.country_reentry_warnings);
      }
      if (vec.expected.total_allocated_nights !== undefined) {
        expect(actual.total_allocated_nights).toBe(vec.expected.total_allocated_nights);
        expect(actual.expected_nights).toBe(vec.expected.expected_nights);
      }
      for (const prefix of vec.expected.required_structural_error_prefixes ?? []) {
        expect(actual.structural_errors.some((err) => err.startsWith(prefix))).toBe(true);
      }
    }
  });

  test("matches Python TIME-01 DST gap/fold probing across hemispheres and non-whole-hour zones", () => {
    for (const vec of doc.time_probe_vectors) {
      const probe = probeLocalTimeTs(vec.local_date, vec.local_time, vec.iana_timezone);
      expect(probe.status).toBe(vec.expected_status);
      if (vec.expected_utc_candidates !== undefined) {
        expect(probe.candidates.map((c) => c.utc_iso)).toEqual(vec.expected_utc_candidates);
        expect(probe.candidates.map((c) => c.offset_seconds)).toEqual(vec.expected_offset_seconds);
      }
      if (vec.expected_next_valid_utc !== undefined) {
        expect(probe.next_valid_utc_iso).toBe(vec.expected_next_valid_utc);
        expect(probe.gap_duration_seconds).toBe(vec.expected_gap_duration_seconds);
      }
    }
  });

  test("matches Python TIME-01 International Date Line crossings (-1 day / +1 day)", () => {
    for (const vec of doc.dateline_transit_vectors) {
      const span = evaluateDatelineTransitTs({
        departure: vec.departure,
        arrival: vec.arrival,
      });
      expect(span.elapsed_minutes).toBe(vec.expected_elapsed_minutes);
      expect(span.local_calendar_day_delta).toBe(vec.expected_local_calendar_day_delta);
      expect(span.day_delta_badge).toBe(vec.expected_badge);
    }
  });
});
