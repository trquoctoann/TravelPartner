import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { TripWishlistScreen } from "@/features/places/screens/TripWishlistScreen";

export default function TripWishlistRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams<{ tripId?: string | string[] }>();
  const tripId = Array.isArray(params.tripId) ? (params.tripId[0] ?? "") : (params.tripId ?? "");
  const encodedTripId = encodeURIComponent(tripId);

  return (
    <ProtectedRouteGate>
      <TripWishlistScreen
        tripId={tripId}
        onOpenAddPlace={() => router.push(`/trips/${encodedTripId}/places/add`)}
        onBack={() => router.back()}
      />
    </ProtectedRouteGate>
  );
}
