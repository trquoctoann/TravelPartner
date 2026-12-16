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
const committedDraftListeners = new Set<(accountId: string, key: string, value: unknown, origin?: object) => void>();

/** Clear only the submitted RAM generation, even if its route locked before completion. */
export function clearCommittedAccountDraft(accountId: string | null | undefined, key: string, submitted: unknown, origin?: object): void {
  if (!accountId || readAccountDraft(accountId, key) !== submitted) return;
  clearAccountDraft(accountId, key);
  for (const listener of committedDraftListeners) listener(accountId, key, submitted, origin);
}
export function subscribeCommittedDraft(listener: (accountId: string, key: string, value: unknown, origin?: object) => void): () => void {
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
  value: T
): void {
  if (!accountId) {
    return;
  }
  getOrCreateBucket(accountId).set(draftKey, value);
}

export function clearAccountDraft(
  accountId: string | null | undefined,
  draftKey: string
): void {
  if (!accountId) {
    return;
  }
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
  draftBuckets.delete(accountId);
}

/** Scope revocation removes only this trip's transient planning intent. */
export function clearTripPlanningDrafts(accountId: string, tripId: string): void {
  const bucket=draftBuckets.get(accountId);
  if(!bucket)return;
  const prefixes=[`activity:${tripId}:`,`private-place:${tripId}:`,`day-scroll:${tripId}:`,`b53:${tripId}:`];
  const exact=[`plan-day:${tripId}`,`ideas-scroll:${tripId}`,`compare-pair:${tripId}`,`compare-scroll:${tripId}`];
  for(const key of bucket.keys())if(exact.includes(key)||prefixes.some(prefix=>key.startsWith(prefix)))bucket.delete(key);
  if(bucket.size===0)draftBuckets.delete(accountId);
}

export function clearDraftsExceptAccount(accountId: string | null | undefined): void {
  for (const existingAccountId of [...draftBuckets.keys()]) {
    if (existingAccountId !== accountId) {
      draftBuckets.delete(existingAccountId);
    }
  }
}

export function clearAllAccountDrafts(): void {
  draftBuckets.clear();
}
