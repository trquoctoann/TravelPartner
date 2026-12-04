import React from "react";
import { useRouter } from "expo-router";

import { RecoverPasswordScreen } from "@/features/auth/screens/RecoverPasswordScreen";

export default function RecoverPasswordRoute(): React.JSX.Element {
  const router = useRouter();
  return <RecoverPasswordScreen onNavigateSignIn={() => router.replace("/sign-in")} />;
}
