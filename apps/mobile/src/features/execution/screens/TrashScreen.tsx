import { beginDraftAction } from "@/shared/ui/draftCheckpoint";
import React, { useEffect, useRef, useState } from "react";
import { useRouter } from "expo-router";
import { useAppRuntime } from "@/bootstrap/providers";
import type { VisibleTripView } from "@/platform/sync/syncStore";
import { ActionButton, AdaptiveScreenContainer, ScalableText, SectionCard } from "@/shared/ui/ScalablePrimitives";
import { StateBanner } from "@/shared/ui/StateBanner";
export function TrashScreen() {
    const r = useAppRuntime(); const router = useRouter(); const [rows, setRows] = useState<{ key: string; trips: readonly VisibleTripView[]; error: string | null }>({ key: "", trips: [], error: null });
    const key = `${r.accountProfile?.accountId}:${r.sessionPhase}`; const current = useRef(key); current.current = key;
    const [confirm, setConfirm] = useState<string | null>(null); const [busy, setBusy] = useState(false); const flight = useRef(false);
    useEffect(() => { let cancelled = false; void r.loadTrashedTrips().then(trips => { if (!cancelled && current.current === key) setRows({ key, trips, error: null }); }).catch(() => { if (!cancelled) setRows({ key, trips: [], error: "Trash is unavailable. Check access and saved data." }); }); return () => { cancelled = true; }; }, [key, r.localDataRevision]);
    return <AdaptiveScreenContainer testID="trash-screen"><ScalableText accessibilityRole="header">Restore from Trash</ScalableText><ScalableText>Restore uses the accepted 30-day retention window and current trusted time. It preserves the recorded trip status and never permanently purges data here.</ScalableText>
        {rows.error && <StateBanner tone="error" title="Restore unavailable" message={rows.error}/>}
        {rows.key !== key ? <ScalableText>Loading authorized Trash…</ScalableText> : rows.trips.length ? rows.trips.map(trip => <SectionCard key={trip.id} title={trip.title}><ScalableText>{`Recorded status: ${trip.status.toLowerCase()} · Moved to Trash: ${trip.deletedAt ?? "Unknown"}`}</ScalableText><ActionButton testID={`trash-restore-${trip.id}`} label="Review restore" disabled={busy || r.protocolState === "UPGRADE_REQUIRED"} onPress={() => setConfirm(trip.id)}/>{confirm === trip.id && <><ScalableText>Restore only this trip with its retained status. Pending work is preserved and still requires sync.</ScalableText><ActionButton testID="trash-restore-confirm" label="Confirm restore from Trash" loading={busy} busyLabel="Restoring trip…" disabled={busy} onPress={() => { if (flight.current) return; const finishDraftAction=beginDraftAction();if(!finishDraftAction)return; flight.current = true; setBusy(true); void r.queueTripRestoreLocalFirst({ tripId: trip.id, restoreKind: "TRASH" }).then(() => { if (current.current === key) { setConfirm(null); router.replace(`/trips/${encodeURIComponent(trip.id)}`); } }).catch(e => { if (current.current === key) setRows(s => ({ ...s, error: e instanceof Error ? e.message : "Restore failed. Saved work is retained." })); }).finally(() => { flight.current = false; if (current.current === key) setBusy(false);finishDraftAction(); }); }}/></>}</SectionCard>) : <ScalableText>No authorized trips in Trash.</ScalableText>}
        <ActionButton label="Back to trips" variant="secondary" disabled={busy} onPress={() => router.dismissTo("/")}/>
    </AdaptiveScreenContainer>;
}
