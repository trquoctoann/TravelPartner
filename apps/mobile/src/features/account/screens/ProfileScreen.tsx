import React from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import {
  ActionRow,
  AdaptiveScreenContainer,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { GlobalNavigationBar, type GlobalNavDestination } from "@/shared/ui/NavigationBar";
import { SyncStatusLine } from "@/shared/ui/SyncStatusLine";
import { WayfoldBrandHeader } from "@/shared/ui/WayfoldBrandHeader";
import { colors, spacing, typography } from "@/shared/ui/tokens";

export interface ProfileScreenProps {
  readonly onOpenAccountSessions?: () => void;
  readonly onOpenSyncDetails?: () => void;
  readonly onOpenDiagnostics?: () => void;
  readonly onSelectGlobalNav?: (destination: GlobalNavDestination) => void;
}

/**
 * Global Profile screen (`/profile`).
 *
 * Exposes strictly real signed-in account metadata and direct links to existing Account & Devices
 * (sessions + guarded sign-out), Offline & sync details, and Foundation Diagnostics. Does not
 * fabricate editable preference forms.
 */
export function ProfileScreen({
  onOpenAccountSessions,
  onOpenSyncDetails,
  onOpenDiagnostics,
  onSelectGlobalNav,
}: ProfileScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    accountProfile,
    isOffline,
    authSyncState,
    protocolState,
    trips,
    conflicts,
    lastSyncedAt,
    isSyncing,
  } = useAppRuntime();

  const totalPendingCount = trips.reduce((acc, item) => acc + item.pendingCount, 0);
  const failedCount = trips.filter((item) => item.syncBadge === "Sync failed").length;

  return (
    <AdaptiveScreenContainer testID="profile-screen">
      <View style={[styles.mainContent, { gap: metrics.sectionGap }]}>
        <WayfoldBrandHeader />

        <View style={styles.headerBlock}>
          <ScalableText
            accessibilityRole="header"
            style={[
              styles.heading,
              { fontSize: metrics.isLargeFont ? metrics.headingFontSize : typography.display },
            ]}
          >
            {t("b51.profileHeadline")}
          </ScalableText>
          <ScalableText style={[styles.subtitle, { fontSize: metrics.captionFontSize }]}>
            {t("b51.profileSubtitle")}
          </ScalableText>
        </View>

        <SectionCard title={t("sessions.profileSection")} testID="profile-account-card">
          <View style={styles.metaList}>
            <View style={styles.metaItem}>
              <ScalableText style={[styles.metaLabel, { fontSize: metrics.captionFontSize }]}>
                {t("sessions.displayNameLabel")}
              </ScalableText>
              <ScalableText
                testID="profile-display-name"
                style={[styles.metaValue, { fontSize: metrics.bodyFontSize }]}
              >
                {accountProfile?.displayName || "TravelPartner member"}
              </ScalableText>
            </View>
            <View style={styles.metaItem}>
              <ScalableText style={[styles.metaLabel, { fontSize: metrics.captionFontSize }]}>
                {t("sessions.currencyLabel")}
              </ScalableText>
              <ScalableText
                testID="profile-currency"
                style={[styles.metaValue, { fontSize: metrics.bodyFontSize }]}
              >
                {accountProfile?.preferredCurrency ?? "USD"}
              </ScalableText>
            </View>
            <View style={styles.metaItem}>
              <ScalableText style={[styles.metaLabel, { fontSize: metrics.captionFontSize }]}>
                {t("sessions.timezoneLabel")}
              </ScalableText>
              <ScalableText
                softBreak
                testID="profile-timezone"
                style={[styles.metaValue, { fontSize: metrics.bodyFontSize }]}
              >
                {accountProfile?.homeTimezone ?? "Not set"}
              </ScalableText>
            </View>
            <View style={styles.metaItem}>
              <ScalableText style={[styles.metaLabel, { fontSize: metrics.captionFontSize }]}>
                {t("sessions.epochLabel")}
              </ScalableText>
              <ScalableText
                testID="profile-session-epoch"
                style={[styles.metaValue, { fontSize: metrics.bodyFontSize }]}
              >
                {String(accountProfile?.sessionEpoch ?? "—")}
              </ScalableText>
            </View>
          </View>
        </SectionCard>

        <SectionCard title="Security, sync & device tools" testID="profile-links-card">
          {onOpenAccountSessions ? (
            <ActionRow
              testID="profile-row-sessions"
              title={t("navigation.accountSessionsTitle")}
              subtitle="Trusted devices, remote revocation, and guarded sign-out"
              onPress={onOpenAccountSessions}
            />
          ) : null}
          {onOpenSyncDetails ? (
            <ActionRow
              testID="profile-row-sync"
              title={t("navigation.syncDetailsTitle")}
              subtitle="Saved local drafts, pending sync order, and conflict review"
              onPress={onOpenSyncDetails}
            />
          ) : null}
          {onOpenDiagnostics ? (
            <ActionRow
              testID="profile-row-diagnostics"
              title={t("navigation.diagnosticsTitle")}
              subtitle="Encrypted local database and hardware Keystore status"
              hideDivider
              onPress={onOpenDiagnostics}
            />
          ) : null}
        </SectionCard>
      </View>

      <View style={styles.footerBlock}>
        {onOpenSyncDetails ? (
          <SyncStatusLine
            testID="profile-sync-status-line"
            protocolState={protocolState}
            authSyncState={authSyncState}
            conflictCount={conflicts.length}
            failedCount={failedCount}
            pendingCount={totalPendingCount}
            isSyncing={isSyncing}
            isOffline={isOffline}
            lastSyncedAt={lastSyncedAt}
            onPress={onOpenSyncDetails}
          />
        ) : null}
        {onSelectGlobalNav ? (
          <GlobalNavigationBar active="profile" onSelect={onSelectGlobalNav} />
        ) : null}
      </View>
    </AdaptiveScreenContainer>
  );
}

const styles = StyleSheet.create({
  mainContent: {
    flexGrow: 1,
  },
  footerBlock: {
    gap: spacing.sm,
    marginTop: spacing.sm,
  },
  headerBlock: {
    gap: spacing.xs,
  },
  heading: {
    fontWeight: "600",
    color: colors.textPrimary,
    letterSpacing: -0.3,
  },
  subtitle: {
    color: colors.textSecondary,
  },
  metaList: {
    gap: spacing.md,
  },
  metaItem: {
    gap: 2,
  },
  metaLabel: {
    color: colors.textSecondary,
    fontWeight: "500",
  },
  metaValue: {
    color: colors.textPrimary,
    fontWeight: "600",
  },
});
