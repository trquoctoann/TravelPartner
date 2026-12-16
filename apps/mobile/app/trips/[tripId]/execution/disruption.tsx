import React from "react";
import { useLocalSearchParams } from "expo-router";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { DisruptionScreen } from "@/features/execution/screens/DisruptionScreen";
export default function DisruptionRoute() { const p = useLocalSearchParams<{tripId: string; itemId: string}>(); return <ProtectedRouteGate><DisruptionScreen tripId={String(p.tripId ?? "")} itemId={String(p.itemId ?? "")}/></ProtectedRouteGate>; }
