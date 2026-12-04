import React from "react";
import { useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { AccountSessionsScreen } from "@/features/account/screens/AccountSessionsScreen";

export default function AccountSessionsRoute(): React.JSX.Element {
  const router = useRouter();
  return (
    <ProtectedRouteGate>
      <AccountSessionsScreen
        onBack={() => router.back()}
        onSignedOut={() => router.replace("/")}
        onOpenDiagnostics={() => router.push("/diagnostics")}
      />
    </ProtectedRouteGate>
  );
}
