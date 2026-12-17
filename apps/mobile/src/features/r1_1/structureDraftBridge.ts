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

import { clearAccountDraft, draftLease, readAccountDraft, subscribeDraftInvalidation, writeAccountDraft, type DraftLease } from "@/shared/ui/accountDraftStore";
let lastOwner:{account:string;trip:string}|null=null;
const key=(trip:string)=>`form:${trip}:structure`;
subscribeDraftInvalidation(target=>{
  if(lastOwner&&(target.account===null||target.account===lastOwner.account)&&
    (target.trip===null||target.trip===lastOwner.trip)&&(target.key===null||target.key===key(lastOwner.trip)))lastOwner=null;
});

export function setPendingStructureDraft(draft: PendingStructureDraft | null,accountId?:string|null,sourceLease?:DraftLease): void {
  if(!draft){clearPendingStructureDraft(accountId);return;}
  if(!accountId)throw new Error("A protected account is required for a structure draft.");
  const now=draftLease(accountId,key(draft.tripId));
  if(sourceLease&&(sourceLease.all!==now.all||sourceLease.account!==now.account||sourceLease.trip!==now.trip))return;
  lastOwner={account:accountId,trip:draft.tripId};
  writeAccountDraft(accountId,key(draft.tripId),draft,now);
}

export function getPendingStructureDraft(accountId?:string|null,tripId?:string): PendingStructureDraft | null {
  const owner=accountId&&tripId?{account:accountId,trip:tripId}:arguments.length===0?lastOwner:null;
  return owner?readAccountDraft(owner.account,key(owner.trip)):null;
}

export function clearPendingStructureDraft(accountId?:string|null,tripId?:string): void {
  const owner=accountId&&tripId?{account:accountId,trip:tripId}:arguments.length===0?lastOwner:null;
  if(owner)clearAccountDraft(owner.account,key(owner.trip));
  if(!accountId||lastOwner?.account===accountId&&lastOwner.trip===tripId)lastOwner=null;
}
