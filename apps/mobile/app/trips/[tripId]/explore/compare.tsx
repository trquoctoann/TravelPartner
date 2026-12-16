import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { RouteCompareScreen } from "@/features/explore/screens/RouteCompareScreen";

export default function RouteCompareRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams<{ tripId?: string | string[] }>();
  const tripId = Array.isArray(params.tripId) ? (params.tripId[0] ?? "") : (params.tripId ?? "");
  const encodedTripId = encodeURIComponent(tripId);

  return (
    <ProtectedRouteGate>
      <RouteCompareScreen
        key={tripId}
        tripId={tripId}
        onFinalized={() => router.replace(`/trips/${encodedTripId}/plan`)}
        onOpenRoute={(routeId) =>
          router.push(`/trips/${encodedTripId}/explore/${encodeURIComponent(routeId)}`)
        }
        onBack={() => router.back()}
      />
    </ProtectedRouteGate>
  );
}
