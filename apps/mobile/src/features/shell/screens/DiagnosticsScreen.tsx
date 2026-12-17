import React from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import {
  BACKEND_STATUS_QUERY_KEY,
  deriveAuthShellState,
  fetchVerifiedPrincipalWithInvalidation,
  PRINCIPAL_QUERY_KEY,
} from "@/features/shell/authState";
import { ApiProblemError } from "@/platform/api/errors";
import { OfflineSecurityError } from "@/platform/security/contracts";
import {
  ActionButton,
  AdaptiveScreenContainer,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { StateBanner } from "@/shared/ui/StateBanner";
import {inspectDraftCheckpoint} from "@/shared/ui/draftCheckpoint";

export const HARDWARE_KEYSTORE_QUERY_KEY = ["hardware-keystore-capabilities"] as const;

export interface DiagnosticsScreenProps {
  readonly onBack?: () => void;
}

export function DiagnosticsScreen({ onBack }: DiagnosticsScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const draftCheckpoint=inspectDraftCheckpoint();
  const queryClient = useQueryClient();
  const {
    config,
    apiClient,
    tokenStore,
    sqliteVersion,
    sqliteError,
    authLockState,
    isOffline,
    inspectHardwareKeystore,
  } = useAppRuntime();

  const statusQuery = useQuery({
    queryKey: BACKEND_STATUS_QUERY_KEY,
    queryFn: () => apiClient.checkBackendStatus(),
    enabled: !isOffline,
  });

  const meQuery = useQuery({
    queryKey: PRINCIPAL_QUERY_KEY,
    queryFn: () => fetchVerifiedPrincipalWithInvalidation(apiClient, tokenStore, queryClient),
    enabled: !isOffline && authLockState === "READY",
  });

  const keystoreQuery = useQuery({
    queryKey: HARDWARE_KEYSTORE_QUERY_KEY,
    queryFn: () => inspectHardwareKeystore(),
    retry: false,
  });

  const { authState, unexpectedError } = deriveAuthShellState({
    data: meQuery.data,
    error: meQuery.error,
    isError: meQuery.isError,
  });

  const refreshAll = (): void => {
    void statusQuery.refetch();
    void keystoreQuery.refetch();
    if (authLockState === "READY") {
      void meQuery.refetch();
    }
  };

  return (
    <AdaptiveScreenContainer testID="diagnostics-screen">
      <SectionCard title="Process-local draft continuity" testID="diagnostics-draft-checkpoint">
        <ScalableText testID="diagnostics-draft-counts">{draftCheckpoint
          ? `Runtime attachments: ${draftCheckpoint.runtimes} · Acknowledged handoffs: ${draftCheckpoint.handoffs} · Lawful hydrations: ${draftCheckpoint.hydrations} · Renderer recoveries: ${draftCheckpoint.rendererRecoveries} · ${draftCheckpoint.status}`
          : "Native text-size handoff is unavailable; editing data is never persisted as a substitute."}</ScalableText>
      </SectionCard>
      <SectionCard title={t("navigation.diagnosticsTitle")} testID="diagnostics-env-card">
        <ScalableText softBreak style={{ fontSize: metrics.bodyFontSize }}>
          {`${t("diagnostics.environmentLabel")}: ${config.environment}`}
        </ScalableText>
        <ScalableText softBreak style={{ fontSize: metrics.bodyFontSize }}>
          {`${t("diagnostics.apiBaseUrlLabel")}: ${config.apiBaseUrl}`}
        </ScalableText>
        <ScalableText softBreak style={{ fontSize: metrics.bodyFontSize }}>
          {`${t("diagnostics.authBaseUrlLabel")}: ${config.authBaseUrl}`}
        </ScalableText>
        <ScalableText softBreak style={{ fontSize: metrics.bodyFontSize }}>
          {`${t("diagnostics.authLockStateLabel")}: ${authLockState}`}
        </ScalableText>
        <ActionButton
          testID="diagnostics-refresh-button"
          label={t("common.refresh")}
          accessibilityLabel={t("common.refresh")}
          onPress={refreshAll}
        />
        {onBack ? (
          <ActionButton
            testID="diagnostics-back-button"
            variant="secondary"
            label={t("common.backToShell")}
            accessibilityLabel={t("common.backToShell")}
            onPress={onBack}
          />
        ) : null}
      </SectionCard>

      <SectionCard
        title={t("diagnostics.keystoreSectionTitle")}
        testID="diagnostics-keystore-card"
      >
        {keystoreQuery.isLoading ? (
          <ScalableText style={{ fontSize: metrics.bodyFontSize }}>
            {t("diagnostics.keystoreLoading")}
          </ScalableText>
        ) : keystoreQuery.data ? (
          <>
            <ScalableText
              testID="diagnostics-keystore-probe-level"
              softBreak
              style={{ fontSize: metrics.bodyFontSize }}
            >
              {`${t("diagnostics.keystoreProbeLevelLabel")}: ${keystoreQuery.data.probeSecurityLevel}`}
            </ScalableText>
            <ScalableText softBreak style={{ fontSize: metrics.bodyFontSize }}>
              {`${t("diagnostics.keystoreProbeInsideHwLabel")}: ${String(keystoreQuery.data.probeInsideSecureHardware)}`}
            </ScalableText>
            <ScalableText softBreak style={{ fontSize: metrics.bodyFontSize }}>
              {`${t("diagnostics.keystoreHwFeatureLabel")}: ${String(keystoreQuery.data.hasHardwareKeystoreFeature)}`}
            </ScalableText>
            <ScalableText softBreak style={{ fontSize: metrics.bodyFontSize }}>
              {`${t("diagnostics.keystoreStrongBoxLabel")}: ${String(keystoreQuery.data.hasStrongBoxFeature)}`}
            </ScalableText>
            <ScalableText softBreak style={{ fontSize: metrics.bodyFontSize }}>
              {`${t("diagnostics.keystoreSecureStoreLevelLabel")}: ${keystoreQuery.data.secureStoreKeySecurityLevel} (hw=${String(keystoreQuery.data.secureStoreKeyInsideSecureHardware)})`}
            </ScalableText>
            <ScalableText softBreak style={{ fontSize: metrics.bodyFontSize }}>
              {`${t("diagnostics.keystoreSecureStoreAliasesLabel")}: ${keystoreQuery.data.secureStoreKeyAliasCount}`}
            </ScalableText>
            <ScalableText softBreak style={{ fontSize: metrics.bodyFontSize }}>
              {`${t("diagnostics.keystoreFlagSecureLabel")}: ${String(keystoreQuery.data.flagSecureEnabledOnWindow)}`}
            </ScalableText>
            <ScalableText softBreak style={{ fontSize: metrics.bodyFontSize }}>
              {`${t("diagnostics.keystoreApiBootLabel")}: API ${keystoreQuery.data.apiLevel} / boot ${keystoreQuery.data.deviceBootCount}`}
            </ScalableText>
          </>
        ) : keystoreQuery.error instanceof OfflineSecurityError &&
          keystoreQuery.error.code === "KEY_UNAVAILABLE" ? (
          <StateBanner
            testID="diagnostics-keystore-unavailable"
            tone="info"
            title={t("diagnostics.keystoreUnavailableTitle")}
            message={t("diagnostics.keystoreUnavailableBody")}
          />
        ) : (
          <StateBanner
            testID="diagnostics-keystore-error"
            tone="error"
            title={t("diagnostics.keystoreErrorTitle")}
            message={
              keystoreQuery.error instanceof Error
                ? keystoreQuery.error.message
                : t("diagnostics.keystoreErrorTitle")
            }
          />
        )}
      </SectionCard>

      <SectionCard title={t("diagnostics.sqliteSectionTitle")} testID="diagnostics-sqlite-card">
        {authLockState === "LOCKED_REAUTH_REQUIRED" ? (
          <StateBanner
            testID="diagnostics-sqlite-locked"
            tone="warning"
            title={t("authScreens.lockedHeading")}
            message={t("authScreens.lockedStatusNotice")}
          />
        ) : sqliteError ? (
          <StateBanner tone="error" title={t("diagnostics.sqliteError")} message={sqliteError} />
        ) : (
          <StateBanner
            tone="info"
            title={t("diagnostics.sqliteReady", { version: sqliteVersion ?? 0 })}
            message={t("diagnostics.sqliteUnencryptedNote")}
          />
        )}
      </SectionCard>

      <SectionCard title={t("auth.sectionTitle")} testID="diagnostics-auth-card">
        {authLockState === "LOCKED_REAUTH_REQUIRED" ? (
          <StateBanner
            testID="diagnostics-auth-locked"
            tone="warning"
            title={t("authScreens.lockedHeading")}
            message={t("authScreens.lockedStatusNotice")}
          />
        ) : meQuery.isLoading ? (
          <ScalableText style={{ fontSize: metrics.bodyFontSize }}>
            {t("backend.loading")}
          </ScalableText>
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
      </SectionCard>
    </AdaptiveScreenContainer>
  );
}
