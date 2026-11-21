import React from "react";
import { ScrollView, StyleSheet } from "react-native";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { Button, Card, Text } from "react-native-paper";

import { useAppRuntime } from "@/bootstrap/providers";
import {
  BACKEND_STATUS_QUERY_KEY,
  deriveAuthShellState,
  fetchVerifiedPrincipalWithInvalidation,
  PRINCIPAL_QUERY_KEY,
} from "@/features/shell/authState";
import { ApiProblemError } from "@/platform/api/errors";
import { StateBanner } from "@/shared/ui/StateBanner";
import { colors, spacing, typography } from "@/shared/ui/tokens";

export interface DiagnosticsScreenProps {
  readonly onBack?: () => void;
}

export function DiagnosticsScreen({ onBack }: DiagnosticsScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { config, apiClient, tokenStore, sqliteVersion, sqliteError, isOffline } = useAppRuntime();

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

  const refreshAll = (): void => {
    void statusQuery.refetch();
    void meQuery.refetch();
  };

  return (
    <ScrollView contentContainerStyle={styles.content} style={styles.root}>
      <Card style={styles.card}>
        <Card.Title title={t("navigation.diagnosticsTitle")} />
        <Card.Content style={styles.section}>
          <Text style={styles.body} maxFontSizeMultiplier={2}>
            {`${t("diagnostics.environmentLabel")}: ${config.environment}`}
          </Text>
          <Text style={styles.body} maxFontSizeMultiplier={2}>
            {`${t("diagnostics.apiBaseUrlLabel")}: ${config.apiBaseUrl}`}
          </Text>
          <Button mode="contained" onPress={refreshAll} accessibilityLabel={t("common.refresh")}>
            {t("common.refresh")}
          </Button>
          {onBack ? (
            <Button mode="outlined" onPress={onBack} accessibilityLabel={t("common.backToShell")}>
              {t("common.backToShell")}
            </Button>
          ) : null}
        </Card.Content>
      </Card>

      <Card style={styles.card}>
        <Card.Title title={t("diagnostics.sqliteSectionTitle")} />
        <Card.Content style={styles.section}>
          {sqliteError ? (
            <StateBanner tone="error" title={t("diagnostics.sqliteError")} message={sqliteError} />
          ) : (
            <StateBanner
              tone="info"
              title={t("diagnostics.sqliteReady", { version: sqliteVersion ?? 0 })}
              message={t("diagnostics.sqliteUnencryptedNote")}
            />
          )}
        </Card.Content>
      </Card>

      <Card style={styles.card} testID="diagnostics-auth-card">
        <Card.Title title={t("auth.sectionTitle")} />
        <Card.Content style={styles.section}>
          {meQuery.isLoading ? (
            <Text style={styles.body} maxFontSizeMultiplier={2}>
              {t("backend.loading")}
            </Text>
          ) : authState.kind === "authenticated" ? (
            <StateBanner
              testID="diagnostics-auth-authenticated"
              tone="success"
              title={t("auth.signedInTitle")}
              message={authState.principal.subject}
              metadataLines={[
                `${t("auth.issuerLabel")}: ${authState.principal.issuer}`,
                `${t("auth.scopesLabel")}: ${authState.principal.scopes.join(", ") || "none"}`,
              ]}
            />
          ) : authState.kind === "unavailable" ? (
            <StateBanner
              testID="diagnostics-auth-unavailable"
              tone="warning"
              title={authState.problem.title}
              message={authState.problem.detail}
              metadataLines={[
                `${t("common.errorCodeLabel")}: ${authState.problem.code}`,
                `${t("common.requestIdLabel")}: ${authState.problem.requestId}`,
              ]}
            />
          ) : authState.kind === "signed_out" && authState.rejectionProblem ? (
            <StateBanner
              testID="diagnostics-auth-rejected"
              tone="warning"
              title={t("auth.rejectedTitle")}
              message={authState.rejectionProblem.detail}
              metadataLines={[
                `${t("common.errorCodeLabel")}: ${authState.rejectionProblem.code}`,
                `${t("common.requestIdLabel")}: ${authState.rejectionProblem.requestId}`,
              ]}
            />
          ) : unexpectedError ? (
            <StateBanner
              testID="diagnostics-auth-error"
              tone="error"
              title={
                unexpectedError instanceof ApiProblemError
                  ? unexpectedError.title
                  : unexpectedError.kind
              }
              message={
                unexpectedError instanceof ApiProblemError
                  ? unexpectedError.detail
                  : unexpectedError.message
              }
            />
          ) : (
            <StateBanner
              testID="diagnostics-auth-signed-out"
              tone="info"
              title={t("auth.signedOutTitle")}
              message={t("auth.signedOutBody")}
            />
          )}
        </Card.Content>
      </Card>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  root: {
    flex: 1,
    backgroundColor: colors.background,
  },
  content: {
    padding: spacing.lg,
    gap: spacing.md,
  },
  card: {
    backgroundColor: colors.surface,
  },
  section: {
    gap: spacing.sm,
  },
  body: {
    fontSize: typography.body,
    color: colors.textPrimary,
  },
});
