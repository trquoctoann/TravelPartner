import React from "react";
import { useRouter } from "expo-router";

import { SignUpScreen } from "@/features/auth/screens/SignUpScreen";

export default function SignUpRoute(): React.JSX.Element {
  const router = useRouter();
  return (
    <SignUpScreen
      onNavigateSignIn={() => router.replace("/sign-in")}
      onSignedUp={() => router.replace("/")}
    />
  );
}
