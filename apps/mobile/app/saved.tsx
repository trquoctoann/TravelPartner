import React from "react";
import { useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { GlobalSavedScreen } from "@/features/places/screens/GlobalSavedScreen";
import { navigateGlobalDestination } from "@/shared/navigation/b51Nav";

export default function GlobalSavedRoute(): React.JSX.Element {
  const router = useRouter();
  return (
    <ProtectedRouteGate>
      <GlobalSavedScreen
        onOpenTripPlaces={(tripId) =>
          router.push(`/trips/${encodeURIComponent(tripId)}/wishlist`)
        }
        onOpenTrips={() => router.replace("/")}
        onCreateTrip={() => router.push("/trips/create")}
        onOpenSyncDetails={() => router.push("/more/sync")}
        onSelectGlobalNav={(destination) =>
          navigateGlobalDestination(router, "saved", destination)
        }
      />
    </ProtectedRouteGate>
  );
}
