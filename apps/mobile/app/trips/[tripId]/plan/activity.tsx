import React from "react";
import { useLocalSearchParams } from "expo-router";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { ScheduleActivityScreen } from "@/features/plan/screens/ScheduleActivityScreen";
import { parseDayContext } from "@/features/plan/planningContext";
export default function PlanningRoute() {
  const params = useLocalSearchParams();
  const one = (key: string) => Array.isArray(params[key]) ? params[key]?.[0] : params[key];
  return <ProtectedRouteGate><ScheduleActivityScreen key={`${one("tripId")}:${one("placeId")}:${one("itemId")}:${one("legKey")}:${one("day")}:${one("dayTripKey")}`} tripId={one("tripId") ?? ""} initialContext={parseDayContext(params)} placeId={one("placeId")} itemId={one("itemId")} returnToPlan={one("returnTo") === "plan"} /></ProtectedRouteGate>;
}
