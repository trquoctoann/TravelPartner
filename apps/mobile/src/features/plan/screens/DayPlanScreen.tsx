import React, { useState } from "react";
import { View } from "react-native";
import { useRouter } from "expo-router";
import { ActionButton, AdaptiveScreenContainer, ScalableText, SectionCard } from "@/shared/ui/fontLayout";
import { StateBanner } from "@/shared/ui/StateBanner";
import { en } from "@/i18n/en";
import { humanizeCode } from "@/features/r1_1/shared";
import { readAccountDraft, writeAccountDraft } from "@/shared/ui/accountDraftStore";
import { contextIsCurrent, contextLabel, contextTimezone, contextParams, dateForDay, dayContexts, PlanningFooter, recalledDay, rememberDay, usePlanningData, type DayContext } from "../planningContext";
export function DayPlanScreen({ tripId }: {
    tripId: string;
}) {
    const { trip, data, error, loading, retry, accountId } = usePlanningData(tripId);
    const router = useRouter();
    const [selection, setSelection] = useState<DayContext | null>(null);
    const [allDays, setAllDays] = useState(false);
    const base = `/trips/${encodeURIComponent(tripId)}`;
    const plan = data?.normalized;
    const contexts = plan && data?.plan ? dayContexts(plan, data.plan.id) : [];
    const saved = selection ?? recalledDay(accountId, tripId);
    const current = saved && plan && data?.plan && contextIsCurrent(plan, data.plan.id, saved) ? { ...saved, planRevision: plan.planRevision } : contexts.find(c => c.side !== "ORIGIN") ?? null;
    const choose = (c: DayContext) => { setSelection(c); rememberDay(accountId, tripId, c); setAllDays(false); };
    const writable = trip?.status === "PLANNING" || trip?.status === "ACTIVE";
    const navigateDay = (day: number) => { const c = contexts.filter(c => c.day === day).at(-1); if (c)
        choose(c); };
    const dayItems = data?.items.filter(i => i.data.day_index === current?.day) ?? [];
    const history = dayItems.filter(i => i.data.execution_status === "DONE" || i.data.execution_status === "SKIPPED");
    const remaining = dayItems.filter(i => !history.includes(i));
    const needsReview = remaining.filter(i => i.data.plan_status === "NEEDS_REVIEW");
    const scheduled = remaining.filter(i => !needsReview.includes(i));
    const timed = scheduled.filter(i => i.data.plan_status !== "UNSCHEDULED" && (i.data.local_time || i.data.start_utc)).sort((a, b) => String(a.data.start_utc ?? a.data.local_time).localeCompare(String(b.data.start_utc ?? b.data.local_time)));
    const deferred = scheduled.filter(i => !timed.includes(i));
    const renderItem = (item: typeof dayItems[number]) => {
        const d = item.data;
        const protectedItem = d.fixity === "HARD_BOOKING" || Boolean(d.booking_id);
        const itemContext = contexts.find(c => c.legKey === d.leg_key && c.day === d.day_index);
        return <SectionCard key={item.id} title={String(d.title || "Activity")} testID={`day-item-${item.id}`}>
      <ScalableText>{`${d.local_time ?? "Time not set"} · ${d.duration_minutes ?? "Duration unknown"}${d.duration_minutes ? " min" : ""} · ${d.iana_timezone ?? "Timezone unknown"}`}</ScalableText>
      <ScalableText>{itemContext && plan ? contextLabel(plan, { ...itemContext, dayTripKey: typeof d.day_trip_key === "string" ? d.day_trip_key : undefined }) : "Visit unavailable"}</ScalableText>
      <ScalableText>{`${humanizeCode(String(d.time_basis ?? "Time basis unknown"))} · ${humanizeCode(String(d.plan_status ?? "Status unknown"))} · ${humanizeCode(String(d.execution_status ?? "Status unknown"))}${protectedItem ? " · Protected booking" : d.fixity === "PINNED" ? " · Pinned" : ""}`}</ScalableText>
      <ActionButton testID={`day-execution-${item.id}`} label="Activity details & execution" variant="secondary" onPress={() => router.push(`${base}/execution/activity?itemId=${encodeURIComponent(item.id)}&returnTo=plan`)}/>
      {protectedItem ? <ActionButton testID={`day-booking-${item.id}`} label="Protected booking details" variant="secondary" onPress={() => router.push(d.booking_id ? `${base}/records/booking?recordId=${encodeURIComponent(String(d.booking_id))}` : `${base}/records/bookings`)}/> : writable && itemContext && !history.includes(item) && d.kind !== "COMPOSITE_TOUR" && <ActionButton testID={`day-edit-${item.id}`} label={d.local_time ? "Edit day or time" : "Choose a time"} variant="secondary" onPress={() => router.push(`${base}/plan/activity?${contextParams({ ...itemContext, dayTripKey: typeof d.day_trip_key === "string" ? d.day_trip_key : undefined })}&itemId=${encodeURIComponent(item.id)}&returnTo=plan`)}/>}
    </SectionCard>;
    };
    if (!trip)
        return <AdaptiveScreenContainer testID="planning-trip-unavailable"><ScalableText>This trip is unavailable or access was removed.</ScalableText><ActionButton label="Back to Trips" variant="secondary" onPress={() => router.replace("/")}/></AdaptiveScreenContainer>;
    return <AdaptiveScreenContainer testID="trip-plan-screen" accessibilityState={{ busy: loading }} contentOffset={{ x: 0, y: readAccountDraft<number>(accountId, `day-scroll:${tripId}:${current?.day ?? 1}`) ?? 0 }} onScroll={e => writeAccountDraft(accountId, `day-scroll:${tripId}:${current?.day ?? 1}`, e.nativeEvent.contentOffset.y)} scrollEventThrottle={100}>
    <ScalableText accessibilityRole="header" style={{ fontSize: 28, fontWeight: "500" }}>{trip?.status === "EXPLORING" ? "Your reference plan." : "Make room for the good parts."}</ScalableText>
    {error && <StateBanner tone="error" title="Planning unavailable" message={error} actionLabel="Retry" onAction={retry}/>}
    {loading && <ScalableText>Loading your saved plan…</ScalableText>}
    {data && !plan && <SectionCard title="No day plan yet"><ScalableText>Choose a route to create your days. Dates can wait.</ScalableText><ActionButton label="Explore route ideas" onPress={() => router.push(`${base}/explore`)}/></SectionCard>}
    {plan && current && <>
      {!writable && <StateBanner tone="info" title="Read-only plan" message={trip?.status === "EXPLORING" ? "Your previous plan is retained while you explore. Confirm a route to resume planning." : "This trip retains its saved records. Planning changes are unavailable in this state."}/>}
      <SectionCard testID="day-navigation">
        <ActionButton testID="day-heading" label={`Day ${current.day} of ${plan.totalDays} · ${dateForDay(plan, current.day) ?? "Dates not set"} · All days`} variant="secondary" onPress={() => setAllDays(!allDays)}/>
        <ActionButton testID="day-previous" label="Previous day" variant="secondary" disabled={current.day <= 1} onPress={() => navigateDay(current.day - 1)}/>
        <ActionButton testID="day-next" label="Next day" variant="secondary" disabled={current.day >= plan.totalDays} onPress={() => navigateDay(current.day + 1)}/>
      </SectionCard>
      {allDays && <SectionCard title="All days" testID="all-days-chooser">{plan.legs.map(leg => <View key={leg.legKey} style={{ gap: 8 }}>
        <ScalableText accessibilityRole="header">{`${leg.cityCode} · Visit ${leg.position + 1} · ${leg.timezone}`}</ScalableText>
        {contexts.filter(c => c.legKey === leg.legKey).map(c => <ActionButton key={`${c.day}:${c.side}`} testID={`choose-day-${c.legKey}-${c.day}`} variant={c.day === current.day && c.legKey === current.legKey ? "primary" : "secondary"} label={`${contextLabel(plan, c)} · ${dateForDay(plan, c.day) ?? "Dates not set"}`} onPress={() => choose(c)}/>)}
      </View>)}</SectionCard>}
      <SectionCard title={contextLabel(plan, current)} testID="day-context">
        <ScalableText>{`Destination timezone: ${contextTimezone(data?.plan?.data, current) ?? (current.dayTripKey ? "Use the destination timezone in its activity form" : "Unknown")}`}</ScalableText>
        {contexts.filter(c => c.day === current.day).map(c => <ActionButton key={c.legKey} label={contextLabel(plan, c)} variant={c.legKey === current.legKey && !current.dayTripKey ? "primary" : "secondary"} onPress={() => choose(c)}/>)}
        {plan.dayTrips.filter(d => d.scheduledDay === current.day && d.baseLegKey === current.legKey).map(d => <ActionButton key={d.dayTripKey} label={`Return day trip: ${d.cityCode} · ${d.dayTripKey}`} variant={current.dayTripKey === d.dayTripKey ? "primary" : "secondary"} onPress={() => choose({ ...current, dayTripKey: d.dayTripKey })}/>)}
        {plan.interLegTransits.filter(t => t.departureDay === current.day || (t.toLegKey === current.legKey && plan.legs.find(l => l.legKey === t.toLegKey)?.startDay === current.day)).map(t => <ScalableText key={t.transitKey}>{`Transfer: ${plan.legs.find(l => l.legKey === t.fromLegKey)?.cityCode} → ${plan.legs.find(l => l.legKey === t.toLegKey)?.cityCode} · ${t.departureMinuteOfDay === null ? "Time not set" : `${Math.floor(t.departureMinuteOfDay / 60)}:${String(t.departureMinuteOfDay % 60).padStart(2, "0")}`} · Travel ${t.estimatedDurationMinutes === null ? "unknown" : `${t.estimatedDurationMinutes} min`}`}</ScalableText>)}
      </SectionCard>
      {data?.availability !== "READY" ? <StateBanner tone="warning" title="Update saved planning data" message="A verified Sync v3 bootstrap is required before the normalized schedule can be read or changed. Existing structure remains available."/> : <>
        {timed.map(renderItem)}
        {needsReview.length > 0 && <SectionCard title={en.b54.review} testID="day-needs-review">{needsReview.map(renderItem)}</SectionCard>}
        {deferred.length > 0 && <SectionCard title={en.b54.unscheduled} testID="day-deferred">{deferred.map(renderItem)}</SectionCard>}
        {history.length > 0 && <SectionCard title={en.b54.history} testID="day-history">{history.map(renderItem)}</SectionCard>}
        {dayItems.length === 0 && <SectionCard title="This day is yours." testID="day-empty"><ScalableText>Choose a place or leave breathing room. Your days are never filled automatically.</ScalableText></SectionCard>}
        {writable && <>
          <ActionButton testID="day-add-place" label="Add a place" onPress={() => { rememberDay(accountId, tripId, current); router.push(`${base}/plan/choose-place?${contextParams(current)}`); }}/>
          <ActionButton testID="day-add-rest" label="Add free time or rest" variant="secondary" onPress={() => router.push(`${base}/plan/activity?${contextParams(current)}&returnTo=plan`)}/>
          <ActionButton testID="day-add-tour" label="Record a manual tour" variant="secondary" onPress={() => router.push(`${base}/execution/tour?${contextParams(current)}`)}/>
        </>}
      </>}
    </>}
    <ActionButton testID="plan-tools" label="Trip structure, stays & planning tools" variant="secondary" onPress={() => router.push(`${base}/plan/tools`)}/>
    <ActionButton label="Back" variant="secondary" onPress={() => router.back()}/>
    <PlanningFooter tripId={tripId} active="plan"/>
  </AdaptiveScreenContainer>;
}
