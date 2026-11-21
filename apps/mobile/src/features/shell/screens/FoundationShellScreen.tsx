import React from "react";
import { ScrollView, StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";
import { ActivityIndicator, Button, Card, Text } from "react-native-paper";

import type { BackendStatusSnapshot } from "@/platform/api/client";
import { ApiProblemError, ApiTransportError } from "@/platform/api/errors";
import type { AuthShellState } from "@/features/shell/authState";
import { StateBanner } from "@/shared/ui/StateBanner";
import { SyncStatusBadge, type SyncStatus } from "@/shared/ui/SyncStatusBadge";
import { colors, spacing, typography } from "@/shared/ui/tokens";

export type { AuthShellState } from "@/features/shell/authState";

export interface FoundationShellViewProps {
  readonly loading: boolean;
  readonly isOffline: boolean;
  readonly syncStatus: SyncStatus;
  readonly backendStatus: BackendStatusSnapshot | null;
  readonly authState: AuthShellState;
  readonly error: ApiProblemError | ApiTransportError | null;
  readonly onRetry: () => void;
  readonly onOpenDiagnostics?: () => void;
}

export function FoundationShellView({
  loading,
  isOffline,
  syncStatus,
  backendStatus,
  authState,
  error,
  onRetry,
  onOpenDiagnostics,
}: FoundationShellViewProps): React.JSX.Element {
  const { t } = useTranslation();

  return (
    <ScrollView
      contentContainerStyle={styles.content}
      style={styles.root}
      testID="foundation-shell-scroll"
    >
      <View style={styles.headerRow}>
        <Text style={styles.title} maxFontSizeMultiplier={2}>
          {t("common.appName")}
        </Text>
        <SyncStatusBadge status={syncStatus} testID="shell-sync-badge" />
      </View>

      {isOffline ? (
        <StateBanner
          testID="shell-offline-banner"
          tone="warning"
          title={t("connectivity.offlineTitle")}
          message={t("connectivity.offlineBody")}
        />
      ) : (
        <StateBanner
          testID="shell-online-banner"
          tone="info"
          title={t("connectivity.onlineTitle")}
          message={t("connectivity.onlineBody")}
        />
      )}

      {loading ? (
        <Card style={styles.card} testID="shell-loading-card">
          <Card.Content style={styles.loadingRow}>
            <ActivityIndicator animating accessibilityLabel={t("backend.loading")} />
            <Text style={styles.body} maxFontSizeMultiplier={2}>
              {t("backend.loading")}
            </Text>
          </Card.Content>
        </Card>
      ) : null}

      {error ? (
        <StateBanner
          testID="shell-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={error instanceof ApiProblemError ? error.detail : error.message}
          metadataLines={
            error instanceof ApiProblemError
              ? [
                  `${t("common.errorCodeLabel")}: ${error.code}`,
                  `${t("common.requestIdLabel")}: ${error.requestId}`,
                  ...error.issues.map((issue) => `${issue.field}: ${issue.message} (${issue.code})`),
                  t("shell.errorSavedLocallyNote"),
                  t("shell.errorNotSentNote"),
                ]
              : [
                  `${t("common.errorCodeLabel")}: ${error.kind}`,
                  t("shell.errorSavedLocallyNote"),
                  t("shell.errorNotSentNote"),
                ]
          }
          actionLabel={t("common.retry")}
          onAction={onRetry}
        />
      ) : null}

      {backendStatus ? (
        <Card style={styles.card} testID="shell-backend-card">
          <Card.Title title={t("backend.sectionTitle")} />
          <Card.Content style={styles.sectionBody}>
            <Text style={styles.body} maxFontSizeMultiplier={2}>
              {backendStatus.live ? t("backend.liveOk") : t("backend.liveDown")}
            </Text>
            {backendStatus.dataReady ? (
              <StateBanner
                testID="shell-readiness-ready"
                tone="success"
                title={t("backend.readyOk")}
                message={
                  backendStatus.readinessRequestId
                    ? `${t("common.requestIdLabel")}: ${backendStatus.readinessRequestId}`
                    : t("backend.readyOk")
                }
              />
            ) : (
              <StateBanner
                testID="shell-readiness-not-ready"
                tone="warning"
                title={
                  backendStatus.live && backendStatus.readinessProblem?.status === 503
                    ? t("backend.readyUnwired")
                    : t("backend.readyDown")
                }
                message={
                  backendStatus.readinessProblem?.detail ??
                  backendStatus.transportError?.message ??
                  t("backend.readyDown")
                }
                metadataLines={
                  backendStatus.readinessProblem
                    ? [
                        `${t("common.errorCodeLabel")}: ${backendStatus.readinessProblem.code}`,
                        `${t("common.requestIdLabel")}: ${backendStatus.readinessProblem.requestId}`,
                      ]
                    : undefined
                }
              />
            )}
          </Card.Content>
        </Card>
      ) : null}

      <Card style={styles.card} testID="shell-auth-card">
        <Card.Title title={t("auth.sectionTitle")} />
        <Card.Content style={styles.sectionBody}>
          {authState.kind === "signed_out" ? (
            <StateBanner
              testID="shell-auth-signed-out"
              tone={authState.rejectionProblem ? "warning" : "info"}
              title={
                authState.rejectionProblem ? t("auth.rejectedTitle") : t("auth.signedOutTitle")
              }
              message={authState.rejectionProblem?.detail ?? t("auth.signedOutBody")}
              metadataLines={
                authState.rejectionProblem
                  ? [
                      `${t("common.errorCodeLabel")}: ${authState.rejectionProblem.code}`,
                      `${t("common.requestIdLabel")}: ${authState.rejectionProblem.requestId}`,
                    ]
                  : undefined
              }
            />
          ) : null}

          {authState.kind === "unavailable" ? (
            <StateBanner
              testID="shell-auth-unavailable"
              tone="warning"
              title={t("auth.unavailableTitle")}
              message={t("auth.unavailableBody")}
              metadataLines={[
                `${t("common.errorCodeLabel")}: ${authState.problem.code}`,
                `${t("common.requestIdLabel")}: ${authState.problem.requestId}`,
              ]}
            />
          ) : null}

          {authState.kind === "expired_offline" ? (
            <StateBanner
              testID="shell-auth-expired-offline"
              tone="warning"
              title={t("auth.expiredOfflineTitle")}
              message={t("auth.expiredOfflineBody")}
              metadataLines={[`Pending local drafts preserved: ${authState.pendingDraftCount}`]}
            />
          ) : null}

          {authState.kind === "authenticated" ? (
            <StateBanner
              testID="shell-auth-authenticated"
              tone="success"
              title={t("auth.signedInTitle")}
              message={authState.displayLabel ?? authState.principal.subject}
              metadataLines={[
                `${t("auth.issuerLabel")}: ${authState.principal.issuer}`,
                `${t("auth.subjectLabel")}: ${authState.principal.subject}`,
                `${t("auth.scopesLabel")}: ${authState.principal.scopes.join(", ") || "none"}`,
              ]}
            />
          ) : null}
        </Card.Content>
      </Card>

      <Card style={styles.card} testID="shell-empty-card">
        <Card.Title title={t("shell.emptyTitle")} />
        <Card.Content style={styles.sectionBody}>
          <Text style={styles.body} maxFontSizeMultiplier={2}>
            {t("shell.emptyBody")}
          </Text>
          <View style={styles.actionsRow}>
            <Button mode="contained" onPress={onRetry} accessibilityLabel={t("common.refresh")}>
              {t("common.refresh")}
            </Button>
            {onOpenDiagnostics ? (
              <Button
                mode="outlined"
                onPress={onOpenDiagnostics}
                accessibilityLabel={t("common.openDiagnostics")}
              >
                {t("common.openDiagnostics")}
              </Button>
            ) : null}
          </View>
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
  headerRow: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    gap: spacing.sm,
  },
  title: {
    fontSize: typography.title,
    fontWeight: "700",
    color: colors.textPrimary,
  },
  card: {
    backgroundColor: colors.surface,
  },
  sectionBody: {
    gap: spacing.sm,
  },
  loadingRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.md,
  },
  body: {
    fontSize: typography.body,
    color: colors.textPrimary,
  },
  actionsRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: spacing.sm,
    marginTop: spacing.xs,
  },
});
