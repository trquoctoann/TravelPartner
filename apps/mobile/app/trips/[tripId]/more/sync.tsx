import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { SyncDetailsScreen } from "@/features/sync/screens/SyncDetailsScreen";
import { navigateTripDestination } from "@/shared/navigation/b51Nav";

export default function TripSyncDetailsRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams<{ tripId?: string | string[] }>();
  const tripId = Array.isArray(params.tripId) ? (params.tripId[0] ?? "") : (params.tripId ?? "");

  return (
    <ProtectedRouteGate>
      <SyncDetailsScreen
        tripId={tripId}
        onBack={() => router.back()}
        onOpenConflict={(operationId) =>
          router.push(`/trips/conflict/${encodeURIComponent(operationId)}`)
        }
        onOpenSignIn={() => router.push("/sign-in")}
        onSelectTripNav={(destination) =>
          navigateTripDestination(router, tripId, "sync", destination)
        }
      />
    </ProtectedRouteGate>
  );
}
