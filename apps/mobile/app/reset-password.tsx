import React, { useEffect } from "react";
import { useNavigation, useRouter } from "expo-router";

import { useAppRuntime } from "@/bootstrap/providers";
import { ResetPasswordScreen } from "@/features/auth/screens/ResetPasswordScreen";

export default function ResetPasswordRoute(): React.JSX.Element {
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
