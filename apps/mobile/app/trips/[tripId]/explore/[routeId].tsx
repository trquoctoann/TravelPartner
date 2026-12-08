import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { CandidateRouteEditorScreen } from "@/features/explore/screens/CandidateRouteEditorScreen";

export default function CandidateRouteEditorRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams<{
    tripId?: string | string[];
    routeId?: string | string[];
  }>();
  const tripId = Array.isArray(params.tripId) ? (params.tripId[0] ?? "") : (params.tripId ?? "");
  const routeId = Array.isArray(params.routeId)
    ? (params.routeId[0] ?? "")
    : (params.routeId ?? "");
  const encodedTripId = encodeURIComponent(tripId);

  return (
    <ProtectedRouteGate>
      <CandidateRouteEditorScreen
        tripId={tripId}
        routeId={routeId}
        onOpenStructurePreview={() =>
          router.push(`/trips/${encodedTripId}/plan/structure-preview`)
        }
        onCompareRoutes={() => router.push(`/trips/${encodedTripId}/explore/compare`)}
        onBack={() => router.back()}
      />
    </ProtectedRouteGate>
  );
}
