import React, { useState } from "react";
import { View } from "react-native";
import { useRouter } from "expo-router";
import { ActionButton, AdaptiveScreenContainer, FormField, ScalableText, SectionCard } from "@/shared/ui/fontLayout";
import { StateBanner } from "@/shared/ui/StateBanner";
import { colors, radii } from "@/shared/ui/tokens";
import { foldVietnameseText, formatOpeningHoursWire, localitiesMatch } from "@/features/r1_1/wireNormalizers";
import { contextIsCurrent, contextLabel, contextParams, dayContexts, placeFitsContext, PlanningFooter, rememberDay, usePlanningData, type DayContext } from "@/features/plan/planningContext";
import { isScheduledPlaceVisit, visitsForPlace } from "../placeVisitPresentation";
import { useAccountDraftScope, useDraftField } from "@/shared/ui/useAccountDraftScope";
import { withDraftAction } from "@/shared/ui/draftCheckpoint";
export function TripPlacesScreen({ tripId, context, savedOnly = false, placeId }: {
    tripId: string;
    context?: DayContext | null;
    savedOnly?: boolean;
    placeId?: string;
}) {
    const { data, runtime, trip, accountId, error, loading, retry } = usePlanningData(tripId);
    const router = useRouter();
    const draftOwnership=useAccountDraftScope(accountId,`form:${tripId}:places:${context?contextParams(context):savedOnly?"saved":"discover"}:${placeId??"list"}`,Boolean(trip)&&runtime.sessionPhase==="AUTHENTICATED");
    const [tab, setTab] = useDraftField(draftOwnership,"tab",savedOnly ? "saved" : "discover");
    const [query, setQuery] = useDraftField(draftOwnership,"query","");
    const [category, setCategory] = useDraftField(draftOwnership,"category","All");
    const [mustGo, setMustGo] = useDraftField(draftOwnership,"mustGo",false);
    const [browseVisit, setBrowseVisit] = useDraftField<string | null>(draftOwnership,"browseVisit",null);
    const [includeDayTrips, setIncludeDayTrips] = useDraftField(draftOwnership,"includeDayTrips",false);
    const [chooseDay, setChooseDay] = useDraftField(draftOwnership,"chooseDay",false);
    const [saving, setSaving] = useState(false);
    const busy = React.useRef(false);
    const [actionError, setActionError] = useState<string | null>(null);
    const [notice, setNotice] = useState<string | null>(null);
    const mounted = React.useRef(true);
    React.useEffect(() => () => { mounted.current = false; }, []);
    const base = `/trips/${encodeURIComponent(tripId)}`;
    const plan = data?.normalized;
    const validContext = context && plan && data?.plan && contextIsCurrent(plan, data.plan.id, context);
    const place = data?.places.find(p => p.id === placeId);
    const wishlist = data?.wishlist.find(w => w.data.place_id === placeId);
    const visits = visitsForPlace(data?.items ?? [], placeId);
    const scheduled = visits.filter(isScheduledPlaceVisit);
    const history = visits.filter(i => !isScheduledPlaceVisit(i));
    const writable = trip?.status === "PLANNING" || trip?.status === "ACTIVE";
    const intentWritable = trip?.status === "EXPLORING" || writable;
    const categories = ["All", ...new Set(data?.places.map(p => String(p.data.category || "Uncategorized")) ?? [])];
    const browseLeg = plan?.legs.find(l => l.legKey === browseVisit);
    const rows = data?.places.filter(p => {
        const wish = data.wishlist.find(w => w.data.place_id === p.id);
        return (tab !== "saved" || wish) && (!mustGo || wish?.data.priority === "MUST_GO") &&
            (category === "All" || String(p.data.category || "Uncategorized") === category) &&
            (!query || foldVietnameseText(String(p.data.display_name ?? p.data.name ?? "")).includes(foldVietnameseText(query))) &&
            (!context || !validContext || !plan || placeFitsContext(plan, context, p)) &&
            (!browseLeg || localitiesMatch(browseLeg.cityCode, browseLeg.countryCode, String(p.data.city_key ?? p.data.city ?? ""), String(p.data.country_code ?? "")) ||
                includeDayTrips && plan?.dayTrips.some(d => d.baseLegKey === browseLeg.legKey && localitiesMatch(d.cityCode, d.countryCode, String(p.data.city_key ?? p.data.city ?? ""), String(p.data.country_code ?? ""))));
    }) ?? [];
    const saveIntent = withDraftAction(async (priority: "MUST_GO" | "BACKUP") => {
        if (busy.current || !place || !intentWritable)
            return;
        busy.current = true;
        setSaving(true);
        setActionError(null);
        try {
            await runtime.queueR11CommandLocalFirst({ tripId, entityType: "wishlist_item", commandType: "wishlist.upsert", ...(wishlist ? { entityId: wishlist.id } : { baseVersion: 0 }), payload: { trip_id: tripId, place_id: place.id, priority, notes: typeof wishlist?.data.notes === "string" ? wishlist.data.notes : "" } });
            if (mounted.current)
                setNotice("Saved on this device · Waiting to sync");
        }
        catch {
            if (mounted.current)
                setActionError("This place could not be saved. Your selection is kept; check access and retry.");
        }
        finally {
            busy.current = false;
            if (mounted.current)
                setSaving(false);
        }
    });
    const schedule = (c: DayContext) => {
        if (!place || !plan || !placeFitsContext(plan, c, place))
            return;
        rememberDay(accountId, tripId, c);
        router.push(`${base}/plan/activity?${contextParams(c)}&placeId=${encodeURIComponent(place.id)}`);
    };
    if (!trip)
        return <AdaptiveScreenContainer testID="planning-trip-unavailable"><ScalableText>This trip is unavailable or access was removed.</ScalableText><ActionButton label="Back to Trips" variant="secondary" onPress={() => router.replace("/")}/></AdaptiveScreenContainer>;
    return <AdaptiveScreenContainer testID={placeId ? "place-detail-screen" : "trip-wishlist-screen"} draftScope={draftOwnership.scope}>
    <ScalableText accessibilityRole="header" style={{ fontSize: 28, fontWeight: "500" }}>{placeId ? String(place?.data.display_name ?? "Place details") : context ? "Choose a place." : "Places worth making time for."}</ScalableText>
    {context && plan && <ScalableText testID="picker-day-context">{contextLabel(plan, context)}</ScalableText>}
    {context && !validContext && data && <StateBanner tone="warning" title="Selected day unavailable" message="This exact visit or day-trip context has changed. Return to Plan and choose the day explicitly."/>}
    {error && <StateBanner tone="error" title="Places unavailable" message={error} actionLabel="Retry" onAction={retry}/>}
    {actionError && <StateBanner tone="error" title="Save unavailable" message={actionError}/>}
    {notice && <ScalableText accessibilityLiveRegion="polite">{notice}</ScalableText>}
    {loading && <ScalableText>Loading saved place data…</ScalableText>}
    {placeId ? place ? <>
      <View testID="place-neutral-cover" style={{ backgroundColor: colors.surfaceMuted, borderRadius: radii.xl, minHeight: 120, padding: 22, justifyContent: "center" }}><ScalableText>Place image unavailable</ScalableText></View>
      <SectionCard title={String(place.data.city ?? "Location unknown")} testID="place-facts">
        <ScalableText>{String(place.data.category ?? "Category unknown")}</ScalableText>
        <ScalableText>{String(place.data.address || "Address unknown")}</ScalableText>
        <ScalableText>{`Hours: ${formatOpeningHoursWire(place.data.opening_hours)}`}</ScalableText>
        <ScalableText>{`Suggested visit: ${place.data.suggested_duration_minutes ? `${place.data.suggested_duration_minutes} min` : "Unknown"}`}</ScalableText>
        <ScalableText>{`Booking advice: ${place.data.advance_booking_advice ?? "Unknown"}`}</ScalableText>
        <ScalableText>{`Peak periods: ${place.data.peak_hours ? JSON.stringify(place.data.peak_hours) : "Unknown"}`}</ScalableText>
        <ScalableText>{`Source: ${place.data.source_type ?? "Private / unverified"} · Observed: ${place.data.observed_at_utc ?? "Unknown"} · Expires: ${place.data.expires_at_utc ?? "Unknown"}`}</ScalableText>
        {Boolean(place.data.attribution_text) && <ScalableText>{String(place.data.attribution_text)}</ScalableText>}
      </SectionCard>
      <SectionCard title={wishlist ? "Saved for this trip" : "Not saved for this trip"} testID="place-intent-state">
        {wishlist && <ScalableText>{wishlist.data.priority === "MUST_GO" ? "Must-go" : "Backup"}</ScalableText>}
        {data?.availability !== "READY" ? <ScalableText>Scheduled visits unavailable until Sync v3 bootstrap completes.</ScalableText> : scheduled.length === 0 ? <ScalableText testID="place-unscheduled">Not in your day plan</ScalableText> : scheduled.map(i => <ScalableText key={i.id}>{`Scheduled: Day ${i.data.day_index} · ${i.data.leg_key} · ${i.data.local_time ?? "Time not set"}${i.data.day_trip_key ? ` · Return day trip ${i.data.day_trip_key}` : ""}`}</ScalableText>)}
        {data?.availability === "READY" && history.map(i => <ScalableText key={i.id}>{`${i.data.execution_status === "SKIPPED" ? "History: Skipped" : "Retained visit"} · ${i.data.plan_status === "UNSCHEDULED" ? "Unscheduled" : i.data.plan_status === "NEEDS_REVIEW" ? "Needs review" : i.data.plan_status === "SCHEDULED" ? "Timing retained" : "Status unknown"} · Day ${i.data.day_index ?? "unassigned"} · ${i.data.leg_key ?? "Visit unavailable"}${i.data.day_trip_key ? ` · Return day trip ${i.data.day_trip_key}` : ""}`}</ScalableText>)}
        <ScalableText>Saving changes trip intent only. It does not add a day, time or scheduled visit.</ScalableText>
        <ActionButton testID="place-save-must" label={saving ? "Saving…" : "Save as Must-go"} loading={saving} disabled={!intentWritable || saving} onPress={() => void saveIntent("MUST_GO")}/>
        <ActionButton testID="place-save-backup" label={saving ? "Saving…" : "Save as Backup"} variant="secondary" disabled={!intentWritable || saving} onPress={() => void saveIntent("BACKUP")}/>
      </SectionCard>
      <ActionButton testID="place-schedule" label="Schedule a visit" variant="secondary" disabled={!writable || data?.availability !== "READY" || saving} onPress={() => setChooseDay(!chooseDay)}/>
      {!writable && <ScalableText>Confirm a route in an editable trip before scheduling a visit.</ScalableText>}
      {chooseDay && plan && data?.plan && <SectionCard title="Choose an eligible day and visit" testID="place-eligible-days">
        {dayContexts(plan, data.plan.id).flatMap(c => [c, ...plan.dayTrips.filter(d => d.baseLegKey === c.legKey && d.scheduledDay === c.day).map(d => ({ ...c, dayTripKey: d.dayTripKey }))]).filter(c => placeFitsContext(plan, c, place)).map(c => <ActionButton testID={`place-day-${c.legKey}-${c.day}${c.dayTripKey ? `-${c.dayTripKey}` : ""}`} key={contextParams(c)} label={contextLabel(plan, c)} variant="secondary" onPress={() => schedule(c)}/>)}
        <ScalableText>Outside-city visits need an exact return day trip, with departure, return and travel allowance on that day.</ScalableText>
        <ActionButton label="Set up or review return day trip" variant="secondary" onPress={() => router.push(`${base}/plan/tools`)}/>
      </SectionCard>}
    </> : !loading && <ScalableText>Place unavailable in this account's saved data.</ScalableText> : <>
      {!context && <View style={{ gap: 8 }}><ActionButton label="Discover" variant={tab === "discover" ? "primary" : "secondary"} onPress={() => setTab("discover")}/><ActionButton testID="places-saved-tab" label="Saved for this trip" variant={tab === "saved" ? "primary" : "secondary"} onPress={() => setTab("saved")}/></View>}
      {!context && plan && <SectionCard title="City / visit" testID="places-visit-filter">
        <ActionButton label="All available cities" variant={!browseVisit ? "primary" : "secondary"} onPress={() => setBrowseVisit(null)}/>
        {plan.legs.map(leg => <ActionButton key={leg.legKey} label={`${leg.cityCode} · Visit ${leg.position + 1}`} variant={browseVisit === leg.legKey ? "primary" : "secondary"} onPress={() => setBrowseVisit(leg.legKey)}/>)}
        <ActionButton label={includeDayTrips ? "Include return day-trip destinations: On" : "Include return day-trip destinations: Off"} variant={includeDayTrips ? "primary" : "secondary"} onPress={() => setIncludeDayTrips(!includeDayTrips)}/>
      </SectionCard>}
      <FormField testID="places-query" label="Find a saved or cached place" value={query} onChangeText={setQuery}/>
      <SectionCard title="Categories">{categories.map(c => <ActionButton key={c} label={c} variant={category === c ? "primary" : "secondary"} onPress={() => setCategory(c)}/>)}
        <ActionButton testID="places-must-filter" label={mustGo ? "Must-go filter: On" : "Must-go filter: Off"} variant={mustGo ? "primary" : "secondary"} onPress={() => setMustGo(!mustGo)}/>
      </SectionCard>
      <ScalableText>{runtime.isOffline ? "Offline · Cached and private places available. Live discovery is unavailable." : "Saved and cached source data. Open search to check current provider availability."}</ScalableText>
      {rows.map(p => {
                const wish = data?.wishlist.find(w => w.data.place_id === p.id);
                return <SectionCard key={p.id} title={String(p.data.display_name ?? p.data.name ?? "Unnamed place")}>
        <ScalableText>{`${p.data.city ?? "City unknown"} · ${p.data.category ?? "Category unknown"}${wish ? wish.data.priority === "MUST_GO" ? " · Must-go" : " · Backup" : ""}`}</ScalableText>
        <ScalableText testID={`place-schedule-state-${p.id}`}>{data?.availability !== "READY" ? "Scheduled visits unavailable" : visitsForPlace(data.items, p.id).filter(isScheduledPlaceVisit).map(i => `Scheduled Day ${i.data.day_index} · ${i.data.leg_key}${i.data.day_trip_key ? ` · Return day trip ${i.data.day_trip_key}` : ""}`).join("; ") || "Not in your day plan"}</ScalableText>
        <ActionButton testID={`places-open-${p.id}`} label={context ? "Choose place" : "View place"} variant="secondary" disabled={Boolean(context && !validContext)} onPress={() => context ? router.push(`${base}/plan/activity?${contextParams(context)}&placeId=${encodeURIComponent(p.id)}&returnTo=plan`) : router.push(`${base}/places/${encodeURIComponent(p.id)}`)}/>
      </SectionCard>;
            })}
      {!loading && !error && rows.length === 0 && <SectionCard testID="wishlist-empty-card"><ScalableText>No matching {tab === "saved" ? "saved trip" : "cached"} places. Try another category, search, or create a private place.</ScalableText></SectionCard>}
      <ActionButton testID="places-search-private" label="Search or create a private place" variant="secondary" onPress={() => router.push(`${base}/places/add${context ? `?${contextParams(context)}&returnTo=plan` : ""}`)}/>
      {context && <ActionButton label="Review selected-day return trip / travel window" variant="secondary" onPress={() => router.push(`${base}/plan/tools`)}/>}
      {!context && <ActionButton label="Manage saved places & hours overrides" variant="secondary" onPress={() => router.push(`${base}/wishlist/manage`)}/>}
    </>}
    <ActionButton testID="wishlist-back-button" label="Back" variant="secondary" disabled={saving} onPress={() => router.back()}/>
    <PlanningFooter tripId={tripId} active={context ? "plan" : "places"}/>
  </AdaptiveScreenContainer>;
}
