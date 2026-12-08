import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { StructurePreviewScreen } from "@/features/plan/screens/StructurePreviewScreen";

export default function StructurePreviewRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams<{
    tripId?: string | string[];
    repreviewOperationId?: string | string[];
  }>();
  const tripId = Array.isArray(params.tripId) ? (params.tripId[0] ?? "") : (params.tripId ?? "");
  const repreviewOperationId = Array.isArray(params.repreviewOperationId)
    ? params.repreviewOperationId[0]
    : params.repreviewOperationId;

  return (
    <ProtectedRouteGate>
      <StructurePreviewScreen
        tripId={tripId}
        repreviewOperationId={repreviewOperationId}
        onApplied={() => router.back()}
        onBack={() => router.back()}
      />
    </ProtectedRouteGate>
  );
}
