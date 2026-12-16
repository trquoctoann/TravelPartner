import React from "react";
import { useLocalSearchParams } from "expo-router";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { RecordListScreen } from "@/features/execution/screens/RecordScreens";
export default function RecordListRoute() { const p=useLocalSearchParams<{tripId:string}>();return <ProtectedRouteGate><RecordListScreen tripId={String(p.tripId ?? "")} family="checklist"/></ProtectedRouteGate>; }
