import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { TripMoreScreen } from "@/features/trips/screens/TripMoreScreen";
import { navigateTripDestination } from "@/shared/navigation/b51Nav";

export default function TripMoreRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams<{ tripId?: string | string[] }>();
  const tripId = Array.isArray(params.tripId) ? (params.tripId[0] ?? "") : (params.tripId ?? "");
  const encodedTripId = encodeURIComponent(tripId);

  return (
    <ProtectedRouteGate>
      <TripMoreScreen
        tripId={tripId}
        onBack={() => router.back()}
        onOpenDetails={() => router.push(`/trips/${encodedTripId}/details`)}
        onOpenSyncDetails={() => router.push(`/trips/${encodedTripId}/more/sync`)}
        onOpenToday={() => router.push(`/trips/${encodedTripId}/today`)}
        onOpenExplore={() => router.push(`/trips/${encodedTripId}/explore`)}
        onOpenAccountSessions={() => router.push("/account/sessions")}
        onOpenDiagnostics={() => router.push("/diagnostics")}
        onOpenExecutionTool={(path) => router.push(`/trips/${encodedTripId}/${path}`)}
        onSelectTripNav={(destination) =>
          navigateTripDestination(router, tripId, "more", destination)
        }
      />
    </ProtectedRouteGate>
  );
}
