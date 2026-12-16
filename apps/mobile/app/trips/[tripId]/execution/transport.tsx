import React from "react";
import { useLocalSearchParams } from "expo-router";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { TransportScreen } from "@/features/execution/screens/TransportScreen";
export default function TransportRoute() { const p = useLocalSearchParams<{tripId: string; itemId: string}>(); return <ProtectedRouteGate><TransportScreen tripId={String(p.tripId ?? "")} itemId={String(p.itemId ?? "")}/></ProtectedRouteGate>; }
