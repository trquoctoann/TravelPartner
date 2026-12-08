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
      : "python";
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
from travel_partner.modules.itinerary.domain.finalization import (
    finalize_candidate_route,
    start_planning_from_known_route,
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
    source_plan_revision_id=None,
    version=int(route_raw.get("version", 1)),
    deleted_at=None,
    created_at=now,
    updated_at=now,
    main_stops=stops,
    transits=transits,
    day_trips=day_trips,
    cost_lines=tuple(cost_lines),
)

domain_route = stored_route.to_domain(trip_currency=trip_currency)
if is_known:
    raw_domain_plan = start_planning_from_known_route(domain_route, plan_id=plan_id)
else:
    raw_domain_plan = finalize_candidate_route(domain_route, plan_id=plan_id)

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
)
domain_plan = stored_plan.to_domain(trip_state="PLANNING")

rollup = stored_route.rollup_cost(trip_currency=trip_currency)
forecast_total_minor = str(rollup.group_total_minor)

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
    "expected_budget": {
        "initial_target_budget_status": "UNSET" if is_known else "SET",
        "initial_target_budget_minor": None if is_known else forecast_total_minor,
        "current_forecast_total_minor": forecast_total_minor,
    },
    "structure_execution": struct_result,
}))
`;

/**
 * Executes a CandidateRoute finalization + any queued offline `plan.structure.apply` edit on the
 * REAL Python backend domain engine and asserts byte-for-byte convergence of topology, overnight
 * day ranges, boundaries, day_budget_contexts, finalized budget baseline/forecast, and
 * `preview_input_hash` (preventing `UNKNOWN_BASE_LEG` or hash drift on sync!).
 */
export function assertOfflineFinalizationAndQueuedEditConvergeOnBackend(params: {
  readonly routeDto: Readonly<Record<string, unknown>>;
  readonly tripCurrency: string;
  readonly offlinePlanWire: Readonly<Record<string, unknown>>;
  readonly offlineBudgetWire: Readonly<Record<string, unknown>>;
  readonly queuedStructureOp?: PendingOperationRecord | null;
  readonly isKnownRouteShortcut?: boolean;
}): void {
  const planId = String(params.offlinePlanWire.id ?? "");
  const backendResult = runBackendPythonJson<{
    readonly legs: Array<Record<string, unknown>>;
    readonly inter_leg_transits: Array<Record<string, unknown>>;
    readonly boundary_transits: Array<Record<string, unknown>>;
    readonly day_trips: Array<Record<string, unknown>>;
    readonly day_budget_contexts: Array<[number, string]>;
    readonly expected_budget: {
      readonly initial_target_budget_status: string;
      readonly initial_target_budget_minor: string | null;
      readonly current_forecast_total_minor: string;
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
    queued_structure_op: params.queuedStructureOp
      ? {
          command_type: params.queuedStructureOp.commandType,
          entity_id: params.queuedStructureOp.entityId,
          base_version: params.queuedStructureOp.baseVersion ?? 1,
          payload: JSON.parse(params.queuedStructureOp.payloadJson),
        }
      : null,
  });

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

  expect({
    initial_target_budget_status: params.offlineBudgetWire.initial_target_budget_status,
    initial_target_budget_minor: params.offlineBudgetWire.initial_target_budget_minor,
    current_forecast_total_minor: params.offlineBudgetWire.current_forecast_total_minor,
  }).toEqual(backendResult.expected_budget);

  if (params.queuedStructureOp) {
    expect(backendResult.structure_execution).not.toBeNull();
    expect(backendResult.structure_execution!.mobile_preview_input_hash).toBe(
      backendResult.structure_execution!.backend_preview_input_hash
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
