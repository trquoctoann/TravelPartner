import React from "react";
import { useLocalSearchParams } from "expo-router";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { SettingsScreen } from "@/features/execution/screens/SettingsScreen";
export default function ToolRoute() { const p=useLocalSearchParams<{tripId:string}>();return <ProtectedRouteGate><SettingsScreen tripId={String(p.tripId ?? "")}/></ProtectedRouteGate>; }
