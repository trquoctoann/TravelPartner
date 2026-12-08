/**
 * In-memory handoff bridge for pending Phase-1 structural preview requests initiated from
 * `CandidateRouteEditorScreen` or `TripPlanScreen` into `StructurePreviewScreen`.
 *
 * Keeps structured command payloads in RAM instead of long URL params, while still allowing
 * explicit props or `repreviewOperationId` route params to drive `StructurePreviewScreen`.
 */

export interface PendingStructureDraft {
  readonly targetKind: "candidate_route" | "trip_plan";
  readonly tripId: string;
  readonly entityId: string;
  readonly command: Record<string, unknown>;
  readonly summaryLabel: string;
}

let activeDraft: PendingStructureDraft | null = null;

export function setPendingStructureDraft(draft: PendingStructureDraft | null): void {
  activeDraft = draft;
}

export function getPendingStructureDraft(): PendingStructureDraft | null {
  return activeDraft;
}

export function clearPendingStructureDraft(): void {
  activeDraft = null;
}
