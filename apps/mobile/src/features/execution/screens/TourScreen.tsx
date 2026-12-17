import React from "react";
import { useRouter } from "expo-router";
import { contextLabel, contextTimezone, dateForDay, dayContexts, parseDayContext, rememberDay, type DayContext } from "@/features/plan/planningContext";
import { ActionButton, FormField, ScalableText, SectionCard } from "@/shared/ui/ScalablePrimitives";
import { ActionError, ExecutionShell, useEditorWorkspace, useExecutionAction, useExecutionDraft } from "../workspace";
import { useRecordId } from "../recordEditor";
import { useLivePreview } from "../impactWorkspace";
interface Draft { id: string; title: string; time: string; duration: string; notes: string; children: string[]; meals: string[]; pinned: boolean; timezone: string; context: DayContext | null; }
/** Manual composite facts only. A protected reservation remains a separate dedicated contract. */
export function TourScreen({ tripId, initialContext }: { tripId: string; initialContext: DayContext | null }) {
    const w = useEditorWorkspace(tripId); const a = useExecutionAction(w); const router = useRouter(); const id = useRecordId(w);
    const draft = useExecutionDraft<Draft>(w, "tour:new", id && w.data ? { id, title: "", time: "", duration: "60", notes: "", children: [], meals: [], pinned: false, timezone: contextTimezone(w.data.plan?.data, initialContext) ?? "", context: initialContext } : null); const d = draft.value;
    const contexts = w.normalized && w.data?.plan ? dayContexts(w.normalized, w.data.plan.id) : [];
    const current = d?.context && contexts.find(c => c.legKey === d.context?.legKey && c.day === d.context.day && c.side === d.context.side);
    const timezone = d?.timezone;
    const valid = Boolean(d?.title.trim() && current && timezone && /^\d+$/.test(d.duration) && Number(d.duration) > 0 && Number(d.duration) <= 1440 && /^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$/.test(d.time));
    const payload = d && current && valid ? { title: d.title.trim(), kind: "COMPOSITE_TOUR", fixity: d.pinned ? "PINNED" : "FLEXIBLE", leg_key: current.legKey, day_index: current.day, day_trip_key: d.context?.dayTripKey ?? null, time_basis: w.normalized?.tripStartDate ? "FIXED_LOCAL" : "RELATIVE_DAY", local_date: w.normalized ? dateForDay(w.normalized, current.day) : null, local_time: d.time.length === 5 ? `${d.time}:00` : d.time, iana_timezone: timezone, duration_minutes: Number(d.duration), child_place_ids: d.children, meals_included: d.meals, notes: d.notes } : null;
    const key = payload && !w.loading ? `${w.source}:${JSON.stringify(payload)}` : null;
    const review = useLivePreview(key, async () => { const result = await w.runtime.previewScheduleItemCreateLocalFirst({ tripId, itemId: d!.id, payload: payload! }); return { stale: false, preview: result }; });
    return <ExecutionShell w={w} draftScope={{accountId:w.accountId??null,entry:draft.draftKey,editingStarted:draft.editingStarted}} busy={a.busy} action={a} title="Record a manual tour" testID="tour-editor-screen"><ActionError message={a.error ?? review.error}/>
        {d && <><ScalableText>Record only supplied stops, meals and pickup notes. This does not confirm a reservation. A fixed reservation uses Bookings; the current booking command cannot create a new protected composite stop list atomically.</ScalableText>
            <FormField testID="tour-title" label="Tour title" value={d.title} editable={!a.busy} onChangeText={title => draft.set({ ...d, title })}/>
            {contexts.map(c => <ActionButton key={`${c.legKey}:${c.day}:${c.side}`} testID={`tour-day-${c.legKey}-${c.day}`} label={`${d.context?.legKey === c.legKey && d.context.day === c.day ? "Chosen: " : ""}${contextLabel(w.normalized!, c)}`} disabled={a.busy} variant="secondary" onPress={() => draft.set({ ...d, context: c, timezone: contextTimezone(w.data?.plan?.data, c) ?? "" })}/>)}
            <FormField testID="tour-timezone" label="Actual destination IANA timezone" value={d.timezone} editable={!a.busy} onChangeText={timezone => draft.set({ ...d, timezone })}/>
            <FormField testID="tour-time" label="Local start time (with seconds when supplied)" value={d.time} editable={!a.busy} onChangeText={time => draft.set({ ...d, time })}/>
            <FormField testID="tour-duration" label="Duration in minutes" value={d.duration} editable={!a.busy} onChangeText={duration => draft.set({ ...d, duration })}/>
            <FormField testID="tour-notes" label="Supplied pickup / stop / tour notes" value={d.notes} multiline editable={!a.busy} onChangeText={notes => draft.set({ ...d, notes })}/>
            <SectionCard title="Child places / supplied stops">{w.data?.places.map(p => <ActionButton key={p.id} testID={`tour-child-${p.id}`} label={`${d.children.includes(p.id) ? "Included: " : "Include "}${p.data.display_name ?? p.data.name}`} disabled={a.busy} variant="secondary" onPress={() => draft.set({ ...d, children: d.children.includes(p.id) ? d.children.filter(id => id !== p.id) : [...d.children, p.id] })}/>)}</SectionCard>
            <SectionCard title="Meals explicitly included">{["BREAKFAST", "LUNCH", "DINNER"].map(meal => <ActionButton key={meal} label={`${d.meals.includes(meal) ? "Included: " : "Include "}${meal.toLowerCase()}`} disabled={a.busy} variant="secondary" onPress={() => draft.set({ ...d, meals: d.meals.includes(meal) ? d.meals.filter(m => m !== meal) : [...d.meals, meal] })}/>)}<ScalableText>Unselected meals are not claimed as supplied.</ScalableText></SectionCard>
            <ActionButton label={d.pinned ? "Unpin this manual tour" : "Pin this manual tour timing"} disabled={a.busy} variant="secondary" onPress={() => draft.set({ ...d, pinned: !d.pinned })}/>
            {review.preview && <ScalableText>{review.preview.conflicts.red_errors.length ? "Blocking constraints require review; this tour has not been saved." : "Current composite interval validated. Hours/travel without facts remain unverified."}</ScalableText>}
            <ActionButton testID="tour-save" label="Save manual tour" loading={a.busy} busyLabel="Saving composite tour…" disabled={!payload || !review.preview || review.preview.conflicts.red_errors.length > 0 || a.busy || !w.writable} onPress={() => { if (!payload || !review.preview) return; void a.run(() => w.runtime.queueScheduleItemCreateLocalFirst({ tripId, itemId: d.id, payload, expectedSourceKey: review.preview!.sourceKey, onLocalCommit: draft.committed }), () => { draft.clear(); if (d.context) rememberDay(w.accountId, tripId, d.context); router.dismissTo(`/trips/${encodeURIComponent(tripId)}/plan`); }); }}/>
            <ActionButton label="Record an external reservation in Bookings" variant="secondary" disabled={a.busy} onPress={() => router.push(`/trips/${encodeURIComponent(tripId)}/records/booking`)}/>
            <ActionButton testID="tour-cancel" label="Cancel changes" variant="secondary" disabled={a.busy} onPress={() => { draft.clear(); router.back(); }}/>
        </>}
    </ExecutionShell>;
}
