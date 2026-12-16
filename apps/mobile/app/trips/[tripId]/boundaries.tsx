import React from "react";
import { useLocalSearchParams } from "expo-router";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { LifecycleScreen } from "@/features/execution/screens/LifecycleScreen";
export default function ToolRoute() { const p=useLocalSearchParams<{tripId:string}>();return <ProtectedRouteGate><LifecycleScreen tripId={String(p.tripId ?? "")} boundaries/></ProtectedRouteGate>; }
