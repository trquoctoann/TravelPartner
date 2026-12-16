import React from "react";
import { useLocalSearchParams } from "expo-router";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { DelayScreen } from "@/features/execution/screens/DelayScreen";
export default function DelayRoute() {
    const p = useLocalSearchParams<{ tripId: string; itemId: string }>();
    return <ProtectedRouteGate><DelayScreen tripId={String(p.tripId ?? "")} itemId={String(p.itemId ?? "")}/></ProtectedRouteGate>;
}
