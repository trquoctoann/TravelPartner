import React from "react";
import { useLocalSearchParams } from "expo-router";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { RecordEditorScreen } from "@/features/execution/screens/RecordScreens";
export default function RecordEditorRoute() { const p=useLocalSearchParams<{tripId:string;recordId?:string}>();return <ProtectedRouteGate><RecordEditorScreen tripId={String(p.tripId ?? "")} family="checklist" recordId={p.recordId}/></ProtectedRouteGate>; }
