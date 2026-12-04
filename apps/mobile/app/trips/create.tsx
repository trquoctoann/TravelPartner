import React from "react";
import { useRouter } from "expo-router";

import { ProtectedRouteGate } from "@/features/auth/components/ProtectedRouteGate";
import { CreateTripScreen } from "@/features/trips/screens/CreateTripScreen";

export default function CreateTripRoute(): React.JSX.Element {
  const router = useRouter();
  return (
    <ProtectedRouteGate>
      <CreateTripScreen
        onCreated={() => router.back()}
        onCancel={() => router.back()}
      />
    </ProtectedRouteGate>
  );
}
