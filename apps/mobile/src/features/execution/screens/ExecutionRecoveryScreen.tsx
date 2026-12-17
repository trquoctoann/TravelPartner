import React, { useEffect, useState } from "react";
import { useRouter } from "expo-router";
import { View } from "react-native";
import { useAppRuntime } from "@/bootstrap/providers";
import type { PendingOperationRecord } from "@/platform/sync/syncStore";
import type { ExecutionEditorIntent } from "@/platform/sync/offlineExecution";
import { ActionButton, AdaptiveScreenContainer, FormField, ScalableText, SectionCard } from "@/shared/ui/ScalablePrimitives";
import { ActionError, ExecutionShell, executionItemKey, label, RecordSummary, textValue, useEditorWorkspace, useExecutionAction, useExecutionDraft } from "../workspace";
import { RecordImpact, useRecordReview } from "../recordEditor";
import { DelayScreen } from "./DelayScreen";
import { DisruptionScreen } from "./DisruptionScreen";
import { TransportScreen } from "./TransportScreen";
import { RecordEditorScreen } from "./RecordScreens";
import { SettingsScreen } from "./SettingsScreen";
import { LifecycleScreen } from "./LifecycleScreen";
import { ReviewScreen } from "./ReviewScreen";
import { editFixedInstant, fixedInstantError } from "../fixedInstantFields";

export function ExecutionRecoveryScreen({ operationId, onBack }: { operationId: string; onBack?: () => void }) {
    const runtime = useAppRuntime(); const [loaded, setLoaded] = useState<{ key: string; data: Awaited<ReturnType<typeof runtime.loadExecutionRecoveryEditorLocalFirst>> | null; error: string | null }>({ key: "", data: null, error: null });
    const key = `${runtime.accountProfile?.accountId}:${runtime.sessionPhase}:${operationId}`;
    useEffect(() => { let cancelled = false; void runtime.loadExecutionRecoveryEditorLocalFirst(operationId).then(data => { if (!cancelled) setLoaded({ key, data, error: null }); }).catch(e => { if (!cancelled) setLoaded({ key, data: null, error: e instanceof Error ? e.message : "The identified change is unavailable." }); }); return () => { cancelled = true; }; }, [key, runtime.localDataRevision]);
    const data = loaded.key === key ? loaded.data : null;
    if (!data) return <AdaptiveScreenContainer testID="sync-v3-conflict-screen"><ScalableText>{loaded.key === key && loaded.error ? loaded.error : "Loading the identified saved change…"}</ScalableText>{onBack && <ActionButton label="Keep draft" variant="secondary" onPress={onBack}/>}</AdaptiveScreenContainer>;
    const tripId = data.trip.id; const operation = data.operation; const p = JSON.parse(operation.payloadJson) as Record<string, unknown>;
    const request = p.request as Record<string, unknown> | undefined;
    const domainId = request?.anchor_item_id ?? request?.disrupted_item_id ?? request?.to_item_id;
    const item = data.scheduleItems.find(i => executionItemKey(i) === domainId || i.id === domainId);
    const props = { tripId, operationId }; const id = operation.entityId;
    let editor: React.ReactNode;
    switch (operation.commandType) {
        case "schedule.ripple_shift.apply": editor = <DelayScreen {...props} itemId={item?.id ?? ""}/>; break;
        case "schedule.disruption.apply": editor = <DisruptionScreen {...props} itemId={item?.id ?? ""}/>; break;
        case "schedule.transport.switch": editor = <TransportScreen {...props} itemId={item?.id ?? ""}/>; break;
        case "booking.upsert": editor = <RecordEditorScreen {...props} family="booking" recordId={id}/>; break;
        case "lodging.upsert": editor = <RecordEditorScreen {...props} family="lodging" recordId={id}/>; break;
        case "checklist.item.create": case "checklist.item.update": editor = <RecordEditorScreen {...props} family="checklist" recordId={id}/>; break;
        case "needs_review.resolve": editor = <ReviewScreen {...props}/>; break;
        case "trip.settings.update": editor = <SettingsScreen {...props}/>; break;
        case "trip.activate": case "trip.complete": case "trip.cancel": case "trip.archive": case "trip.restore": case "trip.update_boundaries": editor = <LifecycleScreen {...props} boundaries={operation.commandType === "trip.update_boundaries"}/>; break;
        default: editor = <SimpleExecutionRecovery {...props} operation={operation}/>;
    }
    return <View style={{ flex: 1 }} testID="sync-v3-conflict-screen">{editor}</View>;
}


function SimpleExecutionRecovery({ tripId, operationId, operation }: { tripId: string; operationId: string; operation: PendingOperationRecord }) {
    const w = useEditorWorkspace(tripId, operationId); const a = useExecutionAction(w); const router = useRouter();
    const draft = useExecutionDraft(w, `recovery:${operationId}`, w.recoveryIntent ? { payload: w.recoveryIntent.payload as Record<string, unknown>, confirmed: false } : null); const d = draft.value;
    const record = [...(w.data?.items ?? []), ...(w.data?.bookings ?? []), ...(w.data?.lodgings ?? []), ...(w.data?.checklist ?? [])].find(i => i.id === operation.entityId);
    const ordinary = operation.commandType === "schedule.item.create" || operation.commandType === "schedule.item.update";
    const effective = { ...record?.data, ...d?.payload };
    const intervalError = ordinary ? fixedInstantError(effective) : null;
    const intent: ExecutionEditorIntent | null = d && d.confirmed && !intervalError ? { commandType: operation.commandType, entityId: operation.entityId, payload: d.payload } : null;
    const review = useRecordReview(w, intent);
    const fields = ordinary ? [["title", "Activity name"], ["duration_minutes", "Duration in minutes"], ["local_date", "Local date (if dated)"], ["local_time", "Local time with seconds"], ["start_utc", "Exact start UTC (if fixed instant)"], ["end_utc", "Exact end UTC (if fixed instant)"], ["iana_timezone", "Destination IANA timezone"], ["day_index", "Day number"], ["notes", "Notes"]] : [];
    return <ExecutionShell w={w} draftScope={{accountId:w.accountId??null,entry:draft.draftKey,editingStarted:draft.editingStarted}} action={a} busy={a.busy} title={ordinary ? "Review activity change" : "Review this saved action"} testID="recovery-action-editor"><ActionError message={a.error}/>{record && <RecordSummary record={record} w={w}/>}
        {d && <><ScalableText>{`Preserved task: ${label(operation.commandType)}. Current source is shown above. Renew this specific decision before reapplying.`}</ScalableText>
            {operation.commandType === "schedule.item.set_status" && <ScalableText>{`Preserved status intent: ${label(d.payload.execution_status)}. Reservation details remain unchanged.`}</ScalableText>}
            {operation.commandType === "schedule.item.pin_toggle" && <ScalableText>{d.payload.pinned ? "Preserved intent: pin this activity's timing." : "Preserved intent: remove its optional pin. Hard bookings remain protected."}</ScalableText>}
            {operation.commandType === "booking.cancel" && <ScalableText>{`Mark booking cancelled only in this plan. External reservation and provider refunds remain unchanged.${d.payload.remove_linked_schedule_items ? " This identified intent also removes its linked planned activities; the booking source/history stays retained." : " Linked records follow the dedicated booking adapter."}`}</ScalableText>}
            {operation.commandType === "schedule.item.delete" && <ScalableText>{d.payload.return_to_backup ? "Remove this planned visit and return its eligible saved place to Backup, preserving other visits." : "Remove only this planned visit through its accepted adapter. Other records remain."}</ScalableText>}
            {fields.map(([field, title]) => <FormField key={field!} testID={`recovery-field-${field}`} label={title!} value={textValue(effective[field!])} editable={!a.busy} onChangeText={value => {
                const patch: Record<string, unknown> = editFixedInstant(effective, field!, value);
                for (const key of ["duration_minutes", "day_index"]) if (typeof patch[key] === "string" && /^\d+$/.test(patch[key])) patch[key] = Number(patch[key]);
                draft.set({ payload: { ...d.payload, ...patch }, confirmed: false });
            }}/>) }
            {intervalError && <ScalableText testID="recovery-interval-error">{intervalError}</ScalableText>}
            {operation.commandType === "schedule.item.set_status" && (["PLANNED", "DONE", "SKIPPED"] as const).map(status => <ActionButton key={status} label={`Correct status to ${label(status)}`} disabled={a.busy} onPress={() => draft.set({ payload: { ...d.payload, execution_status: status }, confirmed: false })}/>)}
            {ordinary && w.normalized?.legs.map(l => <ActionButton key={l.legKey} label={`Visit ${l.position + 1} · ${l.cityCode} · Days ${l.startDay}–${l.endDay}`} disabled={a.busy} onPress={() => draft.set({ payload: { ...d.payload, leg_key: l.legKey }, confirmed: false })}/>)}
            <ActionButton testID="recovery-renew" label={d.confirmed ? "Undo renewed decision" : "Confirm this specific renewed intent"} disabled={a.busy} onPress={() => draft.set({ ...d, confirmed: !d.confirmed })}/>
            <RecordImpact review={review}/><ActionButton testID="recovery-reapply" label="Reapply this reviewed change" loading={a.busy} busyLabel="Revalidating & saving…" disabled={!intent || !review.value || a.busy || w.runtime.isOffline} onPress={() => { if (!intent || !review.value) return; void a.run(() => w.runtime.reapplyExecutionEditorLocalFirst({ tripId, operationId, intent, expectedSourceKey: review.value!.sourceKey }), () => { draft.clear(); router.dismissTo(`/trips/${encodeURIComponent(tripId)}/more/sync`); }); }}/>
        </>}
    </ExecutionShell>;
}
