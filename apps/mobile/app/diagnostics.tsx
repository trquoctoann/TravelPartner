import React from "react";
import { useRouter } from "expo-router";

import { DiagnosticsScreen } from "@/features/shell/screens/DiagnosticsScreen";

export default function DiagnosticsRoute(): React.JSX.Element {
  const router = useRouter();
  return <DiagnosticsScreen onBack={() => router.back()} />;
}
