import React from "react";
import { ScalableText, SectionCard } from "@/shared/ui/ScalablePrimitives";
import { useExecutionData } from "./workspace";
/** Read-only supplemental context; no ambient clock or date-only midnight conversion. */
export function TodayFacts({ tripId }: { tripId: string }) {
    const w = useExecutionData(tripId);
    if (w.loading || !w.data || w.data.availability !== "READY") return null;
    const tasks = w.data.checklist.filter(t => t.data.due_date && !["DONE", "SKIPPED"].includes(String(t.data.status)));
    return <SectionCard title="Due tasks & protected context" testID="today-due-context">
        {tasks.length ? tasks.map(t => <ScalableText key={t.id}>{`${t.data.title} · Due ${t.data.due_date} (date only)`}</ScalableText>) : <ScalableText>No open dated checklist tasks in saved data.</ScalableText>}
        {w.data.bookings.filter(b => b.data.status === "ACTIVE" && b.data.is_hard_booking).map(b => <ScalableText key={b.id}>{`${b.data.title} · Start ${b.data.start_utc ?? b.data.local_time ?? "Time unknown"} · Check-in/access buffer ${b.data.check_in_buffer_minutes ?? "Unknown"} min`}</ScalableText>)}
        {w.data.items.filter(i => i.data.day_trip_key).map(i => <ScalableText key={i.id}>{`${i.data.title} · Day ${i.data.day_index} · ${i.data.leg_key} · Return day trip ${i.data.day_trip_key}`}</ScalableText>)}
    </SectionCard>;
}
