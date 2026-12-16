import React from "react";
import { useLocalSearchParams } from "expo-router";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { DayPlanScreen } from "@/features/plan/screens/DayPlanScreen";
export default function TripPlanRoute() {
  const { tripId } = useLocalSearchParams<{ tripId: string }>();
  return <ProtectedRouteGate><DayPlanScreen tripId={Array.isArray(tripId) ? tripId[0] ?? "" : tripId ?? ""} /></ProtectedRouteGate>;
}
