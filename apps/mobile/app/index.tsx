import React from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "expo-router";

import { useAppRuntime } from "@/bootstrap/providers";
import {
  BACKEND_STATUS_QUERY_KEY,
  deriveAuthShellState,
  fetchVerifiedPrincipalWithInvalidation,
  PRINCIPAL_QUERY_KEY,
} from "@/features/shell/authState";
import { FoundationShellView } from "@/features/shell/screens/FoundationShellScreen";

export default function HomeRoute(): React.JSX.Element {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { apiClient, tokenStore, isOffline } = useAppRuntime();

  const statusQuery = useQuery({
    queryKey: BACKEND_STATUS_QUERY_KEY,
    queryFn: () => apiClient.checkBackendStatus(),
    enabled: !isOffline,
  });

  const meQuery = useQuery({
    queryKey: PRINCIPAL_QUERY_KEY,
    queryFn: () => fetchVerifiedPrincipalWithInvalidation(apiClient, tokenStore, queryClient),
    enabled: !isOffline,
  });

  const { authState, unexpectedError } = deriveAuthShellState({
    data: meQuery.data,
    error: meQuery.error,
    isError: meQuery.isError,
  });

  const topError = statusQuery.data?.transportError ?? unexpectedError;

  return (
    <FoundationShellView
      loading={!isOffline && (statusQuery.isLoading || meQuery.isLoading)}
      isOffline={isOffline}
      // Sync engine (SYNC-01) is not implemented in the foundation shell; never infer Synced
      // from /health/ready.
      syncStatus="unavailable"
      backendStatus={isOffline ? null : (statusQuery.data ?? null)}
      authState={authState}
      error={isOffline ? null : topError}
      onRetry={() => {
        void statusQuery.refetch();
        void meQuery.refetch();
      }}
      onOpenDiagnostics={() => router.push("/diagnostics")}
    />
  );
}
