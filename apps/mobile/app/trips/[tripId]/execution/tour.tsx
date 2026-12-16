import React from "react";
import { useLocalSearchParams } from "expo-router";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { parseDayContext } from "@/features/plan/planningContext";
import { TourScreen } from "@/features/execution/screens/TourScreen";
export default function TourRoute() { const p = useLocalSearchParams<Record<string, string | string[]>>(); return <ProtectedRouteGate><TourScreen tripId={String(p.tripId ?? "")} initialContext={parseDayContext(p)}/></ProtectedRouteGate>; }
