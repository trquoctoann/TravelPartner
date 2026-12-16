import React from "react";
import { useLocalSearchParams } from "expo-router";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { TripPlacesScreen } from "@/features/places/screens/TripPlacesScreen";
import { parseDayContext } from "@/features/plan/planningContext";
export default function PlanningRoute() {
  const params = useLocalSearchParams();
  const one = (key: string) => Array.isArray(params[key]) ? params[key]?.[0] : params[key];
  return <ProtectedRouteGate><TripPlacesScreen key={`${one("tripId")}:${one("placeId")}:${one("legKey")}:${one("day")}:${one("dayTripKey")}`} tripId={one("tripId") ?? ""} context={parseDayContext(params)} /></ProtectedRouteGate>;
}
