import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { AddPlaceScreen } from "@/features/places/screens/AddPlaceScreen";

export default function AddPlaceRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams<{ tripId?: string | string[] }>();
  const tripId = Array.isArray(params.tripId) ? (params.tripId[0] ?? "") : (params.tripId ?? "");

  return (
    <ProtectedRouteGate>
      <AddPlaceScreen
        tripId={tripId}
        onSaved={() => router.back()}
        onBack={() => router.back()}
      />
    </ProtectedRouteGate>
  );
}
