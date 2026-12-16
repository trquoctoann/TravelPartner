import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { TripOverviewScreen } from "@/features/trips/screens/TripOverviewScreen";
import { navigateTripDestination } from "@/shared/navigation/b51Nav";

export default function TripOverviewRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams<{ tripId?: string | string[] }>();
  const tripId = Array.isArray(params.tripId) ? (params.tripId[0] ?? "") : (params.tripId ?? "");
  const encodedTripId = encodeURIComponent(tripId);

  return (
    <ProtectedRouteGate>
      <TripOverviewScreen
        tripId={tripId}
        onBack={() => router.replace("/")}
        onOpenDetails={() => router.push(`/trips/${encodedTripId}/details`)}
        onOpenExplore={() => router.push(`/trips/${encodedTripId}/explore`)}
        onOpenPlan={() => router.push(`/trips/${encodedTripId}/plan`)}
        onOpenPlaces={() => router.push(`/trips/${encodedTripId}/wishlist`)}
        onOpenToday={() => router.push(`/trips/${encodedTripId}/today`)}
        onOpenMoney={() => router.push(`/trips/${encodedTripId}/money`)}
        onOpenMore={() => router.push(`/trips/${encodedTripId}/more`)}
        onOpenReview={() => router.push(`/trips/${encodedTripId}/records/review`)}
        onOpenLifecycle={() => router.push(`/trips/${encodedTripId}/lifecycle`)}
        onOpenSyncDetails={() => router.push(`/trips/${encodedTripId}/more/sync`)}
        onOpenConflict={(operationId) =>
          router.push(`/trips/conflict/${encodeURIComponent(operationId)}`)
        }
        onSelectTripNav={(destination) =>
          navigateTripDestination(router, tripId, "overview", destination)
        }
      />
    </ProtectedRouteGate>
  );
}
