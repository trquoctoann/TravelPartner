import React, { useEffect, useRef, useState } from "react";
import { useFocusEffect, useNavigation } from "expo-router";
import { BackHandler } from "react-native";
import type { LocalTimeResolutionChoiceDto, ScheduleConflictEvaluationDto } from "@/domain/schedule";
import { ActionButton, ScalableText, SectionCard } from "@/shared/ui/ScalablePrimitives";
import type { ExecutionWorkspace } from "./workspace";
import { executionItemKey, label, textValue } from "./workspace";

/** Only a current input/source generation may publish a preview or enable its apply. */
export function useLivePreview<T>(key: string | null, evaluate: () => Promise<{ stale: boolean; preview: T }>) {
    const seq = useRef(0); const [result, setResult] = useState<{ key: string; preview: T | null; error: string | null }>({ key: "", preview: null, error: null });
    useEffect(() => {
        const generation = ++seq.current; let cancelled = false;
        if (!key) return;
        void evaluate().then(r => { if (!cancelled && seq.current === generation) setResult({ key, preview: r.stale ? null : r.preview, error: r.stale ? "Saved source changed. Review the current proposal again." : null }); })
            .catch(e => { if (!cancelled && seq.current === generation) setResult({ key, preview: null, error: e instanceof Error ? e.message : "Current validation unavailable. Your proposal is retained." }); });
        return () => { cancelled = true; };
    }, [key]);
    return { preview: result.key === key ? result.preview : null, error: result.key === key ? result.error : null, pending: Boolean(key && result.key !== key) };
}
/** Fresh installs must establish current rules through an existing authenticated preview.
 * Historical per-record TZDB tags and a remote preview are never a local apply authority. */
export async function previewWithCurrentTimeRules<T>(
    w: ExecutionWorkspace,
    local: () => Promise<T>,
    online: () => Promise<{ stale: boolean; outcome: { ok: boolean } }>
): Promise<T> {
    try { return await local(); }
    catch (error) {
        if (!error || typeof error !== "object" || !("code" in error) ||
            error.code !== "SERVER_TZDB_BASIS_UNAVAILABLE" || w.runtime.isOffline) throw error;
        if (w.current.current !== w.source) throw new Error("Saved source changed. Review the current proposal again.");
        const verified = await online();
        if (!verified.outcome.ok || verified.stale || w.current.current !== w.source)
            throw new Error("Current planning rules could not be verified. Your draft is retained; reconnect and review again.");
        return local();
    }
}
export function useProposalLeave(clear: () => void, busy: boolean, returnFromBack?: () => void) {
    const navigation = useNavigation(); const current = useRef({ clear, busy, returnFromBack }); current.current = { clear, busy, returnFromBack };
    useFocusEffect(React.useCallback(() => {
        const subscription = BackHandler.addEventListener("hardwareBackPress", () => {
            if (current.current.busy) return true;
            if (!current.current.returnFromBack) return false;
            current.current.clear();
            current.current.returnFromBack();
            return true;
        });
        return () => subscription.remove();
    }, []));
    useEffect(() => {
        const before = navigation.addListener("beforeRemove", e => { if (current.current.busy) e.preventDefault(); else current.current.clear(); });
        const blur = navigation.addListener("blur", () => { if (!current.current.busy) current.current.clear(); });
        return () => { before(); blur(); };
    }, [navigation]);
    return () => { current.current = { ...current.current, busy: false }; };
}
export function ConflictSummary({ w, conflicts }: { w: ExecutionWorkspace; conflicts: ScheduleConflictEvaluationDto }) {
    return <SectionCard title="Current validation" testID="impact-validation">
        {conflicts.red_errors.length === 0 && <ScalableText>No blocking timing finding in this proposal. Unknown facts remain unverified.</ScalableText>}
        {[...conflicts.red_errors, ...conflicts.yellow_warnings].map((f, i) => <ScalableText key={`${f.finding_fingerprint}:${i}`}>{`${f.severity === "RED" ? "Needs review" : "Warning"}: ${label(f.code)} · ${f.affected_item_ids.map(id => textValue(w.data?.items.find(it => executionItemKey(it) === id)?.data.title, "Saved record")).join("; ")}`}</ScalableText>)}
    </SectionCard>;
}
export function DstChoices({ w, ids, choices, set, busy }: { w: ExecutionWorkspace; ids: readonly string[]; choices: Readonly<Record<string, LocalTimeResolutionChoiceDto>>; set: (id: string, value: LocalTimeResolutionChoiceDto) => void; busy: boolean }) {
    return <>{ids.map(id => <SectionCard key={id} title={`Daylight saving: ${textValue(w.data?.items.find(i => executionItemKey(i) === id)?.data.title, "Affected activity")}`}>
        <ScalableText>Choose the actual occurrence or a permitted gap adjustment for this affected activity. The UTC result is revalidated.</ScalableText>
        {(["EARLIER", "LATER"] as const).map(value => <ActionButton key={value} label={`${label(value)} occurrence`} disabled={busy} onPress={() => set(id, { ...choices[id], ambiguous_policy: value, nonexistent_policy: choices[id]?.nonexistent_policy ?? "REJECT" })}/>)}
        {(["NEXT_VALID", "SHIFT_FORWARD"] as const).map(value => <ActionButton key={value} label={label(value)} disabled={busy} onPress={() => set(id, { ...choices[id], ambiguous_policy: choices[id]?.ambiguous_policy ?? "REJECT", nonexistent_policy: value })}/>)}
    </SectionCard>)}</>;
}
