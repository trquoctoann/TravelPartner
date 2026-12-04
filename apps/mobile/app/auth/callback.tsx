import React, { useEffect } from "react";
import { useNavigation, useRouter } from "expo-router";

import { useAppRuntime } from "@/bootstrap/providers";
import { ResetPasswordScreen } from "@/features/auth/screens/ResetPasswordScreen";

/**
 * Explicit route matching `/auth/callback` so direct navigation or fallback deep-link
 * resolution for `travelpartner://auth/callback` never lands on an unmatched route.
 */
export default function AuthCallbackRoute(): React.JSX.Element {
  const router = useRouter();
  const navigation = useNavigation();
  const { clearRecoveryAccessToken } = useAppRuntime();

  useEffect(() => {
    const unsubscribe = navigation.addListener("beforeRemove", () => {
      clearRecoveryAccessToken();
    });
    return unsubscribe;
  }, [clearRecoveryAccessToken, navigation]);

  return (
    <ResetPasswordScreen
      onNavigateSignIn={() => {
        clearRecoveryAccessToken();
        router.replace("/");
      }}
      onNavigateRecover={() => {
        clearRecoveryAccessToken();
        router.replace("/recover-password");
      }}
    />
  );
}
