import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { TripMoneyScreen } from "@/features/trips/screens/TripMoneyScreen";
import { navigateTripDestination } from "@/shared/navigation/b51Nav";

export default function TripMoneyRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams<{ tripId?: string | string[] }>();
  const tripId = Array.isArray(params.tripId) ? (params.tripId[0] ?? "") : (params.tripId ?? "");
  const encodedTripId = encodeURIComponent(tripId);

  return (
    <ProtectedRouteGate>
      <TripMoneyScreen
        tripId={tripId}
        onBack={() => router.back()}
        onOpenPlan={() => router.push(`/trips/${encodedTripId}/plan`)}
        onOpenSyncDetails={() => router.push(`/trips/${encodedTripId}/more/sync`)}
        onSelectTripNav={(destination) =>
          navigateTripDestination(router, tripId, "money", destination)
        }
      />
    </ProtectedRouteGate>
  );
}
