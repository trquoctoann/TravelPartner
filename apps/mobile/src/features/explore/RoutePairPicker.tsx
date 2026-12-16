import React, { useEffect, useState } from "react";
import { View } from "react-native";
import { useAppRuntime } from "@/bootstrap/providers";
import type { VisibleEntityOverlay } from "@/platform/sync/syncStore";
import { ActionButton, ScalableText, SectionCard } from "@/shared/ui/fontLayout";
import { readAccountDraft, writeAccountDraft } from "@/shared/ui/accountDraftStore";
export function useRoutePair(tripId: string, routes: readonly VisibleEntityOverlay[], ready: boolean) {
    const { accountProfile } = useAppRuntime();
    const accountId = accountProfile?.accountId;
    const key = `compare-pair:${tripId}`;
    const [state, setState] = useState<{
        account?: string;
        pair: string[];
    }>({ account: accountId, pair: readAccountDraft<string[]>(accountId, key) ?? [] });
    useEffect(() => {
        if (!ready || !accountId)
            return;
        const saved = readAccountDraft<string[]>(accountId, key);
        const pair = saved ?? routes.slice(0, 2).map(r => r.id);
        setState({ account: accountId, pair });
        writeAccountDraft(accountId, key, pair);
    }, [accountId, tripId, ready]);
    const pair = state.account === accountId ? state.pair : [];
    const setPair = (next: string[]) => { setState({ account: accountId, pair: next }); writeAccountDraft(accountId, key, next); };
    return { pair, setPair, accountId };
}
export function RoutePairPicker({ routes, pair, onChange }: {
    routes: readonly VisibleEntityOverlay[];
    pair: readonly string[];
    onChange: (pair: string[]) => void;
}) {
    const [pending, setPending] = useState<string | null>(null);
    const add = (id: string) => {
        if (pair.includes(id))
            onChange(pair.filter(p => p !== id));
        else if (pair.length < 2)
            onChange([...pair, id]);
        else
            setPending(id);
    };
    return <SectionCard title="Compare any two ideas" testID="route-pair-picker">
    <ScalableText>{`${pair.length} of 2 in comparison. Current route and Anchor are separate identities.`}</ScalableText>
    {routes.map(r => <ActionButton key={r.id} testID={`pair-toggle-${r.id}`} label={`${pair.includes(r.id) ? "In comparison" : "Add to comparison"} · ${r.data.title ?? "Untitled idea"}`} variant={pair.includes(r.id) ? "primary" : "secondary"} onPress={() => add(r.id)}/>)}
    {pending && <View testID="pair-replacement" style={{ gap: 8 }}><ScalableText>Which comparison slot should this idea replace? All ideas remain saved.</ScalableText>
      {[0, 1].map(slot => <ActionButton key={slot} testID={`pair-replace-${slot}`} label={`Replace ${slot === 0 ? "left" : "right"} idea: ${routes.find(r => r.id === pair[slot])?.data.title ?? "Unavailable idea"}`} variant="secondary" onPress={() => { const next = [...pair]; next[slot] = pending; if (new Set(next).size === 2)
            onChange(next); setPending(null); }}/>)}
      <ActionButton testID="pair-replace-cancel" label="Keep comparison" variant="secondary" onPress={() => setPending(null)}/>
    </View>}
  </SectionCard>;
}
