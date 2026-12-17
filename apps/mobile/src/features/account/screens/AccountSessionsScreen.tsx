import { withDraftAction } from "@/shared/ui/draftCheckpoint";
import React, { useState } from "react";
import { StyleSheet, View } from "react-native";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import { mapAuthErrorToMessage } from "@/features/auth/errorCopy";
import { AuthProviderError } from "@/platform/auth/authClient";
import type { AccountSessionResponseDto } from "@/platform/api/errors";
import {
  ActionButton,
  AdaptiveScreenContainer,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { StateBanner } from "@/shared/ui/StateBanner";
import { colors, radii } from "@/shared/ui/tokens";

export const ACCOUNT_SESSIONS_QUERY_KEY = ["r1", "account", "sessions"] as const;

export interface AccountSessionsScreenProps {
  readonly onBack?: () => void;
  readonly onSignedOut?: () => void;
  readonly onOpenDiagnostics?: () => void;
}

export function AccountSessionsScreen({
  onBack,
  onSignedOut,
  onOpenDiagnostics,
}: AccountSessionsScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const queryClient = useQueryClient();
  const {
    isOffline,
    accountProfile,
    fetchAccountSessions,
    revokeRemoteAccountSession,
    logoutCurrentDevice,
    revokeAllSessionsAndLogout,
  } = useAppRuntime();

  const [actionError, setActionError] = useState<string | null>(null);
  const [revokingId, setRevokingId] = useState<string | null>(null);
  const [signingOut, setSigningOut] = useState(false);

  const sessionsQuery = useQuery({
    queryKey: ACCOUNT_SESSIONS_QUERY_KEY,
    enabled: !isOffline,
    queryFn: async (): Promise<readonly AccountSessionResponseDto[]> => {
      const outcome = await fetchAccountSessions();
      if (!outcome.ok) {
        if (outcome.outcome === "REAUTH_REQUIRED_OFFLINE") {
          throw new AuthProviderError(
            "NETWORK_OFFLINE",
            "Session refresh is temporarily unavailable."
          );
        }
        return [];
      }
      return outcome.data.sessions;
    },
  });

  const handleRevokeSession = withDraftAction(async (sessionId: string): Promise<void> => {
    setActionError(null);
    setRevokingId(sessionId);
    try {
      const outcome = await revokeRemoteAccountSession(sessionId);
      if (outcome.ok) {
        await queryClient.invalidateQueries({ queryKey: ACCOUNT_SESSIONS_QUERY_KEY });
      } else if (outcome.outcome === "REAUTH_REQUIRED_OFFLINE") {
        setActionError(t("authScreens.errorOffline"));
      }
    } catch (error) {
      setActionError(mapAuthErrorToMessage(error, t));
    } finally {
      setRevokingId(null);
    }
  });

  const handleLogoutCurrent = withDraftAction(async (): Promise<void> => {
    setActionError(null);
    setSigningOut(true);
    try {
      await logoutCurrentDevice();
      onSignedOut?.();
    } catch (error) {
      setActionError(mapAuthErrorToMessage(error, t));
    } finally {
      setSigningOut(false);
    }
  });

  const handleRevokeAll = withDraftAction(async (): Promise<void> => {
    setActionError(null);
    if (isOffline) {
      setActionError(t("authScreens.errorOffline"));
      return;
    }
    setSigningOut(true);
    try {
      const result = await revokeAllSessionsAndLogout();
      if (result.status === "REVOKED_AND_WIPED" || result.status === "WIPED_SESSION_REVOKED") {
        onSignedOut?.();
      } else if (result.status === "REAUTH_REQUIRED_OFFLINE") {
        setActionError(t("authScreens.errorOffline"));
      }
    } catch (error) {
      setActionError(mapAuthErrorToMessage(error, t));
    } finally {
      setSigningOut(false);
    }
  });

  return (
    <AdaptiveScreenContainer testID="account-sessions-screen">
      <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
        {t("sessions.heading")}
      </ScalableText>

      {isOffline ? (
        <StateBanner
          testID="sessions-offline-banner"
          tone="warning"
          title={t("connectivity.offlineTitle")}
          message={t("sessions.offlineSessionsNote")}
        />
      ) : null}

      {actionError ? (
        <StateBanner
          testID="sessions-action-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={actionError}
        />
      ) : null}

      {accountProfile ? (
        <SectionCard title={t("sessions.profileSection")} testID="account-profile-card">
          <ScalableText style={[styles.metaLine, { fontSize: metrics.bodyFontSize }]}>
            {`${t("sessions.displayNameLabel")}: ${accountProfile.displayName}`}
          </ScalableText>
          <ScalableText style={[styles.metaLine, { fontSize: metrics.bodyFontSize }]}>
            {`${t("sessions.currencyLabel")}: ${accountProfile.preferredCurrency}`}
          </ScalableText>
          <ScalableText softBreak style={[styles.metaLine, { fontSize: metrics.bodyFontSize }]}>
            {`${t("sessions.timezoneLabel")}: ${accountProfile.homeTimezone}`}
          </ScalableText>
          <ScalableText style={[styles.metaLine, { fontSize: metrics.captionFontSize }]}>
            {`${t("sessions.epochLabel")}: ${accountProfile.sessionEpoch}`}
          </ScalableText>
        </SectionCard>
      ) : null}

      <SectionCard title={t("sessions.sessionsSection")} testID="account-sessions-card">
        {isOffline ? (
          <ScalableText style={[styles.mutedText, { fontSize: metrics.bodyFontSize }]}>
            {t("sessions.offlineSessionsNote")}
          </ScalableText>
        ) : sessionsQuery.isLoading ? (
          <ScalableText testID="sessions-loading-text" style={{ fontSize: metrics.bodyFontSize }}>
            {t("sessions.loadingSessions")}
          </ScalableText>
        ) : sessionsQuery.isError ? (
          <StateBanner
            testID="sessions-load-error-banner"
            tone="error"
            title={t("sessions.errorLoadSessions")}
            message={mapAuthErrorToMessage(sessionsQuery.error, t)}
            actionLabel={t("common.retry")}
            onAction={() => {
              void sessionsQuery.refetch();
            }}
          />
        ) : !sessionsQuery.data || sessionsQuery.data.length === 0 ? (
          <ScalableText testID="sessions-empty-text" style={{ fontSize: metrics.bodyFontSize }}>
            {t("sessions.emptySessions")}
          </ScalableText>
        ) : (
          <View style={styles.sessionList}>
            {sessionsQuery.data.map((session) => (
              <View
                key={session.id}
                testID={`session-row-${session.id}`}
                style={styles.sessionRow}
              >
                <ScalableText style={[styles.deviceLabel, { fontSize: metrics.bodyFontSize }]}>
                  {session.device_label}
                </ScalableText>
                <ScalableText style={[styles.badgeLine, { fontSize: metrics.captionFontSize }]}>
                  {[
                    session.is_current ? t("sessions.currentDeviceTag") : null,
                    session.status === "ACTIVE"
                      ? t("sessions.statusActive")
                      : t("sessions.statusRevoked"),
                  ]
                    .filter(Boolean)
                    .join(" • ")}
                </ScalableText>
                <ScalableText
                  softBreak
                  style={[styles.mutedText, { fontSize: metrics.captionFontSize }]}
                >
                  {`${t("sessions.lastSeenLabel")}: ${session.last_seen_at}`}
                </ScalableText>
                {!session.is_current && session.status === "ACTIVE" ? (
                  <ActionButton
                    testID={`revoke-session-${session.id}`}
                    variant="secondary"
                    label={
                      revokingId === session.id
                        ? t("sessions.revoking")
                        : t("sessions.revokeButton")
                    }
                    loading={revokingId === session.id}
                    disabled={signingOut}
                    onPress={() => {
                      void handleRevokeSession(session.id);
                    }}
                  />
                ) : null}
              </View>
            ))}
          </View>
        )}
      </SectionCard>

      <View style={styles.actionsBlock}>
        <ActionButton
          testID="sessions-logout-current-button"
          variant="danger"
          label={signingOut ? t("sessions.loggingOut") : t("sessions.logoutThisDevice")}
          loading={signingOut}
          onPress={() => {
            void handleLogoutCurrent();
          }}
        />
        <ActionButton
          testID="sessions-revoke-all-button"
          variant="danger"
          label={signingOut ? t("sessions.loggingOut") : t("sessions.revokeAllDevices")}
          loading={signingOut}
          disabled={isOffline}
          onPress={() => {
            void handleRevokeAll();
          }}
        />
        {onOpenDiagnostics ? (
          <ActionButton
            testID="sessions-diagnostics-button"
            variant="secondary"
            label={t("common.openDiagnostics")}
            onPress={onOpenDiagnostics}
          />
        ) : null}
        {onBack ? (
          <ActionButton
            testID="sessions-back-button"
            variant="secondary"
            label={t("common.back")}
            onPress={onBack}
          />
        ) : null}
      </View>
    </AdaptiveScreenContainer>
  );
}

const styles = StyleSheet.create({
  heading: {
    fontWeight: "700",
    color: colors.textPrimary,
  },
  metaLine: {
    color: colors.textPrimary,
  },
  mutedText: {
    color: colors.textSecondary,
  },
  sessionList: {
    gap: 12,
  },
  sessionRow: {
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radii.sm,
    padding: 10,
    gap: 6,
    backgroundColor: colors.background,
  },
  deviceLabel: {
    fontWeight: "700",
    color: colors.textPrimary,
  },
  badgeLine: {
    fontWeight: "600",
    color: colors.primary,
  },
  actionsBlock: {
    gap: 10,
  },
});
