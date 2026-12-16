import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { SyncConflictScreen } from "@/features/trips/screens/SyncConflictScreen";

export default function SyncConflictRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams<{ operationId?: string | string[] }>();
  const operationId = Array.isArray(params.operationId)
    ? (params.operationId[0] ?? "")
    : (params.operationId ?? "");

  return (
    <ProtectedRouteGate>
      <SyncConflictScreen
        operationId={operationId}
        onResolved={() => router.replace("/")}
        onBack={() => router.back()}
        onV3Resolved={(tripId) => router.replace(`/trips/${encodeURIComponent(tripId)}/more/sync`)}
      />
    </ProtectedRouteGate>
  );
}
