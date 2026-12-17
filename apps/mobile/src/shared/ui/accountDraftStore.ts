/**
 * Transient RAM-only, account-scoped form draft store.
 *
 * Preserves unsaved form drafts across temporary session lock (`LOCKED_REAUTH_REQUIRED`) when the
 * same account unlocks and across live window/font-scale reflow, while strictly clearing drafts on
 * logout, remote revocation, local wipe, account switch, or explicit user Cancel/Save.
 *
 * Never persists unencrypted form drafts to disk.
 */

const draftBuckets = new Map<string, Map<string, unknown>>();
const committedDraftListeners = new Set<(accountId: string, key: string, value: unknown, origin?: object, lease?:DraftLease) => void>();
let allGeneration = 0;
const generations = new Map<string, number>();
const revisions = new Map<string, number>();
export type DraftInvalidation = { account: string | null; trip: string | null; key: string | null };
let invalidator: ((target: DraftInvalidation) => void) | null = null;
const invalidationListeners=new Set<(target:DraftInvalidation)=>void>();
export function subscribeDraftInvalidation(listener:(target:DraftInvalidation)=>void):()=>void {
  invalidationListeners.add(listener);return()=>{invalidationListeners.delete(listener);};
}
function invalidate(target:DraftInvalidation):void {
  invalidator?.(target);for(const listener of invalidationListeners)listener(target);
}
export interface DraftLease { readonly all: number; readonly account: number; readonly trip: number; readonly entry: number; }
export function draftTripId(key: string): string | null {
  if (key.startsWith("trip-detail:")) return key.slice("trip-detail:".length);
  const match = /^(?:b53|activity|private-place|day-scroll|plan-day|ideas-scroll|compare-pair|compare-scroll|form):([^:]+)(?::|$)/.exec(key);
  return match?.[1] ?? null;
}
function generationKey(account: string, kind: string, key = ""): string { return `${account}\u0000${kind}\u0000${key}`; }
function bump(key: string) { generations.set(key, (generations.get(key) ?? 0) + 1); }
export function draftLease(account: string, key: string): DraftLease {
  return { all: allGeneration, account: generations.get(generationKey(account,"account")) ?? 0,
    trip: generations.get(generationKey(account,"trip",draftTripId(key) ?? "")) ?? 0,
    entry: generations.get(generationKey(account,"entry",key)) ?? 0 };
}
export function isDraftLeaseCurrent(account: string, key: string, lease: DraftLease): boolean {
  const now = draftLease(account,key);
  return now.all === lease.all && now.account === lease.account && now.trip === lease.trip && now.entry === lease.entry;
}
/** Only an explicit live user interaction can renew an entry after Save/Cancel. */
export function beginAccountDraftEdit(account:string,key:string,previous:DraftLease):DraftLease|null {
  const now=draftLease(account,key);
  if(now.all!==previous.all||now.account!==previous.account||now.trip!==previous.trip)return null;
  bump(generationKey(account,"entry",key));return draftLease(account,key);
}
export function setDraftInvalidator(listener: ((target: DraftInvalidation) => void) | null): void { invalidator = listener; }
/** Explicit schema policies choose what can cross the runtime boundary, never arbitrary state. */
export function listAccountDraftEntries(account: string): readonly { key: string; trip: string | null; revision:number; value: unknown }[] {
  return [...(draftBuckets.get(account)?.entries() ?? [])].map(([key,value]) => ({key,trip:draftTripId(key),revision:revisions.get(generationKey(account,"entry",key))??0,value}));
}
/** Controlled detach drops only this JS tier. The acknowledged process RAM transfer is separate. */
export function discardJsDraftTierForControlledReload(): void { draftBuckets.clear(); committedDraftListeners.clear(); }

/** Clear only the submitted RAM generation, even if its route locked before completion. */
export function clearCommittedAccountDraft(accountId: string | null | undefined, key: string, submitted: unknown, origin?: object, lease?:DraftLease): void {
  if (!accountId || (lease?!isDraftLeaseCurrent(accountId,key,lease):readAccountDraft(accountId,key)!==submitted)) return;
  clearAccountDraft(accountId, key,lease);
  for (const listener of committedDraftListeners) listener(accountId, key, submitted, origin,lease);
}
export function subscribeCommittedDraft(listener: (accountId: string, key: string, value: unknown, origin?: object, lease?:DraftLease) => void): () => void {
  committedDraftListeners.add(listener);
  return () => { committedDraftListeners.delete(listener); };
}

function getOrCreateBucket(accountId: string): Map<string, unknown> {
  let bucket = draftBuckets.get(accountId);
  if (!bucket) {
    bucket = new Map<string, unknown>();
    draftBuckets.set(accountId, bucket);
  }
  return bucket;
}

export function readAccountDraft<T>(
  accountId: string | null | undefined,
  draftKey: string
): T | null {
  if (!accountId) {
    return null;
  }
  const bucket = draftBuckets.get(accountId);
  if (!bucket || !bucket.has(draftKey)) {
    return null;
  }
  return bucket.get(draftKey) as T;
}

export function writeAccountDraft<T>(
  accountId: string | null | undefined,
  draftKey: string,
  value: T,
  lease?: DraftLease
): void {
  if (!accountId) {
    return;
  }
  if (lease && !isDraftLeaseCurrent(accountId,draftKey,lease)) return;
  const revisionKey=generationKey(accountId,"entry",draftKey);revisions.set(revisionKey,(revisions.get(revisionKey)??0)+1);
  getOrCreateBucket(accountId).set(draftKey, value);
}

export function clearAccountDraft(
  accountId: string | null | undefined,
  draftKey: string,
  lease?:DraftLease
): void {
  if (!accountId) {
    return;
  }
  if(lease&&!isDraftLeaseCurrent(accountId,draftKey,lease))return;
  bump(generationKey(accountId,"entry",draftKey));
  invalidate({account:accountId,trip:null,key:draftKey});
  const bucket = draftBuckets.get(accountId);
  if (!bucket) {
    return;
  }
  bucket.delete(draftKey);
  if (bucket.size === 0) {
    draftBuckets.delete(accountId);
  }
}

export function clearAccountDrafts(accountId: string | null | undefined): void {
  if (!accountId) {
    return;
  }
  bump(generationKey(accountId,"account"));
  invalidate({account:accountId,trip:null,key:null});
  draftBuckets.delete(accountId);
}

/** Scope revocation removes only this trip's transient planning intent. */
export function clearTripPlanningDrafts(accountId: string, tripId: string): void {
  bump(generationKey(accountId,"trip",tripId));
  invalidate({account:accountId,trip:tripId,key:null});
  const bucket=draftBuckets.get(accountId);
  if(!bucket)return;
  const prefixes=[`activity:${tripId}:`,`private-place:${tripId}:`,`day-scroll:${tripId}:`,`b53:${tripId}:`,`form:${tripId}:`];
  const exact=[`plan-day:${tripId}`,`ideas-scroll:${tripId}`,`compare-pair:${tripId}`,`compare-scroll:${tripId}`,`trip-detail:${tripId}`];
  for(const key of bucket.keys())if(exact.includes(key)||prefixes.some(prefix=>key.startsWith(prefix)))bucket.delete(key);
  if(bucket.size===0)draftBuckets.delete(accountId);
}

export function clearDraftsExceptAccount(accountId: string | null | undefined): void {
  for (const existingAccountId of [...draftBuckets.keys()]) {
    if (existingAccountId !== accountId) {
      clearAccountDrafts(existingAccountId);
    }
  }
}

export function clearAllAccountDrafts(): void {
  allGeneration++;
  invalidate({account:null,trip:null,key:null});
  draftBuckets.clear();
}
