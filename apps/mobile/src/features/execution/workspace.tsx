import React, { useEffect, useRef, useState } from "react";
import { View } from "react-native";
import { useLocalSearchParams, useRouter } from "expo-router";
import { useAppRuntime } from "@/bootstrap/providers";
import { normalizeTripPlanWire } from "@/features/r1_1/wireNormalizers";
import { PlanningFooter } from "@/features/plan/planningContext";
import type { VisibleEntityOverlay } from "@/platform/sync/syncStore";
import type { ExecutionEditorIntent } from "@/platform/sync/offlineExecution";
import { ActionButton, AdaptiveScreenContainer, ScalableText, SectionCard } from "@/shared/ui/ScalablePrimitives";
import { StateBanner } from "@/shared/ui/StateBanner";
import { en } from "@/i18n/en";
import { beginAccountDraftEdit, clearAccountDraft, clearCommittedAccountDraft, draftLease, readAccountDraft, subscribeCommittedDraft, writeAccountDraft } from "@/shared/ui/accountDraftStore";
import { DraftForm, type DraftFormScope } from "@/shared/ui/DraftForm";
import { beginDraftAction } from "@/shared/ui/draftCheckpoint";
import { mergeRestoredExecutionDraft } from "@/shared/ui/draftPolicies";
import { RecoveryActions, type RecoveryActionController } from "./RecoveryActions";

export const textValue = (value: unknown, fallback = "") => typeof value === "string" ? value : value == null ? fallback : String(value);
export const listValue = (value: unknown): Record<string, unknown>[] => Array.isArray(value) ? value.filter(v => v && typeof v === "object") : [];
export const label = (value: unknown) => textValue(value).toLowerCase().replace(/[_.]/g, " ").replace(/^./, c => c.toUpperCase());
export const executionErrorMessage = (error: unknown) => (error instanceof Error ? error.message : textValue(error, "This change could not be saved. Your draft is retained.")).replace(/^[A-Z][A-Z0-9_]+:\s*/, "");
export const executionItemKey = (item: VisibleEntityOverlay) => textValue(item.data.item_key, item.id);
export function visitLabel(w: ExecutionWorkspace, legKey: unknown, dayTripKey?: unknown): string {
    const leg = w.normalized?.legs.find(l => l.legKey === legKey);
    const dt = w.normalized?.dayTrips.find(d => d.dayTripKey === dayTripKey);
    return `${leg ? `${leg.cityCode} · Visit ${leg.position + 1}` : "Saved visit"}${dayTripKey ? ` · Return day trip${dt ? ` to ${dt.cityCode}` : " (destination unavailable)"}` : ""}`;
}
export function useExecutionData(tripId: string) {
    const runtime = useAppRuntime();
    const accountId = runtime.accountProfile?.accountId;
    const trip = runtime.trips.find(t => t.id === tripId);
    const key = `${accountId}:${runtime.sessionPhase}:${tripId}`;
    const active = useRef(key); active.current = key;
    const [retry, setRetry] = useState(0);
    const [state, setState] = useState<{ key: string; loading: boolean; error: string | null; data: null | {
        plan: VisibleEntityOverlay | null; budget: VisibleEntityOverlay | null; items: readonly VisibleEntityOverlay[]; bookings: readonly VisibleEntityOverlay[];
        lodgings: readonly VisibleEntityOverlay[]; checklist: readonly VisibleEntityOverlay[]; places: readonly VisibleEntityOverlay[];
        availability: string;
    } }>({ key, loading: true, data: null, error: null });
    useEffect(() => {
        let cancelled = false;
        if (!accountId || runtime.sessionPhase !== "AUTHENTICATED" || !trip) return;
        setState(s => ({ key, loading: true, error: null, data: s.key === key ? s.data : null }));
        void Promise.all([runtime.loadTripPlan(tripId), runtime.loadTripScheduleItems(tripId), runtime.loadTripBookings(tripId), runtime.loadTripLodgings(tripId), runtime.loadTripChecklist(tripId), runtime.loadLocalPlaces(), runtime.loadTripBudget(tripId)])
            .then(([plan, items, bookings, lodgings, checklist, places, budget]) => {
                if (cancelled || active.current !== key) return;
                const availability = [items, bookings, lodgings, checklist].every(r => r.availability === "READY") ? "READY" : "V3_BOOTSTRAP_REQUIRED";
                setState({ key, loading: false, error: null, data: { plan, budget, items: items.data ?? [], bookings: bookings.data ?? [], lodgings: lodgings.data ?? [], checklist: checklist.data ?? [], places, availability } });
            }).catch(() => { if (!cancelled && active.current === key) setState({ key, loading: false, data: null, error: "Saved trip data is unavailable. Retry after checking access and sync." }); });
        return () => { cancelled = true; };
    }, [key, trip?.version, runtime.localDataRevision, retry, runtime.loadTripPlan, runtime.loadTripScheduleItems, runtime.loadTripBookings, runtime.loadTripLodgings, runtime.loadTripChecklist, runtime.loadLocalPlaces, runtime.loadTripBudget]);
    const data = active.current === state.key && runtime.sessionPhase === "AUTHENTICATED" && trip ? state.data : null;
    const source = JSON.stringify([key, runtime.localDataRevision, trip?.version, data]);
    const current = useRef(source); current.current = source;
    const normalized = data?.plan ? normalizeTripPlanWire(data.plan.data, { startAtUtc: trip?.startAtUtc, endAtUtc: trip?.endAtUtc, startTimezone: trip?.startTimezone }) : null;
    return { runtime, trip, accountId, key, source, current, data, normalized, loading: state.loading, error: state.error, reload: () => setRetry(n => n + 1), writable: Boolean(trip && ["PLANNING", "ACTIVE"].includes(trip.status) && data?.availability === "READY" && runtime.protocolState !== "UPGRADE_REQUIRED") };
}
export type ExecutionWorkspace = ReturnType<typeof useExecutionData> & { recoveryOperationId?: string; recoveryIntent?: ExecutionEditorIntent };

/** Uses the store's ordered recovery basis, never the stale intent's optimistic image. */
export function useEditorWorkspace(tripId: string, operationId?: string): ExecutionWorkspace {
    const w = useExecutionData(tripId);
    const identity = `${w.key}:${operationId ?? ""}`;
    const [loaded, setLoaded] = useState<{ key: string; loading: boolean; data: Awaited<ReturnType<typeof w.runtime.loadExecutionRecoveryEditorLocalFirst>> | null; error: string | null }>({ key: identity, loading: true, data: null, error: null });
    useEffect(() => { let cancelled = false; if (!operationId) return;
        setLoaded(s => ({ key: identity, loading: true, data: s.key === identity ? s.data : null, error: null }));
        void w.runtime.loadExecutionRecoveryEditorLocalFirst(operationId).then(data => { if (!cancelled) setLoaded({ key: identity, loading: false, data, error: null }); }).catch(e => { if (!cancelled) setLoaded({ key: identity, loading: false, data: null, error: e instanceof Error ? e.message : "Recovery data unavailable." }); });
        return () => { cancelled = true; };
    }, [identity, w.runtime.localDataRevision]);
    const recovered = operationId && loaded.key === identity && w.runtime.sessionPhase === "AUTHENTICATED" && w.runtime.conflicts.some(c => c.operationId === operationId) ? loaded.data : null;
    const source = operationId ? JSON.stringify([identity, w.runtime.localDataRevision, recovered]) : w.source;
    const current = useRef(source); current.current = source;
    if (!operationId) return w;
    const trip = recovered?.trip.id === tripId ? recovered.trip : w.trip;
    return { ...w, trip, data: recovered && recovered.trip.id === tripId ? { plan: recovered.plan, budget: recovered.budget, items: recovered.scheduleItems, bookings: recovered.bookings, lodgings: recovered.lodgings, checklist: recovered.checklistItems, places: recovered.places, availability: "READY" } : null,
        normalized: recovered?.plan ? normalizeTripPlanWire(recovered.plan.data, { startAtUtc: trip?.startAtUtc, endAtUtc: trip?.endAtUtc, startTimezone: trip?.startTimezone }) : null,
        loading: loaded.loading || !recovered, error: loaded.error, source, current,
        writable: Boolean(recovered && ["PLANNING", "ACTIVE"].includes(recovered.trip.status) && w.runtime.protocolState !== "UPGRADE_REQUIRED"),
        recoveryOperationId: operationId, recoveryIntent: recovered ? { commandType: recovered.operation.commandType, entityId: recovered.operation.entityId, payload: JSON.parse(recovered.operation.payloadJson) } : undefined };
}

/** RAM draft only. A trip revoke joins the existing account/scope purge path. */
export function useExecutionDraft<T>(w: ExecutionWorkspace, task: string, initial: T | null) {
    const draftKey = `b53:${w.trip?.id ?? "unavailable"}:${task}`;
    const scope = `${w.accountId}:${draftKey}`;
    const instance = useRef({});
    const mounted=useRef(true);useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
    const lease=useRef({scope,value:draftLease(w.accountId??"",draftKey)});
    if(lease.current.scope!==scope)lease.current={scope,value:draftLease(w.accountId??"",draftKey)};
    const renderLease=lease.current.value;
    const [state, setState] = useState<{ scope: string; value: T | null }>({ scope, value: null });
    useEffect(() => {
        if (!initial || !w.trip || !w.accountId || w.runtime.sessionPhase !== "AUTHENTICATED") return;
        setState(s => {
            if(s.scope===scope&&s.value!==null)return s;
            const restored=readAccountDraft<T>(w.accountId,draftKey);
            return {scope,value:restored&&typeof restored==="object"?mergeRestoredExecutionDraft(initial,restored):initial};
        });
    }, [scope, Boolean(initial), w.runtime.sessionPhase,state.scope===scope&&state.value!==null]);
    const value = state.scope === scope ? state.value : null;
    useEffect(() => subscribeCommittedDraft((account, key, submitted, origin,submittedLease) => {
        const own=lease.current.value;
        const sameGeneration=submittedLease&&own.all===submittedLease.all&&own.account===submittedLease.account&&own.trip===submittedLease.trip&&own.entry===submittedLease.entry;
        if (origin !== instance.current && account === w.accountId && key === draftKey) setState(s => s.scope === scope && (sameGeneration||s.value === submitted) ? { scope, value: null } : s);
    }), [scope]);
    useEffect(() => { if (value !== null && w.trip && w.runtime.sessionPhase === "AUTHENTICATED") writeAccountDraft(w.accountId, draftKey, value,renderLease); }, [value, scope, w.runtime.sessionPhase, Boolean(w.trip),renderLease]);
    const editingStarted=()=>{
        if(!mounted.current||!w.accountId||!w.trip||w.runtime.sessionPhase!=="AUTHENTICATED")return;
        const next=beginAccountDraftEdit(w.accountId,draftKey,lease.current.value);
        if(next)lease.current={scope,value:next};
    };
    return { value, set: (value: T) => {writeAccountDraft(w.accountId,draftKey,value,lease.current.value);setState({scope,value});}, editingStarted,
        clear: () => clearAccountDraft(w.accountId, draftKey,lease.current.value), committed: () => clearCommittedAccountDraft(w.accountId, draftKey, value, instance.current,lease.current.value), draftKey };
}

/** Synchronous single flight, scoped before and after the final runtime await. */
export function useExecutionAction(w: ExecutionWorkspace) {
    const gate = useRef(false); const mounted = useRef(true);
    useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
    const [busy, setBusy] = useState(false); const [error, setError] = useState<string | null>(null);
    const identity = useRef(w.key); identity.current = w.trip ? w.key : `${w.key}:unavailable`;
    const run = async (action: () => Promise<unknown>, done?: () => void) => {
        if (gate.current || !w.trip || w.runtime.sessionPhase !== "AUTHENTICATED") return;
        const finishDraftAction=beginDraftAction();if(!finishDraftAction)return;
        gate.current = true; setBusy(true); setError(null);
        const key = w.key;
        try { await action(); if (mounted.current && identity.current === key) done?.(); }
        catch (e) { if (mounted.current && identity.current === key) setError(executionErrorMessage(e)); }
        finally { gate.current = false; if (mounted.current) setBusy(false); finishDraftAction(); }
    };
    return { busy, error, run, isBusy: () => gate.current, clearError: () => setError(null) };
}

export function ExecutionShell({ w, title, children, testID, active = "plan", busy = false, action, draftScope }: { w: ExecutionWorkspace; title: string; children?: React.ReactNode; testID: string; active?: "plan" | "more"; busy?: boolean; action?: RecoveryActionController; draftScope?:DraftFormScope }) {
    if (!w.trip) return <AdaptiveScreenContainer testID="execution-trip-unavailable"><StateBanner tone="warning" title="Trip unavailable" message="This trip is unavailable or access was removed. Protected fields and navigation are hidden."/></AdaptiveScreenContainer>;
    return <AdaptiveScreenContainer testID={testID}><ScalableText accessibilityRole="header" style={{ fontSize: 28, fontWeight: "500" }}>{title}</ScalableText>
        <ScalableText>{w.trip?.title ?? "Trip unavailable"}</ScalableText>
          {w.runtime.protocolState === "UPGRADE_REQUIRED" && <StateBanner testID="execution-upgrade-required" tone="warning" title={en.b54.updateTitle} message={en.b54.updateBody}/>}
          {!["PLANNING", "ACTIVE"].includes(w.trip.status) && <StateBanner testID="execution-retained-records" tone="info" title={en.b54.retainedTitle} message={en.b54.retainedBody}/>}
        {w.loading && <ScalableText>Loading saved trip data…</ScalableText>}
        {w.error && <StateBanner tone="error" title="Data unavailable" message={w.error} actionLabel="Retry" onAction={w.reload}/>}
        {w.data?.availability === "V3_BOOTSTRAP_REQUIRED" && <StateBanner tone="info" title="Update saved data" message="Sync v3 bootstrap must finish before these records are available. This is not an empty collection."/>}
        {w.recoveryOperationId && w.trip && action && <RecoveryActions tripId={w.trip.id} operationId={w.recoveryOperationId} action={action}/>}
        {w.data?.availability === "READY" && (draftScope?<DraftForm scope={draftScope}>{children}</DraftForm>:children)}
        <View pointerEvents={busy ? "none" : "auto"} accessibilityElementsHidden={busy} importantForAccessibility={busy ? "no-hide-descendants" : "auto"}><PlanningFooter tripId={w.trip?.id ?? ""} active={active}/></View>
    </AdaptiveScreenContainer>;
}
export function ActionError({ message }: { message: string | null }) { return message ? <StateBanner tone="error" title="Change not saved" message={executionErrorMessage(message)}/> : null; }
export function RecordSummary({ record, w }: { record: VisibleEntityOverlay; w?: ExecutionWorkspace }) {
    return <SectionCard title={textValue(record.data.title ?? record.data.name, "Saved record")}><ScalableText>{`${label(record.data.execution_status ?? record.data.status ?? record.data.plan_status)} · Day ${record.data.day_index ?? record.data.scheduled_day ?? "unassigned"} · ${w ? visitLabel(w, record.data.leg_key ?? record.data.target_id, record.data.day_trip_key) : "Saved visit"}`}</ScalableText>
        <ScalableText>{`${record.data.start_utc ?? record.data.local_date ?? "Dates not set"} · ${record.data.local_time ?? "Time not set"} · ${record.data.iana_timezone ?? "Timezone unknown"}`}</ScalableText>
        <ScalableText>{record.syncBadge === "Pending sync" ? "Saved on this device · Waiting to sync" : "Saved record"}</ScalableText></SectionCard>;
}
export function useExecutionReturn(tripId: string) { const router = useRouter(); const p=useLocalSearchParams<{returnTo?:string}>(); return () => router.dismissTo(`/trips/${encodeURIComponent(tripId)}/${p.returnTo === "plan" ? "plan" : "today"}`); }
