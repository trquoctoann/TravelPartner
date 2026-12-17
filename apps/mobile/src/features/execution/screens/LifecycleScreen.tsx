import React, { useEffect, useRef, useState } from "react";
import { useRouter } from "expo-router";
import type { ExecutionEditorIntent } from "@/platform/sync/offlineExecution";
import { ActionButton, FormField, ScalableText, SectionCard } from "@/shared/ui/ScalablePrimitives";
import { ActionError, ExecutionShell, label, textValue, useExecutionAction, useEditorWorkspace, useExecutionDraft } from "../workspace";
import { RecordImpact, RecordSave, useRecordReview } from "../recordEditor";
import { useLivePreview } from "../impactWorkspace";
export function LifecycleScreen({ tripId, boundaries = false, operationId }: { tripId: string; boundaries?: boolean; operationId?: string }) {
    const w = useEditorWorkspace(tripId, operationId); const a = useExecutionAction(w); const router = useRouter();
    const preserved = w.recoveryIntent?.payload;
    const draft = useExecutionDraft(w, `${boundaries ? "boundaries" : "lifecycle"}:${operationId ?? "ordinary"}`, w.trip && (!operationId || w.recoveryIntent) ? { start: textValue(preserved?.start_at_utc, w.trip.startAtUtc ?? ""), end: textValue(preserved?.end_at_utc, w.trip.endAtUtc ?? ""), startZone: textValue(preserved?.start_timezone, w.trip.startTimezone ?? ""), endZone: textValue(preserved?.end_timezone, w.trip.endTimezone ?? ""), action: w.recoveryIntent?.commandType ?? "", confirmed: false, acknowledge: false, park: false } : null); const d = draft.value;
    const source = useRef(w.source);
    useEffect(() => { if (d && !a.busy && !w.loading && source.current !== w.source) { source.current = w.source; draft.set({ ...d, confirmed: false, acknowledge: false, park: false }); } }, [w.source, w.loading]);
    const proposed = d ? { start_at_utc: d.start || null, end_at_utc: d.end || null, start_timezone: d.startZone || null, end_timezone: d.endZone || null } : {};
    const boundaryKey = boundaries && d && !w.loading && w.writable ? `${w.source}:${JSON.stringify(proposed)}` : null;
    const boundary = useLivePreview(boundaryKey, async () => { const r = await w.runtime.previewTripBoundariesLocalFirst(tripId, proposed, undefined, operationId); return { stale: r.stale, preview: r.impact }; });
    const cancelKey = !boundaries && d?.action === "trip.cancel" && !w.loading ? w.source : null;
    const cancel = useLivePreview(cancelKey, async () => { const r = await w.runtime.previewTripCancelLocalFirst(tripId, undefined, operationId); return { stale: r.stale, preview: r.impact }; });
    const changed = Boolean(w.trip && d && (d.start !== (w.trip.startAtUtc ?? "") || d.end !== (w.trip.endAtUtc ?? "") || d.startZone !== (w.trip.startTimezone ?? "") || d.endZone !== (w.trip.endTimezone ?? "")));
    const intent: ExecutionEditorIntent | null = d && w.trip && d.confirmed && (boundaries ? changed && boundary.preview?.can_apply : Boolean(d.action)) ? { commandType: boundaries ? "trip.update_boundaries" : d.action as ExecutionEditorIntent["commandType"], entityId: tripId,
        payload: boundaries ? { ...proposed, confirm_hard_booking_impact: d.acknowledge, ...(d.park ? { out_of_range_schedule_decision: "PARK_NEEDS_REVIEW" } : {}) } : d.action === "trip.cancel" ? { confirm_cancel: true, acknowledge_active_hard_bookings: d.acknowledge } : d.action === "trip.complete" ? { confirm_complete: true } : d.action === "trip.restore" ? { restore_kind: preserved?.restore_kind === "TRASH" ? "TRASH" : "ARCHIVE" } : {} } : null;
    const review = useRecordReview(w, intent);
    const actions = w.recoveryIntent ? [[w.recoveryIntent.commandType, "Renew this specific lifecycle action"]] : w.trip?.status === "PLANNING" ? [["trip.activate", "Start trip"], ["trip.cancel", "Cancel trip"]] : w.trip?.status === "ACTIVE" ? [["trip.complete", "Complete trip"], ["trip.cancel", "Cancel trip"]] : ["COMPLETED", "CANCELLED"].includes(w.trip?.status ?? "") ? [["trip.archive", "Archive trip"]] : w.trip?.status === "ARCHIVED" ? [["trip.restore", "Restore archived trip"]] : [];
    const update = (patch: Partial<NonNullable<typeof d>>) => { if (d && !a.busy) draft.set({ ...d, ...patch, confirmed: false, acknowledge: false, park: false }); };
    return <ExecutionShell w={w} draftScope={{accountId:w.accountId??null,entry:draft.draftKey,editingStarted:draft.editingStarted}} action={a} busy={a.busy} title={boundaries ? "Trip boundaries" : "Trip lifecycle"} testID={boundaries ? "boundaries-screen" : "lifecycle-screen"} active="more"><ActionError message={a.error ?? boundary.error ?? cancel.error}/>
        {d && <><SectionCard title="Current trip state"><ScalableText>{`${label(w.trip?.status)}${w.trip?.previousStatus ? ` · Previous: ${label(w.trip.previousStatus)}` : ""}`}</ScalableText><ScalableText>{`Unsent changes on this device: ${w.trip?.pendingCount ?? 0}. Local changes wait for server confirmation.`}</ScalableText>
            <ScalableText>Start uses current trusted time and the 24-hour window. Unanchored time keeps saved Today usable but blocks time-sensitive actions. Complete does not complete checklist tasks or provider reservations. Active trips cannot be directly archived.</ScalableText></SectionCard>
            {boundaries ? <>{([["start", "Start instant UTC (with seconds)"], ["startZone", "Start boundary IANA timezone"], ["end", "End instant UTC (with seconds)"], ["endZone", "End boundary IANA timezone"]] as const).map(([field, title]) => <FormField key={field} testID={`boundary-${field}`} label={title} value={d[field]} editable={!a.busy} onChangeText={value => update({ [field]: value })}/>)}
                <ScalableText>Each boundary keeps its own zone and full UTC interval. Actual start cannot be rewritten after activation. Future protected records and out-of-range work need current decisions.</ScalableText>
                {boundary.preview && <SectionCard title="Current boundary impact" testID="boundary-impact"><ScalableText>{`Lifecycle consequence: ${label(boundary.preview.lifecycle_effect)}`}</ScalableText>
                    {boundary.preview.blocking_reasons.map(reason => <ScalableText key={reason}>{label(reason)}</ScalableText>)}
                    {boundary.preview.out_of_range_hard_booking_ids.map(id => <ScalableText key={id}>{`Protected booking: ${textValue(w.data?.bookings.find(b => b.id === id || b.data.booking_key === id)?.data.title, "Saved booking")}`}</ScalableText>)}
                    {boundary.preview.out_of_range_schedule_item_ids.map(id => <ScalableText key={id}>{`Affected activity: ${textValue(w.data?.items.find(i => i.id === id || i.data.item_key === id)?.data.title, "Saved activity")}`}</ScalableText>)}
                    {boundary.preview.requires_hard_booking_confirmation && <ActionButton testID="boundary-ack" label={d.acknowledge ? "Protected impact acknowledged" : "Acknowledge these protected booking impacts"} disabled={a.busy} onPress={() => draft.set({ ...d, acknowledge: !d.acknowledge, confirmed: false })}/>}
                    {boundary.preview.requires_schedule_item_decision && <ActionButton testID="boundary-park" label={d.park ? "Affected activities will stay in Needs review" : "Park affected activities in Needs review"} disabled={a.busy} onPress={() => draft.set({ ...d, park: !d.park, confirmed: false })}/>}
                </SectionCard>}
            </> : <>{actions.map(([action, title]) => <ActionButton key={action} testID={`lifecycle-${action}`} label={`${d.action === action ? "Chosen: " : ""}${title}`} disabled={a.busy} onPress={() => update({ action })}/>)}
                <ActionButton label="Review trip boundaries" variant="secondary" disabled={a.busy || !w.writable} onPress={() => router.push(`/trips/${encodeURIComponent(tripId)}/boundaries`)}/>
                {cancel.preview && <SectionCard title="Cancel impact"><ScalableText>{`${cancel.preview.active_schedule_item_count} active activities · ${cancel.preview.pending_checklist_count} open tasks · ${cancel.preview.active_hard_booking_count} protected reservations`}</ScalableText>{cancel.preview.active_hard_bookings.map((b, i) => <ScalableText key={i}>{textValue(b.title, "Protected booking")}</ScalableText>)}<ScalableText>Cancel retains history and stops accepted reminder-state hooks. It never cancels or refunds external reservations.</ScalableText>
                    {cancel.preview.requires_hard_booking_acknowledgement && <ActionButton testID="lifecycle-ack" label={d.acknowledge ? "Active reservations acknowledged" : "Acknowledge active external reservations"} disabled={a.busy} onPress={() => draft.set({ ...d, acknowledge: !d.acknowledge, confirmed: false })}/>}
                </SectionCard>}
            </>}
            <ActionButton testID="lifecycle-confirm" label={d.confirmed ? "Undo confirmation" : "Confirm this specific trip change"} variant="secondary" disabled={a.busy || (!boundaries && !d.action) || boundaries && !changed} onPress={() => draft.set({ ...d, confirmed: !d.confirmed })}/>
            {d.confirmed && <ScalableText>Review the current consequences before the final save. Restore preserves the recorded previous terminal status; it never reactivates a completed or cancelled trip.</ScalableText>}
            <RecordImpact review={review}/><RecordSave w={w} committed={draft.committed} intent={intent} review={review} action={a} done={() => { draft.clear(); router.dismissTo(`/trips/${encodeURIComponent(tripId)}`); }} testID="lifecycle-save" title="Save confirmed trip change"/>
            <ActionButton testID="lifecycle-cancel" label="Cancel changes" variant="secondary" disabled={a.busy} onPress={() => { draft.clear(); router.back(); }}/>
        </>}
    </ExecutionShell>;
}
