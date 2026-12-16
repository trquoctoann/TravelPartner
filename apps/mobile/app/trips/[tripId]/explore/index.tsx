import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { ExploreRoutesScreen } from "@/features/explore/screens/ExploreRoutesScreen";

export default function ExploreRoutesRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams<{ tripId?: string | string[] }>();
  const tripId = Array.isArray(params.tripId) ? (params.tripId[0] ?? "") : (params.tripId ?? "");
  const encodedTripId = encodeURIComponent(tripId);

  return (
    <ProtectedRouteGate>
      <ExploreRoutesScreen
        key={tripId}
        tripId={tripId}
        onOpenRoute={(routeId) =>
          router.push(`/trips/${encodedTripId}/explore/${encodeURIComponent(routeId)}`)
        }
        onCompareRoutes={() => router.push(`/trips/${encodedTripId}/explore/compare`)}
        onOpenPlan={() => router.push(`/trips/${encodedTripId}/plan`)}
        onOpenRepreview={(operationId) =>
          router.push(
            `/trips/${encodedTripId}/plan/structure-preview?repreviewOperationId=${encodeURIComponent(operationId)}`
          )
        }
        onBack={() => router.back()}
      />
    </ProtectedRouteGate>
  );
}
