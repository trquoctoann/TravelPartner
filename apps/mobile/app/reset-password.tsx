import React from "react";
import { useRouter } from "expo-router";

import { ResetPasswordScreen } from "@/features/auth/screens/ResetPasswordScreen";

export default function ResetPasswordRoute(): React.JSX.Element {
  const router = useRouter();
  return (
    <ResetPasswordScreen
      onNavigateSignIn={() => router.replace("/sign-in")}
      onNavigateRecover={() => router.replace("/recover-password")}
    />
  );
}
