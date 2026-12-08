import React from "react";
import { useLocalSearchParams, useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { TransitComparatorScreen } from "@/features/plan/screens/TransitComparatorScreen";

export default function TransitComparatorRoute(): React.JSX.Element {
  const router = useRouter();
  const params = useLocalSearchParams<{
    tripId?: string | string[];
    transitId?: string | string[];
  }>();
  const tripId = Array.isArray(params.tripId) ? (params.tripId[0] ?? "") : (params.tripId ?? "");
  const transitId = Array.isArray(params.transitId)
    ? (params.transitId[0] ?? "")
    : (params.transitId ?? "");

  return (
    <ProtectedRouteGate>
      <TransitComparatorScreen
        tripId={tripId}
        transitId={transitId}
        onSelected={() => router.back()}
        onBack={() => router.back()}
      />
    </ProtectedRouteGate>
  );
}
