import React from "react";
import { useLocalSearchParams } from "expo-router";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { ReviewScreen } from "@/features/execution/screens/ReviewScreen";
export default function ToolRoute() { const p=useLocalSearchParams<{tripId:string}>();return <ProtectedRouteGate><ReviewScreen tripId={String(p.tripId ?? "")}/></ProtectedRouteGate>; }
