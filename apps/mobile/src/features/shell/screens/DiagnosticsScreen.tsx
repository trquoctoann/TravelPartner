import React from "react";
import { ScrollView, StyleSheet } from "react-native";
import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { Button, Card, Text } from "react-native-paper";

import { useAppRuntime } from "@/bootstrap/providers";
import { ApiProblemError, ApiTransportError } from "@/platform/api/errors";
import { StateBanner } from "@/shared/ui/StateBanner";
import { colors, spacing, typography } from "@/shared/ui/tokens";

export interface DiagnosticsScreenProps {
  readonly onBack?: () => void;
}

export function DiagnosticsScreen({ onBack }: DiagnosticsScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const { config, apiClient, sqliteVersion, sqliteError } = useAppRuntime();

  const statusQuery = useQuery({
    queryKey: ["foundation-diagnostics-backend-status"],
    queryFn: () => apiClient.checkBackendStatus(),
  });

  const meQuery = useQuery({
    queryKey: ["foundation-diagnostics-me"],
    queryFn: () => apiClient.getCurrentPrincipal(),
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
          <Button mode="contained" onPress={refreshAll}>
            {t("common.refresh")}
          </Button>
          {onBack ? (
            <Button mode="outlined" onPress={onBack}>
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

      <Card style={styles.card}>
        <Card.Title title={t("auth.sectionTitle")} />
        <Card.Content style={styles.section}>
          {meQuery.data ? (
            <StateBanner
              tone="success"
              title={t("auth.signedInTitle")}
              message={meQuery.data.subject}
              metadataLines={[
                `${t("auth.issuerLabel")}: ${meQuery.data.issuer}`,
                `${t("auth.scopesLabel")}: ${meQuery.data.scopes.join(", ") || "none"}`,
              ]}
            />
          ) : meQuery.error instanceof ApiProblemError ? (
            <StateBanner
              tone="warning"
              title={meQuery.error.title}
              message={meQuery.error.detail}
              metadataLines={[
                `${t("common.errorCodeLabel")}: ${meQuery.error.code}`,
                `${t("common.requestIdLabel")}: ${meQuery.error.requestId}`,
              ]}
            />
          ) : meQuery.error instanceof ApiTransportError ? (
            <StateBanner tone="error" title={meQuery.error.kind} message={meQuery.error.message} />
          ) : (
            <Text style={styles.body} maxFontSizeMultiplier={2}>
              {t("backend.loading")}
            </Text>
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
