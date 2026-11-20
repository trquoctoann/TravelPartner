import React from "react";
import { useQuery } from "@tanstack/react-query";
import { useRouter } from "expo-router";

import { useAppRuntime } from "@/bootstrap/providers";
import {
  FoundationShellView,
  type AuthShellState,
} from "@/features/shell/screens/FoundationShellScreen";
import { ApiProblemError, ApiTransportError } from "@/platform/api/errors";

export default function HomeRoute(): React.JSX.Element {
  const router = useRouter();
  const { apiClient, isOffline } = useAppRuntime();

  const statusQuery = useQuery({
    queryKey: ["foundation-home-backend-status"],
    queryFn: () => apiClient.checkBackendStatus(),
    enabled: !isOffline,
  });

  const meQuery = useQuery({
    queryKey: ["foundation-home-me"],
    queryFn: () => apiClient.getCurrentPrincipal(),
    enabled: !isOffline,
  });

  let authState: AuthShellState = { kind: "signed_out" };
  let unexpectedAuthProblem: ApiProblemError | null = null;
  if (meQuery.data) {
    authState = { kind: "authenticated", principal: meQuery.data };
  } else if (meQuery.error instanceof ApiProblemError) {
    if (meQuery.error.status === 503) {
      authState = { kind: "unavailable", problem: meQuery.error };
    } else if (meQuery.error.status !== 401) {
      unexpectedAuthProblem = meQuery.error;
    }
  }

  const topError =
    statusQuery.data?.transportError ??
    unexpectedAuthProblem ??
    (meQuery.error instanceof ApiTransportError ? meQuery.error : null);

  return (
    <FoundationShellView
      loading={!isOffline && (statusQuery.isLoading || meQuery.isLoading)}
      isOffline={isOffline}
      syncStatus={isOffline ? "pending" : statusQuery.data?.dataReady ? "synced" : "pending"}
      backendStatus={statusQuery.data ?? null}
      authState={authState}
      error={topError}
      onRetry={() => {
        void statusQuery.refetch();
        void meQuery.refetch();
      }}
      onOpenDiagnostics={() => router.push("/diagnostics")}
    />
  );
}
