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
    validate_and_canonicalize_r1_1_command,
)
from travel_partner.modules.sync.domain.entities import SyncCommandType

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
