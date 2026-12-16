import React, { useState } from "react";
import { useRouter } from "expo-router";
import { ActionButton, FormField, ScalableText, SectionCard } from "@/shared/ui/ScalablePrimitives";
import type { ExecutionEditorIntent } from "@/platform/sync/offlineExecution";
import { ActionError, ExecutionShell, label, listValue, RecordSummary, textValue, useExecutionAction, useEditorWorkspace, useExecutionDraft } from "../workspace";
import { RecordImpact, RecordSave, useRecordReview } from "../recordEditor";
interface Draft { entry: string; action: "REATTACH" | "EDIT" | "MARK_CANCELLED"; kind: string; target: string; day: string; title: string; notes: string; start: string; end: string; zone: string; }
export function ReviewScreen({ tripId, operationId }: { tripId: string; operationId?: string }) {
    const w = useEditorWorkspace(tripId, operationId); const a = useExecutionAction(w); const router = useRouter();
    const preserved = w.recoveryIntent?.payload; const edits = preserved?.booking_updates as Record<string, unknown> | undefined;
    const draft = useExecutionDraft<Draft>(w, `needs-review:${operationId ?? "ordinary"}`, w.data ? { entry: textValue(preserved?.entry_key), action: preserved?.resolution_action as Draft["action"] ?? "REATTACH", kind: textValue(preserved?.target_kind, "LEG"), target: textValue(preserved?.target_id), day: textValue(preserved?.scheduled_day), title: textValue(edits?.title), notes: textValue(edits?.notes), start: textValue(edits?.start_utc), end: textValue(edits?.end_utc), zone: textValue(edits?.iana_timezone) } : null); const d = draft.value;
    const entries = listValue(w.data?.plan?.data.needs_review).filter(r => r.resolution_status === "OPEN" || r.status === "OPEN");
    const entry = entries.find(r => r.entry_key === d?.entry);
    const source = entry && [...(w.data?.bookings ?? []), ...(w.data?.items ?? [])].find(r => r.id === (entry.source_id ?? entry.entity_id) || r.data.booking_key === entry.source_id || r.data.item_key === entry.source_id);
    const bookingSource = source?.entityType === "booking";
    const payload = d && entry ? { entry_key: d.entry, resolution_action: d.action, ...(d.action !== "MARK_CANCELLED" ? { target_kind: d.kind, target_id: d.target || undefined, scheduled_day: d.day && /^\d+$/.test(d.day) ? Number(d.day) : null } : {}), ...(d.action === "EDIT" ? { booking_updates: { ...(d.title ? { title: d.title } : {}), notes: d.notes, ...(bookingSource && (d.start || d.end) ? { time_basis: "FIXED_INSTANT", start_utc: d.start, end_utc: d.end, iana_timezone: d.zone } : {}) } } : {}) } : null;
    const intent: ExecutionEditorIntent | null = payload && w.writable && w.data?.plan && source ? { commandType: "needs_review.resolve", entityId: w.data.plan.id, payload } : null;
    const review = useRecordReview(w, intent);
    const set = (patch: Partial<Draft>) => { if (d && !a.busy) draft.set({ ...d, ...patch }); };
    const targets = d?.kind === "LEG" ? listValue(w.data?.plan?.data.legs).map(r => ({ id: textValue(r.leg_key), title: `${r.city_code} · Visit ${Number(r.position ?? 0) + 1} · Days ${r.start_day}–${r.end_day}` })) : listValue(w.data?.plan?.data[d?.kind === "DAY_TRIP" ? "day_trips" : d?.kind === "TRANSIT" ? "inter_leg_transits" : "boundary_transits"]).map(r => ({ id: textValue(r.day_trip_key ?? r.transit_key ?? r.boundary_key), title: `${r.city_code ?? r.title ?? label(d?.kind)} · Day ${r.scheduled_day ?? "See source"}` }));
    return <ExecutionShell w={w} action={a} busy={a.busy} title="Records needing review" testID="needs-review-screen" active="more"><ActionError message={a.error}/><ScalableText>These are plan records needing a decision, separate from sync conflicts. Opening one does not resolve it. City names alone cannot validate reattachment.</ScalableText>
        {!entries.length && <ScalableText>No open Needs review entries.</ScalableText>}
        {entries.map(r => <SectionCard key={textValue(r.entry_key)} title={textValue(r.title, label(r.reason_code ?? r.reason ?? "Review saved record"))}><ScalableText>{textValue(r.description ?? r.reason, "The saved record requires an explicit current decision.")}</ScalableText><ActionButton testID={`review-entry-${r.entry_key}`} label="Review source record" variant="secondary" onPress={() => { const record = [...(w.data?.bookings ?? []), ...(w.data?.items ?? [])].find(b => b.id === r.source_id || b.data.booking_key === r.source_id || b.data.item_key === r.source_id); if (d) draft.set({ ...d, entry: textValue(r.entry_key), target: "", day: "", title: textValue(record?.data.title), notes: textValue(record?.data.notes), start: textValue(record?.data.start_utc), end: textValue(record?.data.end_utc), zone: textValue(record?.data.iana_timezone) }); }}/></SectionCard>)}
        {d && entry && <>{source ? <RecordSummary record={source} w={w}/> : <ScalableText>The source record is unavailable. Keep this entry until its authorized source can be loaded.</ScalableText>}
            {(["REATTACH", "EDIT", "MARK_CANCELLED"] as const).map(action => <ActionButton key={action} testID={`review-action-${action}`} label={action === "MARK_CANCELLED" ? "Mark cancelled in this plan" : label(action)} disabled={a.busy || !source || !w.writable} onPress={() => set({ action })}/>)}
            {d.action === "MARK_CANCELLED" ? <ScalableText>Keep source/audit history. No external provider reservation is cancelled or refunded.</ScalableText> : <>
                {["LEG", "TRANSIT", "BOUNDARY_TRANSIT", "DAY_TRIP"].map(kind => <ActionButton key={kind} label={label(kind)} disabled={a.busy} variant="secondary" onPress={() => set({ kind, target: "" })}/>)}
                {targets.map(t => <ActionButton key={t.id} testID={`review-target-${t.id}`} label={`${d.target === t.id ? "Chosen: " : ""}${t.title}`} disabled={a.busy} onPress={() => set({ target: t.id })}/>)}
                <FormField testID="review-day" label="Day number in the chosen target" value={d.day} editable={!a.busy} onChangeText={day => set({ day })}/>
                {d.action === "EDIT" && <>{([ ["title", "Record title"], ["notes", "Notes"], ...(bookingSource ? [["start", "Exact start UTC (optional, with seconds)"], ["end", "Exact end UTC (with explicit overnight date)"], ["zone", "Destination IANA timezone"]] : []) ] as [keyof Pick<Draft, "title" | "notes" | "start" | "end" | "zone">, string][]).map(([field, title]) => <FormField key={field} label={title} value={d[field]} editable={!a.busy} onChangeText={value => set({ [field]: value })}/>)}{!bookingSource && <ScalableText>Resolve this activity's valid target/day and title/notes here. Its interval remains unchanged; use the activity editor for a later timing change.</ScalableText>}</>}
            </>}
            <RecordImpact review={review}/><RecordSave w={w} committed={draft.committed} intent={intent} review={review} action={a} done={() => { draft.clear(); w.reload(); }} title="Apply this resolution" testID="review-save"/>
        </>}
        <ActionButton label="Keep separate for now" variant="secondary" disabled={a.busy} onPress={() => router.back()}/>
    </ExecutionShell>;
}
