import React, { useEffect, useRef, useState } from "react";
import { useRouter } from "expo-router";
import { useAppRuntime } from "@/bootstrap/providers";
import type { PendingOperationRecord } from "@/platform/sync/syncStore";
import { ActionButton, ScalableText, SectionCard } from "@/shared/ui/ScalablePrimitives";
import { StateBanner } from "@/shared/ui/StateBanner";
const label = (value: string) => value.replace(/[_.]/g, " ");
export interface RecoveryActionController {
    busy: boolean;
    error: string | null;
    run: (task: () => Promise<unknown>, done?: () => void) => Promise<void>;
}
/** Shares its task editor's synchronous gate: refresh/discard cannot compete with Save. */
export function RecoveryActions({ tripId, operationId, action }: { tripId: string; operationId: string; action: RecoveryActionController }) {
    const runtime = useAppRuntime(); const router = useRouter(); const [confirm, setConfirm] = useState(false);
    const key = `${runtime.accountProfile?.accountId}:${runtime.sessionPhase}:${tripId}:${operationId}`;
    const current = useRef(key); current.current = key;
    const [loaded, setLoaded] = useState<{key:string; operation:PendingOperationRecord|null; dependents:number; error:string|null}>({key:"",operation:null,dependents:0,error:null});
    useEffect(() => {
        let cancelled = false;
        void Promise.all([runtime.loadPendingOperation(operationId), runtime.loadTripPendingChanges(tripId)]).then(([op, rows]) => {
            if (!cancelled && current.current === key) setLoaded({key,operation:op,dependents:op ? rows.filter(r=>r.seq>op.seq && r.entityType!=="checklist_item").length : 0,error:null});
        }).catch(() => { if (!cancelled && current.current===key) setLoaded({key,operation:null,dependents:0,error:"The identified saved change could not be loaded. Keep the draft and check access."}); });
        return () => { cancelled = true; };
    }, [key,runtime.localDataRevision]);
    const operation = loaded.key === key ? loaded.operation : null;
    return <SectionCard title="This saved change needs sync review" testID="recovery-actions">
        <ScalableText testID="sync-v3-conflict-boundary-banner">Your original intent is retained. This editor uses current authorized saved source and requires new decisions. A local preview is not a server refresh or acknowledgment.</ScalableText>
        <ScalableText testID="sync-v3-conflict-details-card">{runtime.isOffline ? "Offline: the latest authorized server basis cannot be fetched. Keep your draft; reapply requires connection." : "Reapply refreshes through the existing coordinator, then atomically replaces only this identified intent in its original queue order."}</ScalableText>
        <ScalableText>{`Identified change: ${label(operation?.commandType ?? "Saved local change")}. ${loaded.key===key ? loaded.dependents : 0} later plan changes may require ordered revalidation; independent tasks and server records are preserved.`}</ScalableText>
        {loaded.key===key && loaded.error && <StateBanner tone="error" title="Recovery unavailable" message={loaded.error}/>}
        <ActionButton testID="recovery-keep" label="Keep draft" variant="secondary" disabled={action.busy} onPress={()=>router.back()}/>
        <ActionButton testID="recovery-refresh" label="Obtain current authorized data" variant="secondary" loading={action.busy} busyLabel="Checking current data…" disabled={action.busy || runtime.isOffline || runtime.protocolState==="UPGRADE_REQUIRED"} onPress={()=>void action.run(async()=>{
            const result=await runtime.syncNow({force:true,trigger:"manual"});
            if(!result || result.status!=="OK" || result.hasMore) throw new Error("Current authorized data did not finish loading. Your draft is retained.");
        })}/>
        <ActionButton testID="recovery-discard" label="Discard only this local change…" variant="danger" disabled={action.busy || !operation} onPress={()=>setConfirm(true)}/>
        {confirm && <><ScalableText>Discard only the identified local intent above through its saved pre-image. No unrelated or server record is deleted. Later dependent intent stays saved and must be revalidated.</ScalableText><ActionButton testID="recovery-discard-confirm" label="Confirm discard of this local change" loading={action.busy} disabled={action.busy} onPress={()=>void action.run(()=>runtime.resolveRepreviewDiscardLocalFirst(operationId),()=>router.dismissTo(`/trips/${encodeURIComponent(tripId)}/more/sync`))}/></>}
    </SectionCard>;
}
