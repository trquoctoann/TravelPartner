import React, { useEffect, useRef, useState } from "react";
import { useRouter } from "expo-router";
import { useAppRuntime } from "@/bootstrap/providers";
import { normalizeTripPlanWire, localitiesMatch, type NormalizedTripPlanWire } from "@/features/r1_1/wireNormalizers";
import type { VisibleEntityOverlay } from "@/platform/sync/syncStore";
import { readAccountDraft, writeAccountDraft } from "@/shared/ui/accountDraftStore";
import { TripNavigationBar, type TripNavDestination } from "@/shared/ui/NavigationBar";
import { SyncStatusLine } from "@/shared/ui/SyncStatusLine";
export interface DayContext {
    readonly planId: string;
    readonly legKey: string;
    readonly day: number;
    readonly side: "STAY" | "ORIGIN" | "DESTINATION";
    readonly dayTripKey?: string;
    readonly planRevision: number;
}
export function dayContexts(plan: NormalizedTripPlanWire, planId: string): DayContext[] {
    const result: DayContext[] = [];
    for (let day = 1; day <= plan.totalDays; day += 1) {
        const visits = plan.legs.filter(l => l.startDay <= day && l.endDay >= day);
        visits.forEach((leg, i) => result.push({ planId, legKey: leg.legKey, day,
            side: visits.length < 2 ? "STAY" : i === visits.length - 1 ? "DESTINATION" : "ORIGIN",
            planRevision: plan.planRevision }));
    }
    return result;
}
export function contextLabel(plan: NormalizedTripPlanWire, context: DayContext): string {
    const leg = plan.legs.find(l => l.legKey === context.legKey);
    const dt = plan.dayTrips.find(d => d.dayTripKey === context.dayTripKey);
    return `Day ${context.day} · ${leg?.cityCode ?? "Visit unavailable"} · Visit ${(leg?.position ?? 0) + 1}${context.side === "STAY" ? "" : ` · Transfer ${context.side.toLowerCase()}`}${dt ? ` · Return day trip to ${dt.cityCode}` : ""}`;
}
export function dateForDay(plan: NormalizedTripPlanWire, day: number): string | null {
    if (!plan.tripStartDate)
        return null;
    const date = new Date(`${plan.tripStartDate}T00:00:00Z`);
    date.setUTCDate(date.getUTCDate() + day - 1);
    return Number.isNaN(date.getTime()) ? null : date.toISOString().slice(0, 10);
}
export function contextTimezone(planWire: Readonly<Record<string, unknown>> | undefined, context: DayContext | null, place?: VisibleEntityOverlay): string | null {
    if (context?.dayTripKey)
        return typeof place?.data.iana_timezone === "string" ? place.data.iana_timezone : null;
    const legs = Array.isArray(planWire?.legs) ? planWire.legs as Record<string, unknown>[] : [];
    const leg = legs.find(l => (l.leg_key ?? l.leg_id) === context?.legKey);
    return typeof leg?.timezone === "string" && leg.timezone.trim() ? leg.timezone : null;
}
export function contextIsCurrent(plan: NormalizedTripPlanWire, id: string, context: DayContext): boolean {
    if (id !== context.planId || !dayContexts(plan, id).some(c => c.legKey === context.legKey && c.day === context.day && c.side === context.side))
        return false;
    return !context.dayTripKey || plan.dayTrips.some(d => d.dayTripKey === context.dayTripKey && d.baseLegKey === context.legKey && d.scheduledDay === context.day);
}
export function placeFitsContext(plan: NormalizedTripPlanWire, context: DayContext, place: VisibleEntityOverlay): boolean {
    const leg = plan.legs.find(l => l.legKey === context.legKey);
    const dt = context.dayTripKey ? plan.dayTrips.find(d => d.dayTripKey === context.dayTripKey && d.baseLegKey === context.legKey && d.scheduledDay === context.day) : null;
    if (!leg || (context.dayTripKey && !dt))
        return false;
    return localitiesMatch(dt?.cityCode ?? leg.cityCode, dt?.countryCode ?? leg.countryCode, String(place.data.city_key ?? place.data.city ?? ""), String(place.data.country_code ?? ""));
}
export function contextParams(c: DayContext): string {
    return Object.entries(c).filter(([, v]) => v !== undefined).map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`).join("&");
}
export function parseDayContext(params: Record<string, string | string[] | undefined>): DayContext | null {
    const value = (key: string) => Array.isArray(params[key]) ? params[key]?.[0] : params[key];
    const day = Number(value("day"));
    const revision = Number(value("planRevision"));
    const side = value("side");
    if (!value("planId") || !value("legKey") || !Number.isInteger(day) || day < 1 || day > 90 || !Number.isInteger(revision) || !["STAY", "ORIGIN", "DESTINATION"].includes(side ?? ""))
        return null;
    return { planId: value("planId")!, legKey: value("legKey")!, day, side: side as DayContext["side"], planRevision: revision, ...(value("dayTripKey") ? { dayTripKey: value("dayTripKey") } : {}) };
}
interface PlanningData {
    plan: VisibleEntityOverlay | null;
    normalized: NormalizedTripPlanWire | null;
    items: readonly VisibleEntityOverlay[];
    places: readonly VisibleEntityOverlay[];
    wishlist: readonly VisibleEntityOverlay[];
    availability: string;
}
/** Render projection only. Runtime/store remain the authority; every read is attachment scoped. */
export function usePlanningData(tripId: string) {
    const runtime = useAppRuntime();
    const { accountProfile, sessionPhase, localDataRevision, loadTripPlan, loadTripScheduleItems, loadLocalPlaces, loadTripWishlist } = runtime;
    const accountId = accountProfile?.accountId;
    const key = `${accountId}:${sessionPhase}:${tripId}`;
    const active = useRef(key);
    active.current = key;
    const [retry, setRetry] = useState(0);
    const [state, setState] = useState<{
        key: string;
        data: PlanningData | null;
        error: string | null;
        loading: boolean;
    }>({ key, data: null, error: null, loading: true });
    const trip = runtime.trips.find(t => t.id === tripId);
    useEffect(() => {
        let cancelled = false;
        if (sessionPhase !== "AUTHENTICATED" || !accountId || !trip)
            return;
        setState(s => ({ key, data: s.key === key ? s.data : null, error: null, loading: true }));
        void Promise.all([loadTripPlan(tripId), loadTripScheduleItems(tripId), loadLocalPlaces(), loadTripWishlist(tripId)]).then(([plan, items, places, wishlist]) => {
            if (cancelled || active.current !== key)
                return;
            setState({ key, loading: false, error: null, data: { plan, normalized: plan ? normalizeTripPlanWire(plan.data, { startAtUtc: trip.startAtUtc, endAtUtc: trip.endAtUtc, startTimezone: trip.startTimezone }) : null,
                    items: items.data ?? [], availability: items.availability, places, wishlist } });
        }).catch(() => { if (!cancelled && active.current === key)
            setState(s => ({ ...s, key, loading: false, error: "Saved planning data could not be loaded. Retry when access is available." })); });
        return () => { cancelled = true; };
    }, [key, accountId, sessionPhase, trip?.version, localDataRevision, retry, loadTripPlan, loadTripScheduleItems, loadLocalPlaces, loadTripWishlist, tripId]);
    const visible = state.key === key && sessionPhase === "AUTHENTICATED" && trip;
    return { runtime, trip, accountId, data: visible ? state.data : null, error: visible ? state.error : sessionPhase === "AUTHENTICATED" && !trip ? "This trip is unavailable or access was removed." : null, loading: sessionPhase !== "AUTHENTICATED" || Boolean(trip && state.loading), retry: () => setRetry(r => r + 1) };
}
export function rememberDay(accountId: string | undefined, tripId: string, context: DayContext): void {
    writeAccountDraft(accountId, `plan-day:${tripId}`, context);
}
export function recalledDay(accountId: string | undefined, tripId: string): DayContext | null {
    return readAccountDraft(accountId, `plan-day:${tripId}`);
}
export function PlanningFooter({ tripId, active }: {
    tripId: string;
    active: TripNavDestination;
}) {
    const r = useAppRuntime();
    const router = useRouter();
    // VisibleTripView already aggregates every trip-scoped operation, including schedule/wishlist
    // effects. Reuse that coordinator projection rather than starting a competing status read.
    const trip = r.trips.find(t => t.id === tripId);
    const base = `/trips/${encodeURIComponent(tripId)}`;
    return <>
    <SyncStatusLine protocolState={r.protocolState} authSyncState={r.authSyncState} isOffline={r.isOffline} isSyncing={r.isSyncing} lastSyncedAt={r.lastSyncedAt} pendingCount={trip?.pendingCount ?? 0} failedCount={trip?.hasTerminalFailure ? 1 : 0} conflictCount={r.conflicts.filter(c => c.scopeId === `trip:${tripId}`).length} onPress={() => router.push(`${base}/more/sync`)}/>
    <TripNavigationBar active={active} onSelect={d => router.push(d === "overview" ? base : `${base}/${d}`)}/>
  </>;
}
