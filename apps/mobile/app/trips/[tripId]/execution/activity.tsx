import React from "react";
import { useLocalSearchParams } from "expo-router";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { ExecutionActivityScreen } from "@/features/execution/screens/ExecutionActivityScreen";
export default function ActivityRoute() {
    const p = useLocalSearchParams<{ tripId: string; itemId: string }>();
    return <ProtectedRouteGate><ExecutionActivityScreen tripId={String(p.tripId ?? "")} itemId={String(p.itemId ?? "")}/></ProtectedRouteGate>;
}
