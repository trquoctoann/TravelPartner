import React from "react";
import { useRouter } from "expo-router";

import { ProfileScreen } from "@/features/account/screens/ProfileScreen";
import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { navigateGlobalDestination } from "@/shared/navigation/b51Nav";

export default function ProfileRoute(): React.JSX.Element {
  const router = useRouter();
  return (
    <ProtectedRouteGate>
      <ProfileScreen
        onOpenAccountSessions={() => router.push("/account/sessions")}
        onOpenSyncDetails={() => router.push("/more/sync")}
        onOpenDiagnostics={() => router.push("/diagnostics")}
        onSelectGlobalNav={(destination) =>
          navigateGlobalDestination(router, "profile", destination)
        }
      />
    </ProtectedRouteGate>
  );
}
