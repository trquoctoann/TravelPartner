import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { TripTodayScreen } from "@/features/trips/screens/TripTodayScreen";
import { navigateTripDestination } from "@/shared/navigation/b51Nav";

export default function TripTodayRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams<{ tripId?: string | string[] }>();
  const tripId = Array.isArray(params.tripId) ? (params.tripId[0] ?? "") : (params.tripId ?? "");
  const encodedTripId = encodeURIComponent(tripId);

  return (
    <ProtectedRouteGate>
      <TripTodayScreen
        tripId={tripId}
        onBack={() => router.back()}
        onOpenPlan={() => router.push(`/trips/${encodedTripId}/plan`)}
        onOpenSyncDetails={() => router.push(`/trips/${encodedTripId}/more/sync`)}
        onOpenActivity={(itemId) => router.push(`/trips/${encodedTripId}/execution/activity?itemId=${encodeURIComponent(itemId)}`)}
        onOpenChecklist={() => router.push(`/trips/${encodedTripId}/checklist`)}
        onSelectTripNav={(destination) =>
          navigateTripDestination(router, tripId, "today", destination)
        }
      />
    </ProtectedRouteGate>
  );
}
