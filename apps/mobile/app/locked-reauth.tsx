import React from "react";
import { useRouter } from "expo-router";

import { LockedReauthScreen } from "@/features/auth/screens/LockedReauthScreen";

export default function LockedReauthRoute(): React.JSX.Element {
  const router = useRouter();
  return (
    <LockedReauthScreen
      onUnlocked={() => router.replace("/")}
      onWiped={() => router.replace("/")}
      onNavigateDiagnostics={() => router.push("/diagnostics")}
    />
  );
}
