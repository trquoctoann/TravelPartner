import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { TripPlanScreen } from "@/features/plan/screens/TripPlanScreen";

export default function TripPlanRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams<{ tripId?: string | string[] }>();
  const tripId = Array.isArray(params.tripId) ? (params.tripId[0] ?? "") : (params.tripId ?? "");
  const encodedTripId = encodeURIComponent(tripId);

  return (
    <ProtectedRouteGate>
      <TripPlanScreen
        tripId={tripId}
        onOpenExplore={() => router.push(`/trips/${encodedTripId}/explore`)}
        onOpenStructurePreview={(repreviewOperationId) => {
          const suffix = repreviewOperationId
            ? `?repreviewOperationId=${encodeURIComponent(repreviewOperationId)}`
            : "";
          router.push(`/trips/${encodedTripId}/plan/structure-preview${suffix}`);
        }}
        onOpenTransit={(transitId) =>
          router.push(`/trips/${encodedTripId}/plan/transit/${encodeURIComponent(transitId)}`)
        }
        onOpenWishlist={() => router.push(`/trips/${encodedTripId}/wishlist`)}
        onOpenAddPlace={() => router.push(`/trips/${encodedTripId}/places/add`)}
        onBack={() => router.back()}
      />
    </ProtectedRouteGate>
  );
}
