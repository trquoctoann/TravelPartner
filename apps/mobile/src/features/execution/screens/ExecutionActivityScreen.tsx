import React, { useState } from "react";
import { useLocalSearchParams, useRouter } from "expo-router";
import { ActionButton, ScalableText, SectionCard } from "@/shared/ui/ScalablePrimitives";
import { contextParams, dayContexts, rememberDay } from "@/features/plan/planningContext";
import { ActionError, ExecutionShell, RecordSummary, useExecutionAction, useExecutionData, useExecutionReturn } from "../workspace";

export function ExecutionActivityScreen({ tripId, itemId }: { tripId: string; itemId: string }) {
    const w = useExecutionData(tripId); const a = useExecutionAction(w); const back = useExecutionReturn(tripId); const router = useRouter();
    const item = w.data?.items.find(i => i.id === itemId);
    const [confirmation, setConfirmation] = useState<"PLANNED" | "DONE" | "SKIPPED" | null>(null);
    const base = `/trips/${encodeURIComponent(tripId)}`; const returnParams = useLocalSearchParams<{returnTo?:string}>(); const returnFlag = returnParams.returnTo === "plan" ? "&returnTo=plan" : "";
    const flexible = item?.data.time_basis !== "FIXED_INSTANT" && item?.data.fixity === "FLEXIBLE" && item?.data.execution_status === "PLANNED" && item?.data.plan_status === "SCHEDULED";
    const context = item && w.normalized && w.data?.plan ? dayContexts(w.normalized, w.data.plan.id).find(c => c.legKey === item.data.leg_key && c.day === item.data.day_index) : null;
    return <ExecutionShell w={w} action={a} busy={a.busy} title="Activity details" testID="execution-activity-screen">
        <ActionError message={a.error}/>{item ? <><RecordSummary record={item} w={w}/>
            {item.data.kind === "COMPOSITE_TOUR" && <SectionCard title="Protected tour details"><ScalableText>{`Pickup: ${item.data.pickup_location ?? "Not supplied"}`}</ScalableText><ScalableText>{`Stops: ${Array.isArray(item.data.child_place_ids) ? item.data.child_place_ids.map(id => w.data?.places.find(p => p.id === id)?.data.display_name ?? "Saved child place").join("; ") || "Not supplied" : "Not supplied"}`}</ScalableText><ScalableText>{`Meals: ${Array.isArray(item.data.meals_included) ? item.data.meals_included.join(", ") || "Not supplied" : "Not supplied"}`}</ScalableText><ScalableText>Keep the composite tour identity. Change its reservation through the protected booking task.</ScalableText></SectionCard>}
            <ScalableText>Activity status preserves history and does not change an external reservation.</ScalableText>
            {(["DONE", "SKIPPED", "PLANNED"] as const).filter(s => s !== item.data.execution_status).map(s => <ActionButton key={s} testID={`execution-status-${s}`} label={s === "PLANNED" ? "Correct accidental status to Planned" : s === "DONE" ? "Mark as done" : "Mark as skipped"} disabled={!w.writable || a.busy} onPress={() => setConfirmation(s)}/>)}
            {confirmation && <SectionCard title="Confirm activity status"><ScalableText>{confirmation === "PLANNED" ? "Restore planned status only. This does not repair an unscheduled interval or reservation." : "Keep the saved activity and its original timing in history."}</ScalableText><ActionButton testID="execution-status-confirm" label={a.busy ? "Saving status…" : "Confirm status change"} loading={a.busy} disabled={!w.writable || a.busy} onPress={() => void a.run(() => w.runtime.queueScheduleItemSetStatusLocalFirst({ tripId, itemId, executionStatus: confirmation }), () => { setConfirmation(null); back(); })}/></SectionCard>}
            <ActionButton testID="execution-pin" label={item.data.fixity === "PINNED" ? "Unpin activity" : "Pin activity timing"} disabled={!w.writable || a.busy || item.data.fixity === "HARD_BOOKING" || item.data.execution_status === "DONE"} onPress={() => void a.run(() => w.runtime.queueScheduleItemPinToggleLocalFirst({ tripId, itemId, expectedItemData: item.data, pinned: item.data.fixity !== "PINNED" }))}/>
            {Boolean(item.data.booking_id) && <ActionButton label="Open protected booking" variant="secondary" onPress={() => router.push(`${base}/records/booking?recordId=${encodeURIComponent(String(item.data.booking_id))}`)}/>}
            {context && item.data.kind !== "COMPOSITE_TOUR" && item.data.fixity !== "HARD_BOOKING" && <ActionButton label="Edit activity" variant="secondary" onPress={() => { rememberDay(w.accountId, tripId, context); router.push(`${base}/plan/activity?${contextParams({ ...context, ...(item.data.day_trip_key ? { dayTripKey: String(item.data.day_trip_key) } : {}) })}&itemId=${encodeURIComponent(itemId)}`); }}/>}
            <ActionButton testID="execution-delay" label="Adjust delay" disabled={!w.writable || !flexible || a.busy} onPress={() => router.push(`${base}/execution/delay?itemId=${encodeURIComponent(itemId)}${returnFlag}`)}/>
            <ActionButton label="Report a disruption" disabled={!w.writable || a.busy} onPress={() => router.push(`${base}/execution/disruption?itemId=${encodeURIComponent(itemId)}${returnFlag}`)}/>
            <ActionButton label="Change travel" disabled={!w.writable || a.busy} onPress={() => router.push(`${base}/execution/transport?itemId=${encodeURIComponent(itemId)}${returnFlag}`)}/>
        </> : !w.loading && <ScalableText>This activity is no longer available.</ScalableText>}
        <ActionButton label={returnFlag ? "Return to originating Plan day" : "Return to Today"} variant="secondary" disabled={a.busy} onPress={back}/>
    </ExecutionShell>;
}
