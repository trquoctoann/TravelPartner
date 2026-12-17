import React, { useEffect, useRef } from "react";
import type { LocalTimeResolutionChoiceDto, RippleItemDecisionDto, RippleShiftRequestDto } from "@/domain/schedule";
import { ActionButton, FormField, ScalableText, SectionCard } from "@/shared/ui/ScalablePrimitives";
import { ActionError, ExecutionShell, executionItemKey, visitLabel, label, textValue, useExecutionAction, useEditorWorkspace, useExecutionDraft, useExecutionReturn } from "../workspace";
import { ConflictSummary, DstChoices, previewWithCurrentTimeRules, useLivePreview, useProposalLeave } from "../impactWorkspace";
interface DelayDraft { minutes: string; decisions: Record<string, RippleItemDecisionDto>; durations: Record<string, string>; dst: Record<string, LocalTimeResolutionChoiceDto>; }
const empty: DelayDraft = { minutes: "0", decisions: {}, durations: {}, dst: {} };
export function DelayScreen({ tripId, itemId, operationId }: { tripId: string; itemId: string; operationId?: string }) {
    const w = useEditorWorkspace(tripId, operationId); const savedRequest = w.recoveryIntent?.payload.request as Partial<RippleShiftRequestDto> | undefined; const initial = savedRequest ? { ...empty, minutes: String(savedRequest.delta_minutes ?? 0) } : empty; const draft = useExecutionDraft(w, `delay:${operationId ?? itemId}`, w.data ? initial : null); const a = useExecutionAction(w); const back = useExecutionReturn(tripId);
    const d = draft.value; const anchor = w.data?.items.find(i => i.id === itemId);
    const oldSource = useRef(w.source);
    useEffect(() => { if (d && !a.busy && oldSource.current !== w.source && !w.loading) { oldSource.current = w.source; draft.set({ ...d, decisions: {}, dst: {} }); } }, [w.source, w.loading]);
    const allowLeave = useProposalLeave(draft.clear, a.busy, back);
    const valid = Boolean(d && /^\d+$/.test(d.minutes) && Number(d.minutes) <= 720 && anchor && w.writable);
    const request: RippleShiftRequestDto | null = valid && anchor && d ? { anchor_item_id: executionItemKey(anchor), delta_minutes: Number(d.minutes), scope_leg_id: String(anchor.data.leg_key), scope_day_index: Number(anchor.data.day_index), scope_day_trip_id: anchor.data.day_trip_key as string | null,
        decisions: { item_actions: d.decisions }, dst_resolutions: d.dst } : null;
    const previewKey = request && !w.loading ? `${w.source}:${JSON.stringify(request)}` : null;
    const p = useLivePreview(previewKey, () => previewWithCurrentTimeRules(w,
        () => w.runtime.previewRippleShiftLocalFirst({ tripId, request: request!, recoveryOperationId: operationId }),
        () => w.runtime.previewRippleShiftOnline(tripId, { request: { ...request! }, device_timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC" })));
    const preview = p.preview;
    const exactScope = Boolean(preview && anchor && preview.shifted_items.every(delta => {
        const item = w.data?.items.find(i => executionItemKey(i) === delta.item_id);
        return item && item.data.leg_key === anchor.data.leg_key && item.data.day_index === anchor.data.day_index && (item.data.day_trip_key ?? null) === (anchor.data.day_trip_key ?? null);
    }));
    const changed = Boolean(d && (Number(d.minutes) !== 0 || Object.keys(d.decisions).length));
    const currentPreview = useRef(previewKey); currentPreview.current = previewKey;
    const choose = (id: string, action: RippleItemDecisionDto | null) => { if (!d || a.isBusy()) return; const decisions = { ...d.decisions }; if (action) decisions[id] = action; else delete decisions[id]; draft.set({ ...d, decisions }); };
    return <ExecutionShell w={w} draftScope={{accountId:w.accountId??null,entry:draft.draftKey,editingStarted:draft.editingStarted}} action={a} busy={a.busy} title="Adjust delay" testID="delay-screen">
        <ActionError message={a.error ?? p.error}/>
        {d && anchor && <><SectionCard title="Your saved day"><ScalableText>{`Day ${anchor.data.day_index} · ${visitLabel(w, anchor.data.leg_key, anchor.data.day_trip_key)}`}</ScalableText>
            <ScalableText>Start from the latest saved schedule, including earlier changes waiting to sync. Choices below are unsaved until Save changes.</ScalableText>
            <FormField testID="delay-minutes" label="Additional delay in minutes (0–720)" value={d.minutes} editable={!a.busy} keyboardType="number-pad" errorText={!valid ? "Enter 0–720 whole minutes for this saved activity." : undefined} onChangeText={minutes => draft.set({ ...d, minutes, decisions: {}, dst: {} })}/></SectionCard>
            {w.data?.items.filter(i => i.data.leg_key === anchor.data.leg_key && i.data.day_index === anchor.data.day_index && (i.data.day_trip_key ?? null) === (anchor.data.day_trip_key ?? null)).map(item => {
                const protectedItem = item.data.fixity !== "FLEXIBLE" || item.data.execution_status === "DONE" || item.data.time_basis === "FIXED_INSTANT";
                const domainId = executionItemKey(item);
                const delta = preview?.shifted_items.find(i => i.item_id === domainId); const decision = d.decisions[domainId];
                return <SectionCard key={item.id} title={textValue(item.data.title, "Activity")} testID={`delay-item-${item.id}`}>
                    <ScalableText>{`Saved: ${item.data.local_time ?? item.data.start_utc ?? "Time not set"} · ${item.data.duration_minutes} min`}</ScalableText>
                    <ScalableText testID={`delay-result-${item.id}`}>{protectedItem ? "Protected timing stays fixed" : delta ? `Proposed: ${delta.new_local_date ?? "Relative day"} · ${delta.new_local_time ?? "Unscheduled"} · ${delta.new_duration_minutes} min · ${label(delta.action_applied)}` : "Unchanged saved timing"}</ScalableText>
                    {Boolean(item.data.booking_id) && <ScalableText>{`Booking buffer: ${w.data?.bookings.find(b => b.id === item.data.booking_id)?.data.check_in_buffer_minutes ?? "Unknown"} minutes. Reservation remains unchanged.`}</ScalableText>}
                    {!protectedItem && item.data.execution_status === "PLANNED" && item.data.plan_status !== "UNSCHEDULED" && <>
                        <FormField testID={`delay-duration-${item.id}`} label="Proposed shorter duration in minutes" value={d.durations[item.id] ?? ""} keyboardType="number-pad" editable={!a.busy} onChangeText={value => { const decisions = { ...d.decisions }; delete decisions[domainId]; draft.set({ ...d, durations: { ...d.durations, [item.id]: value }, decisions }); }}/>
                        <ActionButton testID={`delay-shorten-${item.id}`} label={decision?.action === "SHORTEN" ? "Undo shortening" : "Shorten"} disabled={a.busy || decision?.action !== "SHORTEN" && (!/^\d+$/.test(d.durations[item.id] ?? "") || Number(d.durations[item.id]) < 1 || Number(d.durations[item.id]) >= Number(item.data.duration_minutes))} onPress={() => choose(domainId, decision?.action === "SHORTEN" ? null : { action: "SHORTEN", new_duration_minutes: Number(d.durations[item.id]) })}/>
                        <ActionButton testID={`delay-skip-${item.id}`} label={decision?.action === "SKIP_TO_BACKUP" ? "Undo skip" : "Skip & return place to Backup"} disabled={a.busy} onPress={() => choose(domainId, decision?.action === "SKIP_TO_BACKUP" ? null : { action: "SKIP_TO_BACKUP", return_to_backup: true })}/>
                        <ActionButton testID={`delay-keep-${item.id}`} label={decision?.action === "KEEP_NEEDS_REVIEW" ? "Undo keep decision" : "Keep timing issue in Needs review"} disabled={a.busy} onPress={() => choose(domainId, decision?.action === "KEEP_NEEDS_REVIEW" ? null : { action: "KEEP_NEEDS_REVIEW" })}/>
                    </>}
                </SectionCard>;
            })}
            {preview && <><ConflictSummary w={w} conflicts={preview.resulting_conflicts}/><DstChoices w={w} ids={preview.unresolved_dst_item_ids} choices={d.dst} busy={a.busy} set={(id, choice) => draft.set({ ...d, dst: { ...d.dst, [id]: choice } })}/>
                {preview.blocking_reason_codes.length > 0 && <ScalableText>{`Cannot save yet: ${preview.blocking_reason_codes.map(label).join("; ")}`}</ScalableText>}</>}
            {preview && !exactScope && <ScalableText>This proposal also affects a different return day trip. Choose that exact scope separately; this editor cannot save it.</ScalableText>}
            {p.pending && <ScalableText>Checking current intervals and decisions…</ScalableText>}
            <ActionButton testID="delay-reset" label="Reset changes" variant="secondary" disabled={a.busy} onPress={() => { if (a.isBusy()) return; draft.set(empty); a.clearError(); }}/>
            <ActionButton testID="delay-save" label={operationId ? "Reapply this reviewed change" : "Save changes"} busyLabel="Saving day changes…" loading={a.busy} disabled={Boolean(operationId && w.runtime.isOffline) || !w.writable || a.busy || !changed || !request || !preview?.can_apply || !exactScope || preview.is_noop || p.pending} onPress={() => { if (!request || !preview || !previewKey) return; const key = previewKey; void a.run(async () => {
                const fresh = await w.runtime.previewRippleShiftLocalFirst({ tripId, request, recoveryOperationId: operationId });
                if (fresh.stale || currentPreview.current !== key || !fresh.preview.can_apply || fresh.preview.preview_input_hash !== preview.preview_input_hash) throw new Error("The saved day changed. Review the updated proposal before saving.");
                if (operationId && w.recoveryIntent) {
                    const intent = { ...w.recoveryIntent, payload: { ...w.recoveryIntent.payload, request } };
                    const prepared = await w.runtime.previewExecutionEditorLocalFirst({ tripId, operationId, intent });
                    if (currentPreview.current !== key) throw new Error("Recovery inputs changed. Review again.");
                    const result = await w.runtime.reapplyExecutionEditorLocalFirst({ tripId, operationId, intent, expectedSourceKey: prepared.sourceKey, onLocalCommit: draft.committed }); return result;
                }
                const result = await w.runtime.queueRippleShiftApplyLocalFirst({ tripId, request, expectedPreviewInputHash: fresh.preview.preview_input_hash, onLocalCommit: draft.committed }); return result;
            }, () => { allowLeave(); draft.clear(); back(); }); }}/>
            <ActionButton testID="delay-cancel" label="Cancel changes" variant="secondary" disabled={a.busy} onPress={() => { if (a.isBusy()) return; draft.clear(); back(); }}/>
        </>}
    </ExecutionShell>;
}
