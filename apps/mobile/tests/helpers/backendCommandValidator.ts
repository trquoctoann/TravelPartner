/**
 * Host Jest test helper that feeds captured mobile `PendingOperationRecord` commands and
 * structural preview commands directly into the REAL Python backend canonicalizers
 * (`validate_and_canonicalize_r1_1_command`, `parse_and_canonicalize_candidate_structure_command`,
 * `parse_and_canonicalize_plan_structure_command`) to guarantee zero wire-contract drift.
 *
 * Test-only (under `apps/mobile/tests/`, never imported by `apps/mobile/src/`).
 */

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

import type { PendingOperationRecord } from "@/platform/sync/syncStore";

export interface BackendCommandValidationFailure {
  readonly index: number;
  readonly command_type: string;
  readonly entity_id: string;
  readonly error: string;
}

export interface BackendStructureValidationFailure {
  readonly index: number;
  readonly target_kind: "candidate_route" | "trip_plan";
  readonly error: string;
}

function resolveBackendPython(): { readonly pythonExe: string; readonly backendSrc: string } {
  const repoRoot = path.resolve(__dirname, "../../../..");
  const backendDir = path.join(repoRoot, "backend");
  const winPython = path.join(backendDir, ".venv", "Scripts", "python.exe");
  const posixPython = path.join(backendDir, ".venv", "bin", "python");
  const pythonExe = fs.existsSync(winPython)
    ? winPython
    : fs.existsSync(posixPython)
      ? posixPython
      : process.platform === "win32"
        ? "python"
        : "python3";
  return { pythonExe, backendSrc: path.join(backendDir, "src") };
}

const PYTHON_VALIDATOR_SCRIPT = `
import json
import sys
from uuid import UUID

from travel_partner.modules.exploration.application.structure_codec import (
    parse_and_canonicalize_candidate_structure_command,
)
from travel_partner.modules.itinerary.application.structure_codec import (
    parse_and_canonicalize_plan_structure_command,
)
from travel_partner.modules.sync.application.r1_1_handlers import (
    _domain_plan_to_stored,
    validate_and_canonicalize_r1_1_command,
)
from travel_partner.modules.sync.domain.entities import SyncCommandType
from travel_partner.modules.trips.domain.entities import Trip, TripMode, TripStatus

data = json.loads(sys.stdin.read())
cmd_failures = []
for idx, item in enumerate(data.get("commands", [])):
    try:
        cmd_type = SyncCommandType(item["command_type"])
        entity_id = UUID(item["entity_id"])
        base_version = item.get("base_version")
        raw_payload = item.get("payload") or {}
        validate_and_canonicalize_r1_1_command(
            command_type=cmd_type,
            entity_id=entity_id,
            base_version=base_version,
            raw_payload=raw_payload,
        )
    except Exception as exc:
        detail = getattr(exc, "detail", None)
        issues = getattr(exc, "validation_issues", None)
        msg = f"{type(exc).__name__}: {exc}"
        if detail or issues:
            msg = f"{msg} | detail={detail} | issues={issues}"
        cmd_failures.append(
            {
                "index": idx,
                "command_type": str(item.get("command_type")),
                "entity_id": str(item.get("entity_id")),
                "error": msg,
            }
        )

struct_failures = []
for idx, item in enumerate(data.get("structure_commands", [])):
    target_kind = item["target_kind"]
    try:
        if target_kind == "candidate_route":
            parse_and_canonicalize_candidate_structure_command(
                item["command"], field="body.command"
            )
        else:
            parse_and_canonicalize_plan_structure_command(
                item["command"], field="body.command"
            )
    except Exception as exc:
        detail = getattr(exc, "detail", None)
        issues = getattr(exc, "validation_issues", None)
        msg = f"{type(exc).__name__}: {exc}"
        if detail or issues:
            msg = f"{msg} | detail={detail} | issues={issues}"
        struct_failures.append(
            {
                "index": idx,
                "target_kind": target_kind,
                "error": msg,
            }
        )

print(json.dumps({"command_failures": cmd_failures, "structure_failures": struct_failures}))
`;

const CREATE_LIKE_COMMANDS = new Set([
  "route.create",
  "place.create_manual",
  "wishlist.upsert",
]);

/**
 * Validates every captured `PendingOperationRecord` from SQLite against the real FastAPI Python
 * backend canonicalizer (`extra="forbid"`).
 *
 * When a queued command has `baseVersion === null` strictly because it causally depends on an
 * earlier queued create/finalize command for the same entity (e.g. `budget.confirm_initial_baseline`
 * after `trip.start_known_route` or `route.set_anchor` after `route.create`), this verifies that
 * such an earlier creator exists in the queue and validates the command at its post-rebase
 * `base_version = 1`.
 */
export function assertAllPendingOperationsAcceptedByBackend(
  ops: readonly PendingOperationRecord[],
  extraStructureCommands: readonly {
    readonly targetKind: "candidate_route" | "trip_plan";
    readonly command: Record<string, unknown>;
  }[] = []
): void {
  const { pythonExe, backendSrc } = resolveBackendPython();

  const createdEntityKeys = new Set<string>();
  const latestVersionByEntity = new Map<string, number>();
  const wireCommands: Array<{
    readonly command_type: string;
    readonly entity_id: string;
    readonly base_version: number | null;
    readonly payload: Record<string, unknown>;
  }> = [];

  for (const op of ops) {
    const payload = JSON.parse(op.payloadJson) as Record<string, unknown>;
    const entityKey = `${op.entityType}:${op.entityId}`;
    let effectiveBaseVersion = op.baseVersion;

    if (effectiveBaseVersion === null) {
      const priorKnownVer = latestVersionByEntity.get(entityKey);
      if (priorKnownVer !== undefined && priorKnownVer >= 1) {
        // Sequential pending mutation on the same entity is rebased by SyncStore after the prior op ACKs.
        effectiveBaseVersion = priorKnownVer;
      } else if (!CREATE_LIKE_COMMANDS.has(op.commandType) && createdEntityKeys.has(entityKey)) {
        // Post-ACK causal rebase sets base_version >= 1 before upload.
        effectiveBaseVersion = 1;
      }
    }

    wireCommands.push({
      command_type: op.commandType,
      entity_id: op.entityId,
      base_version: effectiveBaseVersion,
      payload,
    });

    if (effectiveBaseVersion !== null) {
      latestVersionByEntity.set(entityKey, effectiveBaseVersion + 1);
    }

    // Record entities created by this operation so dependent offline ops can be validated at v1.
    if (op.commandType === "route.create") {
      createdEntityKeys.add(`candidate_route:${op.entityId}`);
      latestVersionByEntity.set(`candidate_route:${op.entityId}`, 1);
    } else if (op.commandType === "place.create_manual") {
      createdEntityKeys.add(`place:${op.entityId}`);
      latestVersionByEntity.set(`place:${op.entityId}`, 1);
    } else if (
      op.commandType === "wishlist.upsert" &&
      (effectiveBaseVersion === 0 || effectiveBaseVersion === null)
    ) {
      createdEntityKeys.add(`wishlist_item:${op.entityId}`);
      latestVersionByEntity.set(`wishlist_item:${op.entityId}`, 1);
    } else if (
      op.commandType === "trip.finalize_route" ||
      op.commandType === "trip.start_known_route"
    ) {
      if (typeof payload.plan_id === "string") {
        createdEntityKeys.add(`trip_plan:${payload.plan_id}`);
        latestVersionByEntity.set(`trip_plan:${payload.plan_id}`, 1);
      }
      if (typeof payload.budget_id === "string") {
        createdEntityKeys.add(`trip_budget:${payload.budget_id}`);
        latestVersionByEntity.set(`trip_budget:${payload.budget_id}`, 1);
      }
    } else if (op.commandType === "trip.return_to_exploring") {
      if (typeof payload.new_route_id === "string") {
        createdEntityKeys.add(`candidate_route:${payload.new_route_id}`);
        latestVersionByEntity.set(`candidate_route:${payload.new_route_id}`, 1);
      }
    }
  }

  const inputJson = JSON.stringify({
    commands: wireCommands,
    structure_commands: extraStructureCommands.map((item) => ({
      target_kind: item.targetKind,
      command: item.command,
    })),
  });

  const proc = spawnSync(pythonExe, ["-c", PYTHON_VALIDATOR_SCRIPT], {
    input: inputJson,
    encoding: "utf-8",
    env: {
      ...process.env,
      PYTHONPATH: process.env.PYTHONPATH
        ? `${backendSrc}${path.delimiter}${process.env.PYTHONPATH}`
        : backendSrc,
    },
  });

  if (proc.error) {
    throw new Error(`Failed to invoke backend Python canonicalizer: ${proc.error.message}`);
  }
  if (proc.status !== 0) {
    throw new Error(
      `Backend Python canonicalizer exited with code ${proc.status}:\nSTDOUT: ${proc.stdout}\nSTDERR: ${proc.stderr}`
    );
  }

  const parsed = JSON.parse(proc.stdout.trim()) as {
    readonly command_failures: BackendCommandValidationFailure[];
    readonly structure_failures: BackendStructureValidationFailure[];
  };

  expect(parsed.command_failures).toEqual([]);
  expect(parsed.structure_failures).toEqual([]);
}

function runBackendPythonJson<T>(script: string, input: unknown): T {
  const { pythonExe, backendSrc } = resolveBackendPython();
  const proc = spawnSync(pythonExe, ["-c", script], {
    input: JSON.stringify(input),
    encoding: "utf-8",
    env: {
      ...process.env,
      PYTHONPATH: process.env.PYTHONPATH
        ? `${backendSrc}${path.delimiter}${process.env.PYTHONPATH}`
        : backendSrc,
    },
  });
  if (proc.error) {
    throw new Error(`Failed to invoke backend Python runner: ${proc.error.message}`);
  }
  if (proc.status !== 0) {
    throw new Error(
      `Backend Python runner exited with code ${proc.status}:\nSTDOUT: ${proc.stdout}\nSTDERR: ${proc.stderr}`
    );
  }
  return JSON.parse(proc.stdout.trim()) as T;
}

const PYTHON_EXECUTION_FINALIZE_SCRIPT = `
import json
import sys
from datetime import datetime, timezone
from uuid import UUID, uuid4

from travel_partner.modules.exploration.domain.entities import (
    BoundaryPoint,
    CandidateDayTrip,
    CandidateMainStop,
    CandidateRoute,
    CandidateTransit,
)
from travel_partner.modules.exploration.domain.records import (
    StoredCandidateDayTrip,
    StoredCandidateRoute,
    StoredCandidateStop,
    StoredCandidateTransit,
    StoredRouteCostLine,
    transit_options_from_json,
)
from travel_partner.modules.finance.domain.money import (
    CURRENCY_REGISTRY_VERSION,
)
from travel_partner.modules.finance.domain.records import StoredFxRateSnapshot
from travel_partner.modules.itinerary.application.structure_codec import (
    parse_and_canonicalize_plan_decisions,
    parse_and_canonicalize_plan_structure_command,
)
from travel_partner.modules.itinerary.domain.entities import (
    BookingRecord,
    ScheduleItemRecord,
)
from travel_partner.modules.itinerary.domain.finalization import (
    RefinalizeDecisions,
    finalize_candidate_route,
    start_planning_from_known_route,
)
from travel_partner.modules.itinerary.domain.records import (
    StoredDayTripDestination,
    StoredInterLegTransit,
    StoredNeedsReviewEntry,
    StoredTripBoundaryTransit,
    StoredTripLeg,
    StoredTripPlan,
)
from travel_partner.modules.itinerary.domain.structure import (
    apply_structure_change,
    preview_structure_change,
)
from travel_partner.modules.sync.application.r1_1_handlers import (
    _domain_plan_to_stored,
    validate_and_canonicalize_r1_1_command,
)
from travel_partner.modules.sync.domain.entities import SyncCommandType
from travel_partner.modules.trips.domain.entities import Trip, TripMode, TripStatus

data = json.loads(sys.stdin.read())
now = datetime(2026, 12, 4, 6, 0, 0, tzinfo=timezone.utc)
route_raw = data["route_dto"]
trip_currency = data["trip_currency"]
plan_id = data["plan_id"]
is_known = bool(data.get("is_known_route_shortcut", False))

def _parse_boundary(raw):
    if not raw:
        return None
    return BoundaryPoint(
        location_code=raw["location_code"],
        country_code=raw["country_code"],
        timezone=raw["timezone"],
    )

route_uuid = UUID(route_raw["id"])
trip_uuid = UUID(route_raw["trip_id"])
owner_uuid = uuid4()

stops = tuple(
    StoredCandidateStop(
        id=uuid4(),
        route_id=route_uuid,
        stop_key=s["stop_key"],
        position=s.get("position", idx),
        city_code=s["city_code"],
        country_code=s["country_code"],
        timezone=s["timezone"],
        nights=int(s["nights"]),
        estimated_minor=int(s["estimated_minor"]) if s.get("estimated_minor") is not None else None,
        overlap_lodging_minor=int(s.get("overlap_lodging_minor") or 0),
        spend_tier=s.get("spend_tier"),
        notes=s.get("notes", ""),
    )
    for idx, s in enumerate(route_raw.get("main_stops", []))
)
transits = tuple(
    StoredCandidateTransit(
        id=uuid4(),
        route_id=route_uuid,
        transit_key=t["transit_key"],
        position=t.get("position", idx),
        from_stop_key=t["from_stop_key"],
        to_stop_key=t["to_stop_key"],
        status=t.get("status", "UNSPECIFIED"),
        options=transit_options_from_json(t.get("options", [])),
        selected_option_id=t.get("selected_option_id"),
        estimated_minor=int(t["estimated_minor"]) if t.get("estimated_minor") is not None else None,
        estimated_duration_minutes=t.get("estimated_duration_minutes"),
        overnight_kind=t.get("overnight_kind", "NONE"),
        overnight_nights=int(t.get("overnight_nights") or 0),
        included_in_main_ticket=bool(t.get("included_in_main_ticket", False)),
    )
    for idx, t in enumerate(route_raw.get("transits", []))
)
day_trips = tuple(
    StoredCandidateDayTrip(
        id=uuid4(),
        route_id=route_uuid,
        day_trip_key=d["day_trip_key"],
        base_stop_key=d["base_stop_key"],
        city_code=d["city_code"],
        country_code=d["country_code"],
        estimated_minor=int(d["estimated_minor"]) if d.get("estimated_minor") is not None else None,
        notes=d.get("notes", ""),
    )
    for d in route_raw.get("day_trips", [])
)
cost_lines = []
for cl in route_raw.get("cost_lines", []):
    fx = cl["fx_snapshot"]
    fx_snap = StoredFxRateSnapshot(
        id=uuid4(),
        trip_id=trip_uuid,
        scope_id=route_raw["scope_id"],
        owner_account_id=owner_uuid,
        snapshot_key=fx.get("snapshot_key", "fx-test"),
        base_currency=fx["base_currency"],
        quote_currency=fx["quote_currency"],
        rate=fx["rate"],
        source_type=fx.get("source_type", "MANUAL_OVERRIDE"),
        source_ref=fx.get("source_ref", "test"),
        observed_at_utc=now,
        rounding_mode=fx.get("rounding_mode", "ROUND_HALF_EVEN"),
        currency_registry_version=fx.get("currency_registry_version", CURRENCY_REGISTRY_VERSION),
        created_at=now,
    )
    cost_lines.append(
        StoredRouteCostLine(
            id=uuid4(),
            route_id=route_uuid,
            line_key=cl["line_key"],
            level=cl["level"],
            source_ref_id=cl["source_ref_id"],
            category=cl["category"],
            unit_basis=cl["unit_basis"],
            unit_amount_minor=int(cl["unit_amount_minor"]),
            unit_currency=cl["unit_currency"],
            currency_registry_version=cl.get("currency_registry_version", CURRENCY_REGISTRY_VERSION),
            fx_snapshot_id=fx_snap.id,
            fx_snapshot=fx_snap,
            days_applied=int(cl.get("days_applied", 1)),
            nights_applied=int(cl.get("nights_applied", 0)),
            room_capacity=int(cl.get("room_capacity", 2)),
            vehicle_capacity=int(cl.get("vehicle_capacity", 4)),
            trips_count=int(cl.get("trips_count", 1)),
            included_in_main_ticket=bool(cl.get("included_in_main_ticket", False)),
            country_code=cl.get("country_code"),
            is_reentry_surcharge=bool(cl.get("is_reentry_surcharge", False)),
            notes=cl.get("notes", ""),
        )
    )

stored_route = StoredCandidateRoute(
    id=route_uuid,
    trip_id=trip_uuid,
    scope_id=route_raw["scope_id"],
    owner_account_id=owner_uuid,
    title=route_raw["title"],
    notes=route_raw.get("notes", ""),
    is_anchor=bool(route_raw.get("is_anchor", True)),
    total_days=int(route_raw["total_days"]),
    expected_travelers=int(route_raw["expected_travelers"]),
    start_boundary=_parse_boundary(route_raw.get("start_boundary")),
    end_boundary=_parse_boundary(route_raw.get("end_boundary")),
    day_budget_contexts=tuple((int(d), str(s)) for d, s in route_raw.get("day_budget_contexts", [])),
    displaced_transits=(),
    source_plan_revision_id=route_raw.get("source_plan_revision_id"),
    version=int(route_raw.get("version", 1)),
    deleted_at=None,
    created_at=now,
    updated_at=now,
    main_stops=stops,
    transits=transits,
    day_trips=day_trips,
    cost_lines=tuple(cost_lines),
)

existing_plan_raw = data.get("existing_plan_dto")
existing_budget_raw = data.get("existing_budget_dto")
existing_stored_plan = None
existing_domain_plan = None
if existing_plan_raw is not None:
    ep_uuid = UUID(existing_plan_raw["id"])
    ep_legs = tuple(
        StoredTripLeg(
            id=uuid4(),
            plan_id=ep_uuid,
            leg_key=l["leg_key"],
            position=int(l.get("position", idx)),
            city_code=l["city_code"],
            country_code=l["country_code"],
            timezone=l["timezone"],
            start_day=int(l["start_day"]),
            end_day=int(l["end_day"]),
            nights=int(l["nights"]),
            started=bool(l.get("started", False)),
            estimated_minor=int(l["estimated_minor"]) if l.get("estimated_minor") is not None else None,
            source_stop_key=l.get("source_stop_key"),
        )
        for idx, l in enumerate(existing_plan_raw.get("legs", []))
    )
    ep_transits = tuple(
        StoredInterLegTransit(
            id=uuid4(),
            plan_id=ep_uuid,
            transit_key=t["transit_key"],
            position=int(t.get("position", idx)),
            from_leg_key=t["from_leg_key"],
            to_leg_key=t["to_leg_key"],
            status=t.get("status", "UNSPECIFIED"),
            options=transit_options_from_json(t.get("options", [])),
            selected_option_id=t.get("selected_option_id"),
            overnight_kind=t.get("overnight_kind", "NONE"),
            overnight_nights=int(t.get("overnight_nights") or 0),
            departure_day=int(t["departure_day"]) if t.get("departure_day") is not None else None,
            departure_minute_of_day=(
                int(t["departure_minute_of_day"])
                if t.get("departure_minute_of_day") is not None
                else None
            ),
            started=bool(t.get("started", False)),
            estimated_minor=int(t["estimated_minor"]) if t.get("estimated_minor") is not None else None,
            estimated_duration_minutes=t.get("estimated_duration_minutes"),
            included_in_main_ticket=bool(t.get("included_in_main_ticket", False)),
        )
        for idx, t in enumerate(existing_plan_raw.get("inter_leg_transits", []))
    )
    ep_boundaries = tuple(
        StoredTripBoundaryTransit(
            id=uuid4(),
            plan_id=ep_uuid,
            boundary_key=bt["boundary_key"],
            boundary_kind=bt["boundary_kind"],
            from_location_code=bt["from_location_code"],
            to_location_code=bt["to_location_code"],
            leg_key=bt["leg_key"],
            status=bt.get("status", "UNSPECIFIED"),
            options=(),
            selected_option_id=None,
            departure_day=int(bt["departure_day"]) if bt.get("departure_day") is not None else None,
        )
        for bt in existing_plan_raw.get("boundary_transits", [])
    )
    ep_day_trips = tuple(
        StoredDayTripDestination(
            id=uuid4(),
            plan_id=ep_uuid,
            day_trip_key=dt["day_trip_key"],
            base_leg_key=dt["base_leg_key"],
            city_code=dt["city_code"],
            country_code=dt["country_code"],
            scheduled_day=int(dt["scheduled_day"]) if dt.get("scheduled_day") is not None else None,
            return_minute_of_day=(
                int(dt["return_minute_of_day"])
                if dt.get("return_minute_of_day") is not None
                else None
            ),
            place_ids=tuple(dt.get("place_ids", [])),
            estimated_minor=int(dt["estimated_minor"]) if dt.get("estimated_minor") is not None else None,
            notes=dt.get("notes", ""),
        )
        for dt in existing_plan_raw.get("day_trips", [])
    )
    ep_bookings = tuple(
        BookingRecord(
            booking_id=bk["booking_id"],
            title=bk["title"],
            is_hard_booking=bool(bk["is_hard_booking"]),
            target_kind=bk["target_kind"],
            target_id=bk["target_id"],
            scheduled_day=int(bk["scheduled_day"]) if bk.get("scheduled_day") is not None else None,
            status=bk.get("status", "ACTIVE"),
        )
        for bk in existing_plan_raw.get("bookings", [])
    )
    ep_schedule_items = tuple(
        ScheduleItemRecord(
            item_id=it["item_id"],
            leg_id=it.get("leg_id"),
            day_trip_id=it.get("day_trip_id"),
            title=it["title"],
            day_index=int(it["day_index"]) if it.get("day_index") is not None else None,
            start_minute=int(it["start_minute"]),
            end_minute=int(it["end_minute"]),
            fixity=it["fixity"],
            booking_id=it.get("booking_id"),
            place_id=it.get("place_id"),
            participants=tuple(it.get("participants", ["owner"])),
            status=it.get("status", "SCHEDULED"),
        )
        for it in existing_plan_raw.get("schedule_items", [])
    )
    ep_needs_review = tuple(
        StoredNeedsReviewEntry(
            id=uuid4(),
            plan_id=ep_uuid,
            entry_key=nr.get("entry_key") or nr.get("entry_id"),
            source_kind=nr["source_kind"],
            source_id=nr["source_id"],
            reason=nr["reason"],
            original_target_id=nr["original_target_id"],
            resolution_status=nr.get("resolution_status", "OPEN"),
            resolved_at=None,
        )
        for nr in existing_plan_raw.get("needs_review", [])
    )
    src_route_raw = existing_plan_raw.get("source_candidate_route_id")
    existing_stored_plan = StoredTripPlan(
        id=ep_uuid,
        trip_id=trip_uuid,
        scope_id=route_raw["scope_id"],
        owner_account_id=owner_uuid,
        plan_revision=int(existing_plan_raw.get("plan_revision", 1)),
        plan_revision_id=existing_plan_raw.get("plan_revision_id")
        or f"{existing_plan_raw['id']}-rev-{existing_plan_raw.get('plan_revision', 1)}",
        rule_set_version=existing_plan_raw.get("rule_set_version", "route-01/v1"),
        total_days=int(existing_plan_raw["total_days"]),
        expected_travelers=int(existing_plan_raw.get("expected_travelers", 1)),
        start_boundary=_parse_boundary(existing_plan_raw.get("start_boundary")),
        end_boundary=_parse_boundary(existing_plan_raw.get("end_boundary")),
        day_budget_contexts=tuple(
            (int(d), str(s)) for d, s in existing_plan_raw.get("day_budget_contexts", [])
        ),
        wishlist_place_ids=tuple(existing_plan_raw.get("wishlist_place_ids", [])),
        bookings=ep_bookings,
        schedule_items=ep_schedule_items,
        source_candidate_route_id=UUID(src_route_raw) if src_route_raw else None,
        created_at=now,
        updated_at=now,
        legs=ep_legs,
        inter_leg_transits=ep_transits,
        boundary_transits=ep_boundaries,
        day_trips=ep_day_trips,
        needs_review=ep_needs_review,
        materialized_events=(),
    )
    ep_baseline_status = (
        existing_budget_raw.get("initial_target_budget_status", "UNSET")
        if existing_budget_raw is not None
        else "UNSET"
    )
    ep_baseline_minor = (
        int(existing_budget_raw["initial_target_budget_minor"])
        if existing_budget_raw is not None
        and existing_budget_raw.get("initial_target_budget_minor") is not None
        else None
    )
    ep_forecast_rev = (
        int(existing_budget_raw.get("forecast_revision", 1))
        if existing_budget_raw is not None
        else 1
    )
    existing_domain_plan = existing_stored_plan.to_domain(
        trip_state="PLANNING",
        baseline_status=ep_baseline_status,
        baseline_minor=ep_baseline_minor,
        forecast_revision=ep_forecast_rev,
    )

domain_route = stored_route.to_domain(trip_currency=trip_currency)
raw_decisions = data.get("refinalize_decisions") or []
decisions_obj = RefinalizeDecisions(
    hard_booking_actions=tuple((str(pair[0]), str(pair[1])) for pair in raw_decisions)
)
if is_known:
    raw_domain_plan = start_planning_from_known_route(domain_route, plan_id=plan_id)
else:
    raw_domain_plan = finalize_candidate_route(
        domain_route,
        plan_id=plan_id,
        existing_plan=existing_domain_plan,
        decisions=decisions_obj,
    )

fake_trip = Trip(
    id=trip_uuid,
    owner_account_id=owner_uuid,
    scope_id=route_raw["scope_id"],
    mode=TripMode.SOLO,
    status=TripStatus.PLANNING,
    title="Test Trip",
    destination_summary="",
    notes="",
    base_currency=trip_currency,
    currency_registry_version=CURRENCY_REGISTRY_VERSION,
    expected_travelers=stored_route.expected_travelers,
    start_timezone="UTC",
    end_timezone=None,
    start_at_utc=None,
    end_at_utc=None,
    version=2,
    deleted_at=None,
    created_at=now,
    updated_at=now,
)
stored_plan = _domain_plan_to_stored(
    domain_plan=raw_domain_plan,
    plan_uuid=UUID(plan_id),
    trip=fake_trip,
    source_route_id=route_uuid,
    created_at=now,
    now=now,
    existing_plan=existing_stored_plan,
)
domain_plan = stored_plan.to_domain(trip_state="PLANNING")

rollup = stored_route.rollup_cost(trip_currency=trip_currency)
forecast_total_minor = str(rollup.group_total_minor)
plan_changed = (
    existing_stored_plan is None
    or raw_domain_plan.plan_revision != existing_stored_plan.plan_revision
)
if existing_budget_raw is not None and not plan_changed:
    expected_baseline_status = existing_budget_raw.get("initial_target_budget_status", "UNSET")
    expected_baseline_minor = existing_budget_raw.get("initial_target_budget_minor")
    expected_forecast_rev = int(existing_budget_raw.get("forecast_revision", 1))
    expected_forecast_total = str(existing_budget_raw.get("current_forecast_total_minor", forecast_total_minor))
elif is_known:
    expected_baseline_status = "UNSET"
    expected_baseline_minor = None
    expected_forecast_rev = 1
    expected_forecast_total = forecast_total_minor
else:
    expected_baseline_status = "SET"
    if (
        existing_budget_raw is not None
        and existing_budget_raw.get("initial_target_budget_status") == "SET"
        and existing_budget_raw.get("initial_target_budget_minor") is not None
    ):
        expected_baseline_minor = str(existing_budget_raw["initial_target_budget_minor"])
    else:
        expected_baseline_minor = forecast_total_minor
    expected_forecast_rev = (
        int(existing_budget_raw.get("forecast_revision", 1)) + 1
        if existing_budget_raw is not None
        else 1
    )
    expected_forecast_total = forecast_total_minor

struct_result = None
queued_op = data.get("queued_structure_op")
if queued_op is not None:
    payload = queued_op["payload"]
    validate_and_canonicalize_r1_1_command(
        command_type=SyncCommandType(queued_op["command_type"]),
        entity_id=UUID(queued_op["entity_id"]),
        base_version=queued_op["base_version"],
        raw_payload=payload,
    )
    _, dom_cmd = parse_and_canonicalize_plan_structure_command(payload["command"])
    _, dom_dec = parse_and_canonicalize_plan_decisions(payload.get("decisions"))
    prev = preview_structure_change(
        domain_plan,
        dom_cmd,
        now_utc=now,
        rule_set_version=payload["rule_set_version"],
    )
    updated_plan = apply_structure_change(
        domain_plan,
        dom_cmd,
        prev,
        decisions=dom_dec,
        now_utc=now,
        current_rule_set_version=payload["rule_set_version"],
    )
    struct_result = {
        "backend_preview_input_hash": prev.preview_input_hash,
        "mobile_preview_input_hash": payload["preview_input_hash"],
        "resulting_plan_revision": updated_plan.plan_revision,
        "resulting_leg_keys": [l.leg_id for l in updated_plan.legs],
        "resulting_day_trips": [
            {
                "day_trip_key": dt.day_trip_id,
                "base_leg_key": dt.base_leg_id,
                "city_code": dt.city_code,
            }
            for dt in updated_plan.day_trips
        ],
    }

print(json.dumps({
    "plan_revision": domain_plan.plan_revision,
    "legs": [
        {
            "leg_key": l.leg_id,
            "city_code": l.city_code,
            "start_day": l.start_day,
            "end_day": l.end_day,
            "nights": l.nights,
            "source_stop_key": l.source_stop_id,
        }
        for l in domain_plan.legs
    ],
    "inter_leg_transits": [
        {
            "transit_key": t.transit_id,
            "from_leg_key": t.from_leg_id,
            "to_leg_key": t.to_leg_id,
            "departure_day": t.departure_day,
            "overnight_kind": t.overnight_kind,
            "overnight_nights": t.overnight_nights,
        }
        for t in domain_plan.inter_leg_transits
    ],
    "boundary_transits": [
        {
            "boundary_key": bt.boundary_transit_id,
            "boundary_kind": bt.boundary_kind,
            "from_location_code": bt.from_location_code,
            "to_location_code": bt.to_location_code,
            "leg_key": bt.leg_id,
        }
        for bt in sorted(domain_plan.boundary_transits, key=lambda x: x.boundary_kind)
    ],
    "day_trips": [
        {
            "day_trip_key": dt.day_trip_id,
            "base_leg_key": dt.base_leg_id,
            "city_code": dt.city_code,
        }
        for dt in domain_plan.day_trips
    ],
    "day_budget_contexts": [[d, s] for d, s in domain_plan.day_budget_contexts],
    "bookings": [
        {"booking_id": bk.booking_id, "status": bk.status, "target_id": bk.target_id}
        for bk in domain_plan.bookings
    ],
    "schedule_items": [
        {
            "item_id": it.item_id,
            "status": it.status,
            "leg_id": it.leg_id,
            "day_trip_id": it.day_trip_id,
            "day_index": it.day_index,
        }
        for it in domain_plan.schedule_items
    ],
    "needs_review_keys": [nr.entry_id for nr in domain_plan.needs_review],
    "wishlist_place_ids": list(domain_plan.wishlist_place_ids),
    "expected_budget": {
        "initial_target_budget_status": expected_baseline_status,
        "initial_target_budget_minor": expected_baseline_minor,
        "current_forecast_total_minor": expected_forecast_total,
        "forecast_revision": expected_forecast_rev,
    },
    "structure_execution": struct_result,
}))
`;

/**
 * Executes a CandidateRoute finalization or existing-plan re-finalization + any queued offline
 * `plan.structure.apply` edit on the REAL Python backend domain engine and asserts byte-for-byte
 * convergence of plan revision, topology, reconciled bookings/schedule_items/needs_review/wishlist,
 * overnight day ranges, boundaries, day_budget_contexts, finalized budget baseline/forecast, and
 * `preview_input_hash` (preventing `UNKNOWN_BASE_LEG` or hash drift on sync!).
 */
export function assertOfflineFinalizationAndQueuedEditConvergeOnBackend(params: {
  readonly routeDto: Readonly<Record<string, unknown>>;
  readonly tripCurrency: string;
  readonly offlinePlanWire: Readonly<Record<string, unknown>>;
  readonly offlineBudgetWire: Readonly<Record<string, unknown>>;
  readonly queuedStructureOp?: PendingOperationRecord | null;
  readonly isKnownRouteShortcut?: boolean;
  readonly existingPlanDto?: Readonly<Record<string, unknown>> | null;
  readonly existingBudgetDto?: Readonly<Record<string, unknown>> | null;
  readonly refinalizeDecisions?: ReadonlyArray<readonly [string, string]> | null;
}): void {
  const planId = String(params.offlinePlanWire.id ?? "");
  const backendResult = runBackendPythonJson<{
    readonly plan_revision: number;
    readonly legs: Array<Record<string, unknown>>;
    readonly inter_leg_transits: Array<Record<string, unknown>>;
    readonly boundary_transits: Array<Record<string, unknown>>;
    readonly day_trips: Array<Record<string, unknown>>;
    readonly day_budget_contexts: Array<[number, string]>;
    readonly bookings: Array<Record<string, unknown>>;
    readonly schedule_items: Array<Record<string, unknown>>;
    readonly needs_review_keys: string[];
    readonly wishlist_place_ids: string[];
    readonly expected_budget: {
      readonly initial_target_budget_status: string;
      readonly initial_target_budget_minor: string | null;
      readonly current_forecast_total_minor: string;
      readonly forecast_revision: number;
    };
    readonly structure_execution: {
      readonly backend_preview_input_hash: string;
      readonly mobile_preview_input_hash: string;
      readonly resulting_plan_revision: number;
      readonly resulting_leg_keys: string[];
      readonly resulting_day_trips: Array<Record<string, unknown>>;
    } | null;
  }>(PYTHON_EXECUTION_FINALIZE_SCRIPT, {
    route_dto: params.routeDto,
    trip_currency: params.tripCurrency,
    plan_id: planId,
    is_known_route_shortcut: Boolean(params.isKnownRouteShortcut),
    existing_plan_dto: params.existingPlanDto ?? null,
    existing_budget_dto: params.existingBudgetDto ?? null,
    refinalize_decisions: params.refinalizeDecisions ?? null,
    queued_structure_op: params.queuedStructureOp
      ? {
          command_type: params.queuedStructureOp.commandType,
          entity_id: params.queuedStructureOp.entityId,
          base_version: params.queuedStructureOp.baseVersion ?? 1,
          payload: JSON.parse(params.queuedStructureOp.payloadJson),
        }
      : null,
  });

  expect(params.offlinePlanWire.plan_revision).toBe(backendResult.plan_revision);

  const mobileLegs = ((params.offlinePlanWire.legs as Array<Record<string, unknown>>) ?? []).map(
    (l) => ({
      leg_key: l.leg_key,
      city_code: l.city_code,
      start_day: l.start_day,
      end_day: l.end_day,
      nights: l.nights,
      source_stop_key: l.source_stop_key,
    })
  );
  expect(mobileLegs).toEqual(backendResult.legs);

  const mobileTransits = (
    (params.offlinePlanWire.inter_leg_transits as Array<Record<string, unknown>>) ?? []
  ).map((t) => ({
    transit_key: t.transit_key,
    from_leg_key: t.from_leg_key,
    to_leg_key: t.to_leg_key,
    departure_day: t.departure_day,
    overnight_kind: t.overnight_kind,
    overnight_nights: t.overnight_nights,
  }));
  expect(mobileTransits).toEqual(backendResult.inter_leg_transits);

  const mobileBoundaries = (
    (params.offlinePlanWire.boundary_transits as Array<Record<string, unknown>>) ?? []
  ).map((bt) => ({
    boundary_key: bt.boundary_key,
    boundary_kind: bt.boundary_kind,
    from_location_code: bt.from_location_code,
    to_location_code: bt.to_location_code,
    leg_key: bt.leg_key,
  }));
  expect(mobileBoundaries).toEqual(backendResult.boundary_transits);

  const mobileDayTrips = (
    (params.offlinePlanWire.day_trips as Array<Record<string, unknown>>) ?? []
  ).map((dt) => ({
    day_trip_key: dt.day_trip_key,
    base_leg_key: dt.base_leg_key,
    city_code: dt.city_code,
  }));
  expect(mobileDayTrips).toEqual(backendResult.day_trips);

  expect(params.offlinePlanWire.day_budget_contexts).toEqual(backendResult.day_budget_contexts);

  const mobileBookings = (
    (params.offlinePlanWire.bookings as Array<Record<string, unknown>>) ?? []
  ).map((bk) => ({
    booking_id: bk.booking_id,
    status: bk.status,
    target_id: bk.target_id,
  }));
  expect(mobileBookings).toEqual(backendResult.bookings);

  const mobileScheduleItems = (
    (params.offlinePlanWire.schedule_items as Array<Record<string, unknown>>) ?? []
  ).map((it) => ({
    item_id: it.item_id,
    status: it.status,
    leg_id: it.leg_id ?? null,
    day_trip_id: it.day_trip_id ?? null,
    day_index: it.day_index ?? null,
  }));
  expect(mobileScheduleItems).toEqual(backendResult.schedule_items);

  const mobileNeedsReviewKeys = (
    (params.offlinePlanWire.needs_review as Array<Record<string, unknown>>) ?? []
  ).map((nr) => String(nr.entry_key ?? nr.entry_id ?? ""));
  expect(mobileNeedsReviewKeys).toEqual(backendResult.needs_review_keys);

  expect(params.offlinePlanWire.wishlist_place_ids ?? []).toEqual(backendResult.wishlist_place_ids);

  expect({
    initial_target_budget_status: params.offlineBudgetWire.initial_target_budget_status,
    initial_target_budget_minor: params.offlineBudgetWire.initial_target_budget_minor,
    current_forecast_total_minor: params.offlineBudgetWire.current_forecast_total_minor,
    forecast_revision: params.offlineBudgetWire.forecast_revision,
  }).toEqual(backendResult.expected_budget);

  if (params.queuedStructureOp) {
    expect(backendResult.structure_execution).not.toBeNull();
    expect(backendResult.structure_execution!.mobile_preview_input_hash).toBe(
      backendResult.structure_execution!.backend_preview_input_hash
    );
    expect(backendResult.structure_execution!.resulting_plan_revision).toBe(
      backendResult.plan_revision + 1
    );
  }
}

const PYTHON_EXECUTION_TRANSIT_SCRIPT = `
import json
import sys
from uuid import UUID

from travel_partner.modules.exploration.domain.records import transit_options_from_json
from travel_partner.modules.sync.application.r1_1_b3_handlers import _resolve_transit_option_pricing
from travel_partner.modules.sync.application.r1_1_handlers import (
    _domain_plan_to_stored,
    validate_and_canonicalize_r1_1_command,
)
from travel_partner.modules.sync.domain.entities import SyncCommandType
from travel_partner.modules.trips.domain.entities import Trip, TripMode, TripStatus

data = json.loads(sys.stdin.read())
payload = data["payload"]
canonical = validate_and_canonicalize_r1_1_command(
    command_type=SyncCommandType.PLAN_TRANSIT_SELECT_OPTION,
    entity_id=UUID(data["entity_id"]),
    base_version=int(data["base_version"]),
    raw_payload=payload,
)
provided = set(canonical["provided"])
opts = transit_options_from_json(list(canonical.get("options", [])))
selected_id = canonical.get("selected_option_id")
selected_opt = next((o for o in opts if o.option_id == selected_id), None)
if selected_opt is None:
    raise RuntimeError(f"Selected option {selected_id!r} not found")

explicit_est_provided = "estimated_minor" in provided
explicit_est_val = int(canonical["estimated_minor"]) if (explicit_est_provided and canonical["estimated_minor"] is not None) else None
next_included = bool(canonical["included_in_main_ticket"]) if "included_in_main_ticket" in provided else selected_opt.included_in_main_ticket
pricing = _resolve_transit_option_pricing(
    selected_opt=selected_opt,
    explicit_minor=explicit_est_val,
    explicit_minor_provided=explicit_est_provided,
    expected_travelers=int(data["expected_travelers"]),
    included_in_main_ticket=next_included,
)
duration = (
    canonical["estimated_duration_minutes"]
    if "estimated_duration_minutes" in provided
    else selected_opt.door_to_door_minutes
)
print(json.dumps({
    "group_total_minor": str(pricing.group_total_minor) if pricing.group_total_minor is not None else None,
    "unit_basis": pricing.unit_basis,
    "door_to_door_minutes": duration,
    "explicit_minor_provided": explicit_est_provided,
    "explicit_duration_provided": "estimated_duration_minutes" in provided,
}))
`;

/**
 * Executes a captured `plan.transit.select_option` command against real backend pricing &
 * door-to-door duration logic (`_resolve_transit_option_pricing` + `TransitOption.door_to_door_minutes`)
 * and verifies exact convergence with the mobile optimistic transit overlay.
 */
export function assertTransitOptionSelectionConvergesOnBackend(params: {
  readonly capturedOp: PendingOperationRecord;
  readonly expectedTravelers: number;
  readonly optimisticTransitWire: Readonly<Record<string, unknown>>;
}): {
  readonly groupTotalMinor: string | null;
  readonly unitBasis: string;
  readonly doorToDoorMinutes: number | null;
  readonly explicitMinorProvided: boolean;
  readonly explicitDurationProvided: boolean;
} {
  const payload = JSON.parse(params.capturedOp.payloadJson) as Record<string, unknown>;
  const res = runBackendPythonJson<{
    readonly group_total_minor: string | null;
    readonly unit_basis: string;
    readonly door_to_door_minutes: number | null;
    readonly explicit_minor_provided: boolean;
    readonly explicit_duration_provided: boolean;
  }>(PYTHON_EXECUTION_TRANSIT_SCRIPT, {
    entity_id: params.capturedOp.entityId,
    base_version: params.capturedOp.baseVersion ?? 1,
    payload,
    expected_travelers: params.expectedTravelers,
  });

  expect(String(params.optimisticTransitWire.estimated_minor ?? null)).toBe(
    String(res.group_total_minor ?? null)
  );
  expect(params.optimisticTransitWire.estimated_duration_minutes).toBe(res.door_to_door_minutes);

  return {
    groupTotalMinor: res.group_total_minor,
    unitBasis: res.unit_basis,
    doorToDoorMinutes: res.door_to_door_minutes,
    explicitMinorProvided: res.explicit_minor_provided,
    explicitDurationProvided: res.explicit_duration_provided,
  };
}

const PYTHON_EXECUTION_MATERIALIZE_SCRIPT = `
import json
import sys
from datetime import date, time
from uuid import UUID

from travel_partner.modules.itinerary.application.structure_codec import (
    parse_and_canonicalize_materialize_resolutions,
)
from travel_partner.modules.itinerary.domain.temporal import (
    FixedInstantEvent,
    MaterializationBlockedError,
    RelativeDayItem,
    apply_materialize_trip_dates,
    preview_materialize_trip_dates,
)
from travel_partner.modules.sync.application.r1_1_handlers import (
    _domain_plan_to_stored,
    validate_and_canonicalize_r1_1_command,
)
from travel_partner.modules.sync.domain.entities import SyncCommandType
from travel_partner.modules.trips.domain.entities import Trip, TripMode, TripStatus

data = json.loads(sys.stdin.read())
payload = data["payload"]
canonical = validate_and_canonicalize_r1_1_command(
    command_type=SyncCommandType.PLAN_DATES_MATERIALIZE,
    entity_id=UUID(data["entity_id"]),
    base_version=int(data["base_version"]),
    raw_payload=payload,
)
_, resolutions = parse_and_canonicalize_materialize_resolutions(canonical["resolutions"])
start_date = date.fromisoformat(canonical["trip_start_date"])
rel_items = tuple(
    RelativeDayItem(
        item_id=it["item_id"],
        title=it["title"],
        day_index=int(it["day_index"]),
        local_time=time.fromisoformat(it["local_time"]),
        leg_id=it.get("leg_id", "leg-1"),
        iana_timezone=it["timezone"],
        duration_minutes=int(it["duration_minutes"]),
        target_basis=it["target_basis"],
    )
    for it in data["relative_items"]
)
hard_bookings = tuple(
    FixedInstantEvent.from_local(
        event_id=hb["event_id"],
        title=hb["title"],
        local_date=date.fromisoformat(hb["original_local_date"]),
        local_time=time.fromisoformat(hb["original_local_time"]),
        iana_timezone=hb["original_timezone"],
    )
    for hb in data.get("existing_hard_bookings", [])
)

prev = preview_materialize_trip_dates(
    trip_start_date=start_date,
    total_days=int(data["total_days"]),
    relative_items=rel_items,
    existing_hard_bookings=hard_bookings,
    resolutions=resolutions,
)
events = apply_materialize_trip_dates(
    trip_start_date=start_date,
    total_days=int(data["total_days"]),
    relative_items=rel_items,
    preview=prev,
    existing_hard_bookings=hard_bookings,
    resolutions=resolutions,
    confirm_hard_booking_needs_review=bool(canonical["confirm_hard_booking_needs_review"]),
)
print(json.dumps({
    "unresolved_dst_item_ids": list(prev.unresolved_dst_item_ids),
    "hard_booking_conflict_ids": list(prev.hard_booking_conflict_ids),
    "out_of_range_item_ids": list(prev.out_of_range_item_ids),
    "can_apply_directly": prev.can_apply_directly,
    "applied_event_count": len(events),
}))
`;

/**
 * Executes a re-applied `plan.dates.materialize` operation against the real Python backend
 * `preview_materialize_trip_dates` + `apply_materialize_trip_dates` engine to confirm that
 * resolved DST choices & HardBooking confirmations apply cleanly with zero 422 rejections.
 */
export function assertMaterializationOpAppliesOnBackend(params: {
  readonly capturedOp: PendingOperationRecord;
  readonly totalDays: number;
  readonly relativeItems: readonly {
    readonly item_id: string;
    readonly title: string;
    readonly day_index: number;
    readonly local_time: string;
    readonly duration_minutes: number;
    readonly timezone: string;
    readonly target_basis: "FIXED_LOCAL" | "FIXED_INSTANT";
  }[];
  readonly existingHardBookings?: readonly {
    readonly event_id: string;
    readonly title: string;
    readonly utc_instant: string;
    readonly original_timezone: string;
    readonly original_local_date: string;
    readonly original_local_time: string;
    readonly duration_minutes: number;
  }[];
}): {
  readonly appliedEventCount: number;
  readonly unresolvedDstItemIds: readonly string[];
  readonly hardBookingConflictIds: readonly string[];
} {
  const payload = JSON.parse(params.capturedOp.payloadJson) as Record<string, unknown>;
  const res = runBackendPythonJson<{
    readonly unresolved_dst_item_ids: string[];
    readonly hard_booking_conflict_ids: string[];
    readonly out_of_range_item_ids: string[];
    readonly can_apply_directly: boolean;
    readonly applied_event_count: number;
  }>(PYTHON_EXECUTION_MATERIALIZE_SCRIPT, {
    entity_id: params.capturedOp.entityId,
    base_version: params.capturedOp.baseVersion ?? 1,
    payload,
    total_days: params.totalDays,
    relative_items: params.relativeItems,
    existing_hard_bookings: params.existingHardBookings ?? [],
  });

  expect(res.unresolved_dst_item_ids).toEqual([]);
  expect(res.out_of_range_item_ids).toEqual([]);
  expect(res.applied_event_count).toBe(params.relativeItems.length);
  return {
    appliedEventCount: res.applied_event_count,
    unresolvedDstItemIds: res.unresolved_dst_item_ids,
    hardBookingConflictIds: res.hard_booking_conflict_ids,
  };
}

const PYTHON_EXECUTION_TRANSIT_AND_STRUCTURE_SCRIPT = `
import asyncio
import json
import sys
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

from travel_partner.core.auth import Principal
from travel_partner.core.preview_tokens import PreviewTokenSigner
from travel_partner.modules.exploration.domain.records import (
    boundary_from_dict,
    transit_options_from_json,
)
from travel_partner.modules.itinerary.domain.records import (
    StoredDayTripDestination,
    StoredInterLegTransit,
    StoredTripBoundaryTransit,
    StoredTripLeg,
    StoredTripPlan,
)
from travel_partner.modules.sync.application.r1_1_b3_handlers import execute_r1_1_b3_sync_command
from travel_partner.modules.sync.application.r1_1_handlers import (
    validate_and_canonicalize_r1_1_command,
)
from travel_partner.modules.sync.domain.entities import SyncCommandType
from travel_partner.modules.trips.domain.entities import Trip, TripMode, TripStatus

data = json.loads(sys.stdin.read())
now = datetime(2026, 12, 9, 3, 30, tzinfo=timezone.utc)
plan_raw = data["initial_plan_dto"]
plan_uuid = UUID(plan_raw["id"])
trip_uuid = UUID(plan_raw["trip_id"])
owner_uuid = UUID("11111111-1111-4111-8111-111111111199")

stored_plan = StoredTripPlan(
    id=plan_uuid,
    trip_id=trip_uuid,
    scope_id=plan_raw["scope_id"],
    owner_account_id=owner_uuid,
    source_candidate_route_id=(
        UUID(plan_raw["source_candidate_route_id"])
        if plan_raw.get("source_candidate_route_id")
        else None
    ),
    plan_revision=int(plan_raw.get("plan_revision", 1)),
    plan_revision_id=str(plan_raw.get("plan_revision_id", f"{plan_uuid}-rev-1")),
    rule_set_version=str(plan_raw.get("rule_set_version", "route-rules/v1")),
    total_days=int(plan_raw["total_days"]),
    expected_travelers=int(plan_raw["expected_travelers"]),
    start_boundary=(
        boundary_from_dict(plan_raw["start_boundary"])
        if plan_raw.get("start_boundary")
        else None
    ),
    end_boundary=(
        boundary_from_dict(plan_raw["end_boundary"])
        if plan_raw.get("end_boundary")
        else None
    ),
    day_budget_contexts=tuple(
        (int(d), str(k)) for d, k in plan_raw.get("day_budget_contexts", [])
    ),
    created_at=now,
    updated_at=now,
    legs=tuple(
        StoredTripLeg(
            id=uuid4(),
            plan_id=plan_uuid,
            leg_key=l["leg_key"],
            position=int(l.get("position", idx)),
            city_code=l["city_code"],
            country_code=l["country_code"],
            timezone=l["timezone"],
            start_day=int(l["start_day"]),
            end_day=int(l["end_day"]),
            nights=int(l["nights"]),
            started=bool(l.get("started", False)),
            estimated_minor=(
                int(l["estimated_minor"]) if l.get("estimated_minor") is not None else None
            ),
            source_stop_key=l.get("source_stop_key"),
        )
        for idx, l in enumerate(plan_raw.get("legs", []))
    ),
    inter_leg_transits=tuple(
        StoredInterLegTransit(
            id=uuid4(),
            plan_id=plan_uuid,
            transit_key=t["transit_key"],
            position=int(t.get("position", idx)),
            from_leg_key=t["from_leg_key"],
            to_leg_key=t["to_leg_key"],
            status=t.get("status", "UNSPECIFIED"),
            options=transit_options_from_json(list(t.get("options", []))),
            selected_option_id=t.get("selected_option_id"),
            overnight_kind=t.get("overnight_kind", "NONE"),
            overnight_nights=int(t.get("overnight_nights") or 0),
            departure_day=t.get("departure_day"),
            departure_minute_of_day=t.get("departure_minute_of_day"),
            started=bool(t.get("started", False)),
            estimated_minor=(
                int(t["estimated_minor"]) if t.get("estimated_minor") is not None else None
            ),
            estimated_duration_minutes=t.get("estimated_duration_minutes"),
            included_in_main_ticket=bool(t.get("included_in_main_ticket", False)),
        )
        for idx, t in enumerate(plan_raw.get("inter_leg_transits", []))
    ),
    boundary_transits=tuple(
        StoredTripBoundaryTransit(
            id=uuid4(),
            plan_id=plan_uuid,
            boundary_key=bt["boundary_key"],
            boundary_kind=bt["boundary_kind"],
            from_location_code=bt["from_location_code"],
            to_location_code=bt["to_location_code"],
            leg_key=bt["leg_key"],
            status=bt.get("status", "UNSPECIFIED"),
            options=transit_options_from_json(list(bt.get("options", []))),
            selected_option_id=bt.get("selected_option_id"),
            departure_day=int(bt.get("departure_day", 1)),
        )
        for bt in plan_raw.get("boundary_transits", [])
    ),
    day_trips=tuple(
        StoredDayTripDestination(
            id=uuid4(),
            plan_id=plan_uuid,
            day_trip_key=d["day_trip_key"],
            base_leg_key=d["base_leg_key"],
            city_code=d["city_code"],
            country_code=d["country_code"],
            scheduled_day=d.get("scheduled_day"),
            return_minute_of_day=d.get("return_minute_of_day"),
            place_ids=tuple(d.get("place_ids", [])),
            estimated_minor=(
                int(d["estimated_minor"]) if d.get("estimated_minor") is not None else None
            ),
            notes=d.get("notes", ""),
        )
        for d in plan_raw.get("day_trips", [])
    ),
    bookings=(),
    schedule_items=(),
    needs_review=(),
    materialized_events=(),
    wishlist_place_ids=tuple(plan_raw.get("wishlist_place_ids", [])),
)

trip = Trip(
    id=trip_uuid,
    owner_account_id=owner_uuid,
    scope_id=plan_raw["scope_id"],
    mode=TripMode.SOLO,
    status=TripStatus.PLANNING,
    title="Parity Trip",
    destination_summary="Japan",
    notes="",
    base_currency=data.get("trip_currency", "JPY"),
    currency_registry_version="iso4217-subset/v1",
    expected_travelers=int(plan_raw["expected_travelers"]),
    start_timezone=None,
    end_timezone=None,
    start_at_utc=None,
    end_at_utc=None,
    version=2,
    deleted_at=None,
    created_at=now,
    updated_at=now,
)

class _StubItinerary:
    def __init__(self, plan):
        self.plan = plan
    async def get_plan_by_id(self, *, plan_id):
        return self.plan if self.plan.id == plan_id else None
    async def get_plan_by_id_for_update(self, *, plan_id):
        return self.plan if self.plan.id == plan_id else None
    async def upsert_plan_snapshot(self, candidate_plan, *, retired_at):
        self.plan = candidate_plan
        return candidate_plan
    async def upsert_plan_snapshot_with_diff(self, candidate_plan, *, retired_at):
        from travel_partner.modules.itinerary.domain.records import PlanSnapshotDiff
        self.plan = candidate_plan
        return PlanSnapshotDiff(
            plan=candidate_plan,
            changed_bookings=(),
            changed_schedule_items=(),
        )

class _StubFinance:
    async def get_budget_state_by_trip_id(self, *, trip_id):
        return None

class _StubSync:
    def __init__(self):
        self.seq = 100
    async def append_sync_change(self, **kwargs):
        self.seq += 1
        return SimpleNamespace(change_seq=self.seq)

class _StubUoW:
    def __init__(self, plan):
        self.itinerary = _StubItinerary(plan)
        self.finance = _StubFinance()
        self.sync = _StubSync()
    async def record_audit(self, **kwargs):
        return None
    async def enqueue_outbox(self, message):
        return None
    async def cancel_pending_outbox(self, **kwargs):
        return 0

async def _run():
    uow = _StubUoW(stored_plan)
    principal = Principal(
        subject="sub-parity",
        issuer="http://127.0.0.1:8001/auth/v1",
        scopes=frozenset({"authenticated"}),
        internal_account_id=str(owner_uuid),
    )
    signer = PreviewTokenSigner(secret_key=b"test-parity-secret-key-0123456789")

    transit_op = data["transit_op"]
    transit_canon = validate_and_canonicalize_r1_1_command(
        command_type=SyncCommandType.PLAN_TRANSIT_SELECT_OPTION,
        entity_id=plan_uuid,
        base_version=int(transit_op["base_version"]),
        raw_payload=transit_op["payload"],
    )
    await execute_r1_1_b3_sync_command(
        domain_uow=uow,
        auth_principal=principal,
        trip=trip,
        command_type=SyncCommandType.PLAN_TRANSIT_SELECT_OPTION,
        entity_id=plan_uuid,
        base_version=int(transit_op["base_version"]),
        operation_id=transit_op["operation_id"],
        device_id="dev-parity",
        canonical_payload=transit_canon,
        now=now,
        request_id="req-parity-1",
        correlation_id="corr-parity-1",
        ctx=SimpleNamespace(trip=None, affected_entities=None),
        preview_signer=signer,
    )
    after_transit_dto = uow.itinerary.plan.to_sync_dto()

    struct_op = data.get("structure_op")
    after_struct_rev = None
    if struct_op is not None:
        from travel_partner.core.errors import AppError
        struct_canon = validate_and_canonicalize_r1_1_command(
            command_type=SyncCommandType.PLAN_STRUCTURE_APPLY,
            entity_id=plan_uuid,
            base_version=int(struct_op["base_version"]),
            raw_payload=struct_op["payload"],
        )
        try:
            await execute_r1_1_b3_sync_command(
                domain_uow=uow,
                auth_principal=principal,
                trip=trip,
                command_type=SyncCommandType.PLAN_STRUCTURE_APPLY,
                entity_id=plan_uuid,
                base_version=int(struct_op["base_version"]),
                operation_id=struct_op["operation_id"],
                device_id="dev-parity",
                canonical_payload=struct_canon,
                now=now,
                request_id="req-parity-2",
                correlation_id="corr-parity-2",
                ctx=SimpleNamespace(trip=None, affected_entities=None),
                preview_signer=signer,
            )
        except AppError as exc:
            from travel_partner.modules.itinerary.domain.structure import _plan_snapshot_for_hash
            raise RuntimeError(
                f"AppError {exc.code}: {exc.detail} | blocking={exc.extensions.get('blocking_reasons')} "
                f"| req_hash={struct_canon.get('preview_input_hash')} "
                f"| backend_hash={(exc.extensions.get('impact_preview') or {}).get('preview_input_hash')} "
                f"| backend_rev={exc.extensions.get('current_plan_revision')} vs req_base={struct_op['base_version']} "
                f"| backend_snap={json.dumps(_plan_snapshot_for_hash(uow.itinerary.plan.to_domain(trip_state='PLANNING')), sort_keys=True)}"
            ) from exc
        after_struct_rev = uow.itinerary.plan.plan_revision

    print(json.dumps({
        "after_transit_plan": after_transit_dto,
        "after_structure_revision": after_struct_rev,
    }))

asyncio.run(_run())
`;

/**
 * Executes a captured `plan.transit.select_option` operation and an optional stacked
 * `plan.structure.apply` operation directly through the real Python backend
 * `execute_r1_1_b3_sync_command` handler to prove exact transit override parity and
 * zero spurious `409 REPREVIEW_REQUIRED` hash drift.
 */
export function assertTransitSelectAndStructureConvergeOnBackend(params: {
  readonly initialPlanDto: Readonly<Record<string, unknown>>;
  readonly tripCurrency?: string;
  readonly transitOp: PendingOperationRecord;
  readonly offlinePlanAfterTransit: Readonly<Record<string, unknown>>;
  readonly stackedStructureOp?: PendingOperationRecord;
}): {
  readonly afterTransitPlan: Readonly<Record<string, unknown>>;
  readonly afterStructureRevision: number | null;
} {
  const res = runBackendPythonJson<{
    readonly after_transit_plan: Record<string, unknown>;
    readonly after_structure_revision: number | null;
  }>(PYTHON_EXECUTION_TRANSIT_AND_STRUCTURE_SCRIPT, {
    initial_plan_dto: params.initialPlanDto,
    trip_currency: params.tripCurrency ?? "JPY",
    transit_op: {
      operation_id: params.transitOp.operationId,
      base_version: params.transitOp.baseVersion ?? 1,
      payload: JSON.parse(params.transitOp.payloadJson) as Record<string, unknown>,
    },
    structure_op: params.stackedStructureOp
      ? {
          operation_id: params.stackedStructureOp.operationId,
          base_version: params.stackedStructureOp.baseVersion ?? 1,
          payload: JSON.parse(params.stackedStructureOp.payloadJson) as Record<string, unknown>,
        }
      : null,
  });

  expect(params.offlinePlanAfterTransit.plan_revision).toBe(res.after_transit_plan.plan_revision);

  const mobileTransits = (params.offlinePlanAfterTransit.inter_leg_transits ?? []) as Array<
    Record<string, unknown>
  >;
  const backendTransits = (res.after_transit_plan.inter_leg_transits ?? []) as Array<
    Record<string, unknown>
  >;
  expect(mobileTransits.length).toBe(backendTransits.length);
  for (let i = 0; i < backendTransits.length; i += 1) {
    const m = mobileTransits[i]!;
    const b = backendTransits[i]!;
    expect(m.transit_key).toBe(b.transit_key);
    expect(m.selected_option_id ?? null).toBe(b.selected_option_id ?? null);
    expect(m.status).toBe(b.status);
    expect(m.estimated_minor ?? null).toBe(b.estimated_minor ?? null);
    expect(m.estimated_duration_minutes ?? null).toBe(b.estimated_duration_minutes ?? null);
    expect(m.departure_day ?? null).toBe(b.departure_day ?? null);
    expect(m.departure_minute_of_day ?? null).toBe(b.departure_minute_of_day ?? null);
    expect(Boolean(m.included_in_main_ticket)).toBe(Boolean(b.included_in_main_ticket));
    expect(m.overnight_kind).toBe(b.overnight_kind);
    expect(m.overnight_nights).toBe(b.overnight_nights);
  }

  if (params.stackedStructureOp) {
    expect(res.after_structure_revision).toBe(Number(res.after_transit_plan.plan_revision) + 1);
  }

  return {
    afterTransitPlan: res.after_transit_plan,
    afterStructureRevision: res.after_structure_revision,
  };
}

// ---------------------------------------------------------------------------
// R1.2-B4 Sync v3 B2 + B3 Backend Codec & Preview-Hash Parity Helpers
// ---------------------------------------------------------------------------

const PYTHON_V3_B2_B3_VALIDATOR_SCRIPT = `
import json
import sys
from uuid import UUID

from travel_partner.modules.sync.application.r1_2_b2_codec import (
    validate_and_canonicalize_b2_command,
)
from travel_partner.modules.sync.application.r1_2_b3_codec import (
    validate_and_canonicalize_b3_command,
)
from travel_partner.modules.sync.domain.entities import (
    B3_SYNC_COMMAND_TYPES,
    V3_SYNC_COMMAND_TYPES,
    SyncCommandType,
)

B2_SYNC_COMMAND_TYPES = V3_SYNC_COMMAND_TYPES - B3_SYNC_COMMAND_TYPES

data = json.loads(sys.stdin.read())
failures = []
canonicalized = []
for idx, item in enumerate(data.get("commands", [])):
    try:
        cmd_type = SyncCommandType(item["command_type"])
        entity_id = UUID(item["entity_id"])
        base_version = item.get("base_version")
        raw_payload = item.get("payload") if item.get("payload") is not None else {}
        if cmd_type in B2_SYNC_COMMAND_TYPES:
            out = validate_and_canonicalize_b2_command(
                command_type=cmd_type,
                entity_id=entity_id,
                base_version=base_version,
                raw_payload=raw_payload,
            )
        elif cmd_type in B3_SYNC_COMMAND_TYPES:
            out = validate_and_canonicalize_b3_command(
                command_type=cmd_type,
                entity_id=entity_id,
                base_version=base_version,
                raw_payload=raw_payload,
            )
        else:
            raise ValueError(f"Command {cmd_type.value} is neither B2 nor B3.")
        canonicalized.append({"index": idx, "command_type": cmd_type.value, "canonical": out})
    except Exception as exc:
        detail = getattr(exc, "detail", None)
        issues = getattr(exc, "validation_issues", None)
        msg = f"{type(exc).__name__}: {exc}"
        if detail or issues:
            msg = f"{msg} | detail={detail} | issues={issues}"
        failures.append(
            {
                "index": idx,
                "command_type": str(item.get("command_type")),
                "entity_id": str(item.get("entity_id")),
                "error": msg,
            }
        )

print(json.dumps({"failures": failures, "canonicalized": canonicalized}, default=str))
`;

const V3_CREATE_LIKE_COMMANDS = new Set([
  "schedule.item.create",
  "booking.upsert",
  "lodging.upsert",
  "checklist.item.create",
]);

/**
 * Validates every captured R1.2-B2 / R1.2-B3 Sync v3 `PendingOperationRecord` directly against the
 * real Python backend canonicalizers (`validate_and_canonicalize_b2_command` and
 * `validate_and_canonicalize_b3_command` with `extra='forbid'`).
 */
export function assertAllV3PendingOperationsAcceptedByBackend(
  ops: readonly PendingOperationRecord[]
): ReadonlyArray<{
  readonly index: number;
  readonly command_type: string;
  readonly canonical: Record<string, unknown>;
}> {
  const latestVersionByEntity = new Map<string, number>();
  const wireCommands = ops.map((op) => {
    const payload = JSON.parse(op.payloadJson) as Record<string, unknown>;
    const entityKey = `${op.entityType}:${op.entityId}`;
    let effectiveBaseVersion = op.baseVersion;
    if (effectiveBaseVersion === null && !V3_CREATE_LIKE_COMMANDS.has(op.commandType)) {
      const prior = latestVersionByEntity.get(entityKey);
      if (prior !== undefined && prior >= 1) {
        effectiveBaseVersion = prior;
      }
    }
    if (effectiveBaseVersion !== null) {
      latestVersionByEntity.set(entityKey, effectiveBaseVersion + 1);
    } else if (V3_CREATE_LIKE_COMMANDS.has(op.commandType)) {
      latestVersionByEntity.set(entityKey, 1);
    }
    return {
      command_type: op.commandType,
      entity_id: op.entityId,
      base_version: effectiveBaseVersion,
      payload,
    };
  });

  const res = runBackendPythonJson<{
    readonly failures: BackendCommandValidationFailure[];
    readonly canonicalized: Array<{
      readonly index: number;
      readonly command_type: string;
      readonly canonical: Record<string, unknown>;
    }>;
  }>(PYTHON_V3_B2_B3_VALIDATOR_SCRIPT, { commands: wireCommands });

  expect(res.failures).toEqual([]);
  return res.canonicalized;
}

const PYTHON_LIFECYCLE_PREVIEW_PARITY_SCRIPT = `
import json
import sys
from datetime import UTC, date, datetime, time
from uuid import UUID

from travel_partner.modules.execution.domain.entities import StoredChecklistItem
from travel_partner.modules.itinerary.domain.records import (
    StoredBooking,
    StoredMaterializedEvent,
    StoredScheduleItem,
    StoredTripLeg,
    StoredTripLodging,
    StoredTripPlan,
)
from travel_partner.modules.trips.domain.entities import Trip, TripMode, TripStatus
from travel_partner.modules.trips.domain.lifecycle import (
    compute_boundaries_impact,
    compute_cancel_impact,
)

def parse_dt(val):
    if not val:
        return None
    return datetime.fromisoformat(val.replace("Z", "+00:00")).astimezone(UTC)

def parse_date(val):
    return date.fromisoformat(val) if val else None

def parse_time(val):
    return time.fromisoformat(val) if val else None

data = json.loads(sys.stdin.read())
now = parse_dt(data["now_utc"])
t_raw = data["trip"]
trip = Trip(
    id=UUID(t_raw["id"]),
    owner_account_id=UUID("00000000-0000-4000-8000-000000000001"),
    scope_id=t_raw.get("scope_id", f"trip:{t_raw['id']}"),
    title=t_raw.get("title", "Trip"),
    destination_summary=t_raw.get("destination_summary", "Tokyo"),
    notes="",
    base_currency=t_raw.get("base_currency", "JPY"),
    currency_registry_version=t_raw.get("currency_registry_version", "iso4217-v1"),
    expected_travelers=1,
    mode=TripMode.SOLO,
    status=TripStatus(t_raw["status"]),
    start_at_utc=parse_dt(t_raw.get("start_at_utc")),
    end_at_utc=parse_dt(t_raw.get("end_at_utc")),
    start_timezone=t_raw.get("start_timezone"),
    end_timezone=t_raw.get("end_timezone"),
    version=int(t_raw["version"]),
    created_at=now,
    updated_at=now,
    deleted_at=None,
)

plan_raw = data.get("plan")
plan = None
owner_id = UUID("00000000-0000-4000-8000-000000000001")
if plan_raw is not None:
    plan_uuid = UUID(plan_raw["id"])
    legs = tuple(
        StoredTripLeg(
            id=UUID(lg.get("id", "00000000-0000-4000-8000-000000000010")),
            plan_id=plan_uuid,
            leg_key=lg["leg_key"],
            position=int(lg.get("sort_order", 0)),
            city_code=lg["city_code"],
            country_code=lg.get("country_code", "JP"),
            timezone=lg["timezone"],
            start_day=int(lg["start_day"]),
            end_day=int(lg["end_day"]),
            nights=max(0, int(lg["end_day"]) - int(lg["start_day"])),
            started=False,
            estimated_minor=None,
            source_stop_key=None,
            transport_settings_json=lg.get("transport_settings", {}),
        )
        for lg in plan_raw.get("legs", [])
    )
    mats = tuple(
        StoredMaterializedEvent(
            item_id=ev["item_id"],
            title=ev.get("title", ev["item_id"]),
            time_basis=ev.get("time_basis", "FIXED_LOCAL"),
            day_index=ev.get("day_index"),
            local_date=ev.get("local_date"),
            local_time=ev.get("local_time"),
            iana_timezone=ev["iana_timezone"],
            utc_instant=ev.get("utc_instant"),
            offset_at_confirmation_seconds=ev.get("offset_at_confirmation_seconds"),
            fold=ev.get("fold"),
            disambiguation=ev.get("disambiguation"),
            nonexistent_policy=ev.get("nonexistent_policy"),
            duration_minutes=ev.get("duration_minutes"),
            is_hard_booking=bool(ev.get("is_hard_booking", False)),
            tzdb_version=ev.get("tzdb_version", "2025b"),
        )
        for ev in plan_raw.get("materialized_events", [])
    )
    plan = StoredTripPlan(
        id=plan_uuid,
        trip_id=trip.id,
        scope_id=trip.scope_id,
        owner_account_id=owner_id,
        plan_revision=int(plan_raw["plan_revision"]),
        plan_revision_id=f"plan:{plan_uuid}:rev:{int(plan_raw['plan_revision'])}",
        rule_set_version="execution-rules/v1",
        total_days=int(plan_raw.get("total_days", 5)),
        expected_travelers=1,
        start_boundary=None,
        end_boundary=None,
        day_budget_contexts=(),
        wishlist_place_ids=(),
        bookings=(),
        schedule_items=(),
        source_candidate_route_id=None,
        created_at=now,
        updated_at=now,
        legs=legs,
        inter_leg_transits=(),
        boundary_transits=(),
        day_trips=(),
        needs_review=(),
        materialized_events=mats,
    )

fallback_plan_id = plan.id if plan else UUID("00000000-0000-4000-8000-000000000099")
bookings = [
    StoredBooking(
        id=UUID(b["id"]),
        plan_id=fallback_plan_id,
        trip_id=trip.id,
        scope_id=trip.scope_id,
        owner_account_id=owner_id,
        booking_key=b["booking_key"],
        sort_order=int(b.get("sort_order", 0)),
        title=b["title"],
        is_hard_booking=bool(b.get("is_hard_booking", True)),
        target_kind=b["target_kind"],
        target_id=b["target_id"],
        scheduled_day=b.get("scheduled_day"),
        status=b.get("status", "ACTIVE"),
        time_basis=b.get("time_basis", "FIXED_INSTANT"),
        start_utc=parse_dt(b.get("start_utc")),
        end_utc=parse_dt(b.get("end_utc")),
        local_date=parse_date(b.get("local_date")),
        local_time=parse_time(b.get("local_time")),
        iana_timezone=b.get("iana_timezone"),
        offset_seconds=b.get("offset_seconds"),
        fold=b.get("fold"),
        ambiguous_policy=b.get("ambiguous_policy"),
        nonexistent_policy=b.get("nonexistent_policy"),
        tzdb_version=b.get("tzdb_version"),
        duration_minutes=b.get("duration_minutes"),
        check_in_buffer_minutes=int(b.get("check_in_buffer_minutes", 0)),
        provider_name=b.get("provider_name", ""),
        confirmation_ref_redacted=b.get("confirmation_ref_redacted"),
        confirmation_ref_encrypted_or_redacted=None,
        source_amount_minor=int(b["source_amount_minor"]) if b.get("source_amount_minor") is not None else None,
        source_currency=b.get("source_currency"),
        converted_trip_minor=int(b["converted_trip_minor"]) if b.get("converted_trip_minor") is not None else None,
        trip_currency=b.get("trip_currency", trip.base_currency),
        fx_snapshot_id=None,
        linked_estimate_key=None,
        free_cancellation_deadline_utc=parse_dt(b.get("free_cancellation_deadline_utc")),
        place_id=None,
        notes="",
        version=int(b["version"]),
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    for b in data.get("bookings", [])
]

items = [
    StoredScheduleItem(
        id=UUID(s["id"]),
        plan_id=fallback_plan_id,
        trip_id=trip.id,
        scope_id=trip.scope_id,
        owner_account_id=owner_id,
        item_key=s["item_key"],
        sort_order=int(s.get("sort_order", 0)),
        leg_key=s.get("leg_key"),
        day_trip_key=s.get("day_trip_key"),
        title=s["title"],
        kind=s.get("kind", "SINGLE_PLACE"),
        fixity=s.get("fixity", "FLEXIBLE"),
        plan_status=s.get("plan_status", "SCHEDULED"),
        execution_status=s.get("execution_status", "PLANNED"),
        day_index=s.get("day_index"),
        start_minute=int(s.get("start_minute", 540)),
        end_minute=int(s.get("end_minute", 600)),
        time_basis=s.get("time_basis", "FIXED_LOCAL"),
        start_utc=parse_dt(s.get("start_utc")),
        end_utc=parse_dt(s.get("end_utc")),
        local_date=parse_date(s.get("local_date")),
        local_time=parse_time(s.get("local_time")),
        iana_timezone=s.get("iana_timezone"),
        offset_seconds=s.get("offset_seconds"),
        fold=s.get("fold"),
        ambiguous_policy=s.get("ambiguous_policy"),
        nonexistent_policy=s.get("nonexistent_policy"),
        tzdb_version=s.get("tzdb_version"),
        duration_minutes=int(s.get("duration_minutes", 60)),
        booking_id=UUID(s["booking_id"]) if s.get("booking_id") else None,
        booking_key=s.get("booking_key"),
        place_id=None,
        legacy_place_key=None,
        child_place_ids=(),
        participants=(),
        meals_included=(),
        is_meal=False,
        is_must_go=False,
        indoor_suitable=None,
        dismissed_warnings=(),
        segment_transport=None,
        notes="",
        version=int(s["version"]),
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    for s in data.get("schedule_items", [])
]

lodgings = [
    StoredTripLodging(
        id=UUID(lg["id"]),
        plan_id=fallback_plan_id,
        trip_id=trip.id,
        scope_id=trip.scope_id,
        owner_account_id=owner_id,
        leg_key=lg["leg_key"],
        name=lg["name"],
        address="",
        latitude=None,
        longitude=None,
        check_in_local_date=date.fromisoformat(lg["check_in_local_date"]),
        check_in_local_time=parse_time(lg.get("check_in_local_time")),
        check_out_local_date=date.fromisoformat(lg["check_out_local_date"]),
        check_out_local_time=parse_time(lg.get("check_out_local_time")),
        iana_timezone=lg["iana_timezone"],
        occupants=1,
        estimated_minor=None,
        booking_id=UUID(lg["booking_id"]) if lg.get("booking_id") else None,
        notes="",
        version=int(lg["version"]),
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    for lg in data.get("lodgings", [])
]

checklists = [
    StoredChecklistItem(
        id=UUID(c["id"]),
        trip_id=trip.id,
        scope_id=trip.scope_id,
        owner_account_id=owner_id,
        title=c["title"],
        status=c.get("status", "NOT_STARTED"),
        phase=c.get("phase", "OTHER"),
        due_date=parse_date(c.get("due_date")),
        notes="",
        linked_place_id=None,
        linked_booking_id=None,
        version=int(c["version"]),
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    for c in data.get("checklist_items", [])
]

mode = data["mode"]
if mode == "cancel":
    impact = compute_cancel_impact(
        trip=trip,
        bookings=bookings,
        schedule_items=items,
        checklist_items=checklists,
        budget=None,
        now=now,
    )
    print(json.dumps(impact.to_serialized_dict()))
else:
    prop = data["proposed"]
    provided = set(prop.keys())
    impact = compute_boundaries_impact(
        trip=trip,
        plan=plan,
        bookings=bookings,
        schedule_items=items,
        lodgings=lodgings,
        new_start_at_utc=parse_dt(prop.get("start_at_utc")) if "start_at_utc" in provided else trip.start_at_utc,
        new_end_at_utc=parse_dt(prop.get("end_at_utc")) if "end_at_utc" in provided else trip.end_at_utc,
        new_start_timezone=prop.get("start_timezone") if "start_timezone" in provided else trip.start_timezone,
        new_end_timezone=prop.get("end_timezone") if "end_timezone" in provided else trip.end_timezone,
        now=now,
    )
    print(json.dumps(impact.to_serialized_dict()))
`;

/**
 * Computes authoritative Python `compute_cancel_impact` or `compute_boundaries_impact` for
 * byte-for-byte `preview_input_hash` and blocking-reason parity tests against TS adapters.
 */
export function computeBackendLifecycleImpact(params: {
  readonly mode: "cancel" | "boundaries";
  readonly nowUtc: string;
  readonly trip: Record<string, unknown>;
  readonly plan?: Record<string, unknown> | null;
  readonly bookings?: ReadonlyArray<Record<string, unknown>>;
  readonly scheduleItems?: ReadonlyArray<Record<string, unknown>>;
  readonly lodgings?: ReadonlyArray<Record<string, unknown>>;
  readonly checklistItems?: ReadonlyArray<Record<string, unknown>>;
  readonly proposed?: Record<string, unknown>;
}): Record<string, unknown> {
  return runBackendPythonJson<Record<string, unknown>>(PYTHON_LIFECYCLE_PREVIEW_PARITY_SCRIPT, {
    mode: params.mode,
    now_utc: params.nowUtc,
    trip: params.trip,
    plan: params.plan ?? null,
    bookings: params.bookings ?? [],
    schedule_items: params.scheduleItems ?? [],
    lodgings: params.lodgings ?? [],
    checklist_items: params.checklistItems ?? [],
    proposed: params.proposed ?? {},
  });
}
