import React, { useEffect, useRef, useState } from "react";
import { parseStrictUtcIsoTs, utcMsToLocalWallPartsTs } from "@/domain/time";
import type { ExecutionEditorIntent } from "@/platform/sync/offlineExecution";
import { ActionButton, ScalableText, SectionCard } from "@/shared/ui/ScalablePrimitives";
import type { ExecutionWorkspace } from "./workspace";
import { executionErrorMessage, label, textValue, useExecutionAction } from "./workspace";

export function useRecordId(w: ExecutionWorkspace, recordId?: string) {
    const [id, setId] = useState<{ key: string; id: string }>({ key: "", id: "" });
    useEffect(() => { let cancelled = false; if (recordId) return; void w.runtime.mintUuidV4().then(value => { if (!cancelled) setId({ key: w.key, id: value }); }); return () => { cancelled = true; }; }, [w.key, recordId]);
    return recordId || (id.key === w.key ? id.id : "");
}
/** Same preparation as the transaction; no UI-built optimistic effects or validation hashes. */
export function useRecordReview(w: ExecutionWorkspace, intent: ExecutionEditorIntent | null) {
    const key = intent && !w.loading && w.data?.availability === "READY" ? `${w.source}:${JSON.stringify(intent)}` : null;
    const latest = useRef(key); latest.current = key;
    const [state, setState] = useState<{ key: string; value: Awaited<ReturnType<typeof w.runtime.previewExecutionEditorLocalFirst>> | null; error: string | null }>({ key: "", value: null, error: null });
    useEffect(() => { let cancelled = false; if (!key || !intent) return;
        void w.runtime.previewExecutionEditorLocalFirst({ tripId: w.trip!.id, intent, operationId: w.recoveryOperationId }).then(value => { if (!cancelled && latest.current === key) setState({ key, value, error: null }); })
            .catch(e => { if (!cancelled && latest.current === key) setState({ key, value: null, error: executionErrorMessage(e) }); });
        return () => { cancelled = true; };
    }, [key]);
    return { key, latest, value: state.key === key ? state.value : null, error: state.key === key ? state.error : null, pending: Boolean(key && state.key !== key) };
}
export function RecordImpact({ review }: { review: ReturnType<typeof useRecordReview> }) {
    return <SectionCard title="Review this saved change" testID="record-impact">
        {review.pending && <ScalableText>Checking current source and linked records…</ScalableText>}
        {review.error && <ScalableText>{review.error}</ScalableText>}
        {review.value && <><ScalableText>Validated against current saved source. Save records this on your device; server confirmation is still pending.</ScalableText>
            {review.value.prepared.preimage.optimisticEffects.bookings?.map(b => <ScalableText key={String(b.id)}>{`${b.title}: ${b.start_utc ?? b.local_time ?? "Time unknown"} → ${b.end_utc ?? "End not dated"} · ${b.iana_timezone ?? "Zone unknown"}. Reservation status ${String(b.status ?? "unknown").toLowerCase()}.`}</ScalableText>)}
            {Object.entries(review.value.prepared.preimage.optimisticEffects).map(([key, value]) => <ScalableText key={key}>{`${label(key)}: ${Array.isArray(value) ? `${value.length} affected record${value.length === 1 ? "" : "s"}` : "Linked update"}`}</ScalableText>)}
        </>}
    </SectionCard>;
}
export function RecordSave({ w, intent, review, action, done, committed, title = "Save changes", testID = "record-save" }: { w: ExecutionWorkspace; intent: ExecutionEditorIntent | null; review: ReturnType<typeof useRecordReview>; action: ReturnType<typeof useExecutionAction>; done: () => void; committed?: () => void; title?: string; testID?: string }) {
    return <ActionButton testID={testID} label={w.recoveryOperationId ? "Reapply this reviewed change" : title} loading={action.busy} busyLabel="Saving changes…" disabled={action.busy || !intent || !review.value || review.pending || w.loading || w.runtime.protocolState === "UPGRADE_REQUIRED" || Boolean(w.recoveryOperationId && w.runtime.isOffline)} onPress={() => { if (!intent || !review.value || !review.key) return; const key = review.key; const reviewed = review.value; void action.run(async () => {
        const fresh = await w.runtime.previewExecutionEditorLocalFirst({ tripId: w.trip!.id, intent, operationId: w.recoveryOperationId });
        if (review.latest.current !== key || fresh.sourceKey !== reviewed.sourceKey) throw new Error("Saved source changed. Review the updated impacts and renew your decision.");
        const result = await (w.recoveryOperationId ? w.runtime.reapplyExecutionEditorLocalFirst({ tripId: w.trip!.id, operationId: w.recoveryOperationId, intent, expectedSourceKey: fresh.sourceKey, onLocalCommit: committed }) : w.runtime.queueReviewedRecordLocalFirst({ tripId: w.trip!.id, intent, expectedSourceKey: fresh.sourceKey, onLocalCommit: committed }));
        return result;
    }, done); }}/>
}
