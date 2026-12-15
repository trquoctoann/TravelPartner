import React from "react";
import { useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { SyncDetailsScreen } from "@/features/sync/screens/SyncDetailsScreen";
import { navigateGlobalDestination } from "@/shared/navigation/b51Nav";

export default function GlobalSyncDetailsRoute(): React.JSX.Element {
  const router = useRouter();
  return (
    <ProtectedRouteGate>
      <SyncDetailsScreen
        onBack={() => router.back()}
        onOpenConflict={(operationId) =>
          router.push(`/trips/conflict/${encodeURIComponent(operationId)}`)
        }
        onOpenSignIn={() => router.push("/sign-in")}
        onSelectGlobalNav={(destination) =>
          navigateGlobalDestination(router, "profile", destination)
        }
      />
    </ProtectedRouteGate>
  );
}
