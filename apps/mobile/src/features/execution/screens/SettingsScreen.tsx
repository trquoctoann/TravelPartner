import React, { useEffect, useRef, useState } from "react";
import type { ExecutionEditorIntent } from "@/platform/sync/offlineExecution";
import { DEFAULT_TRIP_ALERT_SETTINGS } from "@/platform/sync/cursor";
import { en } from "@/i18n/en";
import { ActionButton, FormField, ScalableText, SectionCard } from "@/shared/ui/ScalablePrimitives";
import { ActionError, ExecutionShell, label, useExecutionAction, useEditorWorkspace, useExecutionDraft } from "../workspace";
import { RecordImpact, RecordSave, useRecordReview } from "../recordEditor";
const toggles = ["backtracking_enabled", "continuous_density_enabled", "long_travel_enabled", "missing_meal_enabled", "peak_overlap_enabled"] as const;
export function SettingsScreen({ tripId, operationId }: { tripId: string; operationId?: string }) {
    const w = useEditorWorkspace(tripId, operationId); const a = useExecutionAction(w);
    const resetIntent = w.recoveryIntent?.payload.reset_to_defaults === true;
    const initial = resetIntent ? { ...DEFAULT_TRIP_ALERT_SETTINGS } : { ...DEFAULT_TRIP_ALERT_SETTINGS, ...w.trip?.alertSettings, ...w.recoveryIntent?.payload };
    const draft = useExecutionDraft(w, `settings:${operationId ?? "ordinary"}`, w.trip && (!operationId || w.recoveryIntent) ? { long: String(initial.long_travel_minutes), density: String(initial.continuous_density_hours), toggles: initial, reset: resetIntent } : null); const d = draft.value;
    // Compare with actual ordered intents, not a receipt that can outlive discard or ACK.
    const [retryPending, setRetryPending] = useState(0);
    const pendingKey = JSON.stringify([w.key, w.runtime.accountProfile?.sessionEpoch, w.trip?.version, w.trip?.alertSettings, w.runtime.localDataRevision, operationId, retryPending]);
    const latestPendingKey = useRef(pendingKey); latestPendingKey.current = pendingKey;
    const [pending, setPending] = useState<{ key: string; payloads: readonly Record<string, unknown>[]; error: string | null }>({ key: "", payloads: [], error: null });
    useEffect(() => {
        let cancelled = false;
        if (!w.trip || w.runtime.sessionPhase !== "AUTHENTICATED") return;
        const load = operationId ? Promise.resolve([]) : w.runtime.loadTripPendingChanges(tripId);
        void load.then(operations => {
            if (cancelled || latestPendingKey.current !== pendingKey) return;
            const payloads = operations.filter(op => op.commandType === "trip.settings.update" && op.entityId === tripId)
                .sort((a, b) => a.seq - b.seq).map(op => JSON.parse(op.payloadJson) as Record<string, unknown>);
            setPending({ key: pendingKey, payloads, error: null });
        }).catch(() => {
            if (!cancelled && latestPendingKey.current === pendingKey) setPending({ key: pendingKey, payloads: [], error: "Saved preference changes could not be checked. Your typed values are kept; retry before saving." });
        });
        return () => { cancelled = true; };
    }, [pendingKey, operationId, tripId, w.runtime.loadTripPendingChanges]);
    const pendingReady = pending.key === pendingKey && !pending.error;
    const saved = { ...DEFAULT_TRIP_ALERT_SETTINGS, ...w.trip?.alertSettings };
    const target = pendingReady ? pending.payloads.reduce((current, payload) => payload.reset_to_defaults === true ? { ...DEFAULT_TRIP_ALERT_SETTINGS } : { ...current, ...payload }, saved) : saved;
    const sameTarget = Boolean(d && Number(d.long) === target.long_travel_minutes && Number(d.density) === target.continuous_density_hours && toggles.every(key => d.toggles[key] === target[key]));
    const alreadySubmitted = !operationId && pendingReady && pending.payloads.length > 0 && sameTarget;
    const longValid = Boolean(d && /^\d+$/.test(d.long) && Number(d.long) >= 15 && Number(d.long) <= 300);
    const densityValid = Boolean(d && /^\d+$/.test(d.density) && Number(d.density) >= 2 && Number(d.density) <= 12);
    const valid = longValid && densityValid;
    const intent: ExecutionEditorIntent | null = d && valid && pendingReady && !alreadySubmitted && (!sameTarget || operationId) && w.trip && !["COMPLETED", "CANCELLED", "ARCHIVED"].includes(w.trip.status) ? { commandType: "trip.settings.update", entityId: tripId, payload: d.reset ? { reset_to_defaults: true } : { long_travel_minutes: Number(d.long), continuous_density_hours: Number(d.density), ...Object.fromEntries(toggles.map(key => [key, d.toggles[key]])) } } : null;
    const review = useRecordReview(w, intent);
    return <ExecutionShell w={w} draftScope={{accountId:w.accountId??null,entry:draft.draftKey,editingStarted:draft.editingStarted}} action={a} busy={a.busy} title="Trip alert preferences" testID="settings-screen" active="more"><ActionError message={a.error ?? (pending.key === pendingKey ? pending.error : null)}/>
        {d && <><ScalableText>These preferences control supported Yellow warnings only. Red conflicts, security, trusted time and stale-source checks always remain visible.</ScalableText>
            {!pendingReady && <ScalableText>Checking saved preference changes before another save…</ScalableText>}
            {pending.key === pendingKey && pending.error && <ActionButton testID="settings-retry-pending" label="Retry preference status" variant="secondary" disabled={a.busy} onPress={() => setRetryPending(n => n + 1)}/>}
            <FormField testID="settings-long" label="Long travel threshold in minutes (15–300)" value={d.long} editable={!a.busy} errorText={!longValid ? en.b54.longRange : undefined} onChangeText={long => draft.set({ ...d, long, reset: false })}/>
            <FormField testID="settings-density" label="Continuous activity threshold in hours (2–12)" value={d.density} editable={!a.busy} errorText={!densityValid ? en.b54.densityRange : undefined} onChangeText={density => draft.set({ ...d, density, reset: false })}/>
            {toggles.map(key => <ActionButton key={key} testID={`settings-${key}`} label={`${label(key.replace("_enabled", ""))}: ${d.toggles[key] ? "On" : "Off"}`} disabled={a.busy} variant="secondary" onPress={() => draft.set({ ...d, toggles: { ...d.toggles, [key]: !d.toggles[key] }, reset: false })}/>)}
            <ActionButton testID="settings-reset" label="Propose default Yellow preferences for this trip" variant="secondary" disabled={a.busy} onPress={() => draft.set({ long: String(DEFAULT_TRIP_ALERT_SETTINGS.long_travel_minutes), density: String(DEFAULT_TRIP_ALERT_SETTINGS.continuous_density_hours), toggles: { ...DEFAULT_TRIP_ALERT_SETTINGS }, reset: true })}/>
            {d.reset && <ScalableText>Reset affects only this trip's seven Yellow preferences when saved. It does not reset its itinerary, history, pending work or security settings.</ScalableText>}
            {alreadySubmitted && <ScalableText testID="settings-saved" accessibilityLiveRegion="polite">{en.b54.preferencesSaved}</ScalableText>}
            <RecordImpact review={review}/><RecordSave w={w} committed={draft.committed} intent={intent} review={review} action={a} done={() => { draft.clear(); w.reload(); }} testID="settings-save"/>
        </>}
    </ExecutionShell>;
}
