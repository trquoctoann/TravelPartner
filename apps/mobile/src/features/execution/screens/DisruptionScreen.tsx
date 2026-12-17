import React, { useEffect, useRef } from "react";
import type { DisruptionItemDecisionDto, DisruptionRecoveryRequestDto, DisruptionTrigger, LocalTimeResolutionChoiceDto } from "@/domain/schedule";
import { ActionButton, FormField, ScalableText, SectionCard } from "@/shared/ui/ScalablePrimitives";
import { ActionError, ExecutionShell, executionItemKey, visitLabel, label, textValue, useExecutionAction, useEditorWorkspace, useExecutionDraft, useExecutionReturn } from "../workspace";
import { ConflictSummary, DstChoices, previewWithCurrentTimeRules, useLivePreview, useProposalLeave } from "../impactWorkspace";
interface Draft { trigger: DisruptionTrigger; minutes: string; resume: string; latitude: string; longitude: string; decisions: Record<string, DisruptionItemDecisionDto>; durations: Record<string, string>; days: Record<string, string>; dst: Record<string, LocalTimeResolutionChoiceDto>; }
const empty: Draft = { trigger: "DELAY", minutes: "0", resume: "", latitude: "", longitude: "", decisions: {}, durations: {}, days: {}, dst: {} };
export function DisruptionScreen({ tripId, itemId, operationId }: { tripId: string; itemId: string; operationId?: string }) {
    const w = useEditorWorkspace(tripId, operationId); const a = useExecutionAction(w); const back = useExecutionReturn(tripId);
    const savedRequest = w.recoveryIntent?.payload.request as Partial<DisruptionRecoveryRequestDto> | undefined; const initial = savedRequest ? { ...empty, trigger: savedRequest.trigger ?? "DELAY", minutes: String(savedRequest.delay_minutes ?? 0), resume: savedRequest.resume_after_utc ?? "", latitude: savedRequest.current_location?.lat ?? "", longitude: savedRequest.current_location?.lon ?? "" } : empty; const draft = useExecutionDraft(w, `disruption:${operationId ?? itemId}`, w.data ? initial : null); const d = draft.value;
    const allowLeave = useProposalLeave(draft.clear, a.busy, back); const item = w.data?.items.find(i => i.id === itemId);
    const update = (patch: Partial<Draft>) => { if (d && !a.isBusy()) draft.set({ ...d, ...patch, decisions: {}, dst: {} }); };
    const source = useRef(w.source);
    useEffect(() => { if (d && !a.busy && !w.loading && source.current !== w.source) { source.current = w.source; draft.set({ ...d, decisions: {}, dst: {} }); } }, [w.source, w.loading]);
    const validLocation = d && ((!d.latitude && !d.longitude) || /^-?\d+(\.\d+)?$/.test(d.latitude) && /^-?\d+(\.\d+)?$/.test(d.longitude) && Math.abs(Number(d.latitude)) <= 90 && Math.abs(Number(d.longitude)) <= 180);
    const valid = d && item && validLocation && /^\d+$/.test(d.minutes) && Number(d.minutes) <= 720 && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(d.resume) && w.writable;
    const request: DisruptionRecoveryRequestDto | null = valid && d && item ? { trigger: d.trigger, scope_leg_id: textValue(item.data.leg_key), scope_day_index: Number(item.data.day_index), scope_day_trip_id: item.data.day_trip_key as string | null,
        disrupted_item_id: executionItemKey(item), resume_after_utc: d.resume, delay_minutes: Number(d.minutes), current_location: d.latitude ? { lat: d.latitude, lon: d.longitude } : null,
        current_location_day_trip_id: item.data.day_trip_key as string | null, decisions: { item_actions: d.decisions }, dst_resolutions: d.dst } : null;
    const key = request && !w.loading ? `${w.source}:${JSON.stringify(request)}` : null; const latest = useRef(key); latest.current = key;
    const p = useLivePreview(key, () => previewWithCurrentTimeRules(w,
        () => w.runtime.previewDisruptionRecoveryLocalFirst({ tripId, request: request!, recoveryOperationId: operationId }),
        () => w.runtime.previewDisruptionRecoveryOnline(tripId, { request: { ...request! }, device_timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC" })));
    const preview = p.preview;
    const scopeItems = w.data?.items.filter(i => item && i.data.leg_key === item.data.leg_key && i.data.day_index === item.data.day_index && (i.data.day_trip_key ?? null) === (item.data.day_trip_key ?? null)) ?? [];
    const scopeKeys = new Set(scopeItems.map(executionItemKey));
    const exactScope = preview?.impacted_item_ids.every(id => scopeKeys.has(id)) ?? false;
    const choose = (id: string, decision: DisruptionItemDecisionDto | null) => { if (!d || a.isBusy()) return; const decisions = { ...d.decisions }; if (decision) decisions[id] = decision; else delete decisions[id]; draft.set({ ...d, decisions }); };
    return <ExecutionShell w={w} draftScope={{accountId:w.accountId??null,entry:draft.draftKey,editingStarted:draft.editingStarted}} action={a} busy={a.busy} title="Report a disruption" testID="disruption-screen"><ActionError message={a.error ?? p.error}/>
        {d && item && <><SectionCard title={textValue(item.data.title, "Saved activity")}><ScalableText>{`Day ${item.data.day_index} · ${visitLabel(w, item.data.leg_key, item.data.day_trip_key)}`}</ScalableText>
            {(["DELAY", "CANCELLATION", "PLACE_CLOSED", "BAD_WEATHER"] as const).map(trigger => <ActionButton key={trigger} testID={`disruption-trigger-${trigger}`} label={`${d.trigger === trigger ? "Chosen: " : ""}${label(trigger)}`} variant="secondary" disabled={a.busy} onPress={() => update({ trigger })}/>)}
            <FormField testID="disruption-resume" label="Resume after (UTC, including seconds)" value={d.resume} editable={!a.busy} onChangeText={resume => update({ resume })}/>
            <FormField testID="disruption-minutes" label="Additional delay minutes (0–720)" value={d.minutes} keyboardType="number-pad" editable={!a.busy} onChangeText={minutes => update({ minutes })}/>
            <FormField testID="disruption-latitude" label="Supplied current latitude (optional)" value={d.latitude} editable={!a.busy} onChangeText={latitude => update({ latitude })}/><FormField testID="disruption-longitude" label="Supplied current longitude (optional)" value={d.longitude} editable={!a.busy} onChangeText={longitude => update({ longitude })}/>
            <ScalableText>No GPS or provider fact is inferred. Without supplied location, the accepted last-completed/next-activity fallback is used; distance may remain unknown.</ScalableText>
        </SectionCard>
        {scopeItems.map(record => { const id = executionItemKey(record); const selected = d.decisions[id]; const protectedItem = record.data.fixity !== "FLEXIBLE" || record.data.execution_status !== "PLANNED" || record.data.time_basis === "FIXED_INSTANT";
            return <SectionCard key={record.id} title={textValue(record.data.title, "Activity")}>
                <ScalableText>{`${record.data.local_time ?? record.data.start_utc ?? "Time not set"} · ${record.data.duration_minutes} min${protectedItem ? " · Protected timing stays fixed" : ""}`}</ScalableText>
                {!protectedItem && <>
                    <ScalableText>{selected ? `Unsaved choice: ${label(selected.action)}` : "No individual decision yet"}</ScalableText>
                    <FormField testID={`disruption-duration-${record.id}`} label="Shorter duration in minutes" value={d.durations[id] ?? ""} editable={!a.busy} onChangeText={v => { const decisions = { ...d.decisions }; delete decisions[id]; draft.set({ ...d, durations: { ...d.durations, [id]: v }, decisions }); }}/>
                    <ActionButton label="Shorten" disabled={a.busy || d.trigger === "PLACE_CLOSED" && record.id === itemId || !/^\d+$/.test(d.durations[id] ?? "") || Number(d.durations[id]) < 1 || Number(d.durations[id]) >= Number(record.data.duration_minutes)} onPress={() => choose(id, { action: "SHORTEN", new_duration_minutes: Number(d.durations[id]) })}/>
                    <ActionButton testID={`disruption-skip-${record.id}`} label={selected?.action === "SKIP_TO_BACKUP" ? "Undo skip" : "Skip & return place to Backup"} disabled={a.busy} onPress={() => choose(id, selected?.action === "SKIP_TO_BACKUP" ? null : { action: "SKIP_TO_BACKUP", return_to_backup: true })}/>
                    <ActionButton testID={`disruption-keep-${record.id}`} label="Keep with current validation" disabled={a.busy || d.trigger === "PLACE_CLOSED" && record.id === itemId} onPress={() => choose(id, { action: "KEEP" })}/>
                    <FormField testID={`disruption-day-${record.id}`} label="Defer to day number in this visit" value={d.days[id] ?? ""} editable={!a.busy} onChangeText={v => { const decisions = { ...d.decisions }; delete decisions[id]; draft.set({ ...d, days: { ...d.days, [id]: v }, decisions }); }}/>
                    <ActionButton testID={`disruption-defer-${record.id}`} label="Defer unscheduled to this day" disabled={a.busy || !/^\d+$/.test(d.days[id] ?? "") || !w.normalized?.legs.some(l => l.legKey === record.data.leg_key && Number(d.days[id]) >= l.startDay && Number(d.days[id]) <= l.endDay)} onPress={() => choose(id, { action: "DEFER_TO_DAY", target_day_index: Number(d.days[id]) })}/>
                    {preview?.backup_rankings.filter(b => b.scope_match && b.leg_id === record.data.leg_key && (b.day_trip_id ?? null) === (record.data.day_trip_key ?? null)).map(b => <ActionButton key={b.place_id} label={`Swap with ${b.title} · ${b.distance_meters == null ? "Distance unknown" : `${b.distance_meters} m from current anchor`}`} disabled={a.busy} onPress={() => choose(id, { action: "SWAP_WITH_BACKUP", backup_place_id: b.place_id })}/>)}
                    {selected && <ActionButton label="Undo this choice" variant="secondary" disabled={a.busy} onPress={() => choose(id, null)}/>}
                </>}
            </SectionCard>;
        })}
        {preview && <><ScalableText>{`Location basis: ${label(preview.backup_anchor_source)}. New Backup travel/hours are revalidated; unknown remains unverified.`}</ScalableText><ConflictSummary w={w} conflicts={preview.resulting_conflicts}/><DstChoices w={w} ids={preview.unresolved_dst_item_ids} choices={d.dst} busy={a.busy} set={(id, choice) => draft.set({ ...d, dst: { ...d.dst, [id]: choice } })}/><ScalableText>{preview.blocking_reason_codes.map(label).join("; ")}</ScalableText></>}
        {preview && !exactScope && <ScalableText>This proposal affects a different day-trip scope. It cannot be saved from this entry.</ScalableText>}
        <ActionButton testID="disruption-save" label={operationId ? "Reapply this reviewed change" : "Save changes"} loading={a.busy} busyLabel="Saving disruption changes…" disabled={Boolean(operationId && w.runtime.isOffline) || !request || !preview?.can_apply || !exactScope || a.busy || p.pending || !w.writable || Number(d.minutes) === 0 && !Object.keys(d.decisions).length} onPress={() => { if (!request || !preview || !key) return; void a.run(async () => { const fresh = await w.runtime.previewDisruptionRecoveryLocalFirst({ tripId, request, recoveryOperationId: operationId }); if (fresh.stale || latest.current !== key || !fresh.preview.can_apply || preview.preview_input_hash !== fresh.preview.preview_input_hash) throw new Error("The disruption basis changed. Review current impacts again."); if (operationId && w.recoveryIntent) {
                    const intent = { ...w.recoveryIntent, payload: { ...w.recoveryIntent.payload, request } };
                    const prepared = await w.runtime.previewExecutionEditorLocalFirst({ tripId, operationId, intent });
                    if (latest.current !== key) throw new Error("Recovery inputs changed. Review again.");
                    const result = await w.runtime.reapplyExecutionEditorLocalFirst({ tripId, operationId, intent, expectedSourceKey: prepared.sourceKey, onLocalCommit: draft.committed }); return result;
                }
                const result = await w.runtime.queueDisruptionApplyLocalFirst({ tripId, request, expectedPreviewInputHash: fresh.preview.preview_input_hash, onLocalCommit: draft.committed }); return result; }, () => { allowLeave(); draft.clear(); back(); }); }}/>
        <ActionButton label="Reset changes" variant="secondary" disabled={a.busy} onPress={() => { if (!a.isBusy()) draft.set(empty); }}/><ActionButton testID="disruption-cancel" label="Cancel changes" variant="secondary" disabled={a.busy} onPress={() => { if (a.isBusy()) return; draft.clear(); back(); }}/>
        </>}
    </ExecutionShell>;
}
