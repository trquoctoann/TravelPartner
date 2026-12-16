import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { contextParams, parseDayContext, usePlanningData, contextLabel } from "@/features/plan/planningContext";
import { AddPlaceScreen } from "@/features/places/screens/AddPlaceScreen";

export default function AddPlaceRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams();
  const tripId = Array.isArray(params.tripId) ? (params.tripId[0] ?? "") : (params.tripId ?? "");

  const context = parseDayContext(params);
  const {data}=usePlanningData(tripId);
  return (
    <ProtectedRouteGate>
      <AddPlaceScreen
        key={`${tripId}:${context ? contextParams(context) : "discover"}`}
        tripId={tripId}
        draftScope={context ? contextParams(context) : "discover"}
        dayLabel={context && data?.normalized ? contextLabel(data.normalized,context) : undefined}
        onSaved={(placeId) => context && placeId ? router.replace(`/trips/${encodeURIComponent(tripId)}/plan/activity?${contextParams(context)}&placeId=${encodeURIComponent(placeId)}${params.returnTo === "plan" ? "&returnTo=plan" : ""}`) : router.back()}
        onBack={() => router.back()}
      />
    </ProtectedRouteGate>
  );
}
