import React from "react";
import { useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { TripsListScreen } from "@/features/trips/screens/TripsListScreen";

export default function TripsIndexRoute(): React.JSX.Element {
  const router = useRouter();
  return (
    <ProtectedRouteGate>
      <TripsListScreen
        onCreateTrip={() => router.push("/trips/create")}
        onOpenTrip={(tripId) => router.push(`/trips/${encodeURIComponent(tripId)}`)}
        onOpenConflict={(operationId) =>
          router.push(`/trips/conflict/${encodeURIComponent(operationId)}`)
        }
        onOpenAccountSessions={() => router.push("/account/sessions")}
        onOpenDiagnostics={() => router.push("/diagnostics")}
        onOpenSignIn={() => router.push("/sign-in")}
      />
    </ProtectedRouteGate>
  );
}
