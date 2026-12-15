import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { TripDetailScreen } from "@/features/trips/screens/TripDetailScreen";

export default function TripDetailsRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams<{ tripId?: string | string[] }>();
  const tripId = Array.isArray(params.tripId) ? (params.tripId[0] ?? "") : (params.tripId ?? "");
  const encodedTripId = encodeURIComponent(tripId);

  return (
    <ProtectedRouteGate>
      <TripDetailScreen
        tripId={tripId}
        onBack={() => router.back()}
        onDeleted={() => router.replace("/")}
        onOpenConflict={(operationId) =>
          router.push(`/trips/conflict/${encodeURIComponent(operationId)}`)
        }
        onOpenSyncDetails={() => router.push(`/trips/${encodedTripId}/more/sync`)}
        onOpenExplore={() => router.push(`/trips/${encodedTripId}/explore`)}
        onOpenPlan={() => router.push(`/trips/${encodedTripId}/plan`)}
        onOpenWishlist={() => router.push(`/trips/${encodedTripId}/wishlist`)}
      />
    </ProtectedRouteGate>
  );
}
