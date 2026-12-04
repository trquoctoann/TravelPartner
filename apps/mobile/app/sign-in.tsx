import React from "react";
import { useRouter } from "expo-router";

import { SignInScreen } from "@/features/auth/screens/SignInScreen";

export default function SignInRoute(): React.JSX.Element {
  const router = useRouter();
  return (
    <SignInScreen
      onNavigateSignUp={() => router.push("/sign-up")}
      onNavigateRecover={() => router.push("/recover-password")}
      onNavigateDiagnostics={() => router.push("/diagnostics")}
      onSignedIn={() => router.replace("/")}
    />
  );
}
