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
import { TripNavigationBar, type TripNavDestination } from "@/shared/ui/NavigationBar";
import { StateBanner } from "@/shared/ui/StateBanner";
import { SyncStatusLine } from "@/shared/ui/SyncStatusLine";
import { colors, spacing, typography } from "@/shared/ui/tokens";

export interface TripMoreScreenProps {
  readonly tripId: string;
  readonly onBack?: () => void;
  readonly onOpenDetails?: () => void;
  readonly onOpenSyncDetails?: () => void;
  readonly onOpenToday?: () => void;
  readonly onOpenExplore?: () => void;
  readonly onOpenAccountSessions?: () => void;
  readonly onOpenDiagnostics?: () => void;
  readonly onOpenExecutionTool?: (path: string) => void;
  readonly onSelectTripNav?: (destination: TripNavDestination) => void;
}

/**
 * Trip More screen (`/trips/[tripId]/more`).
 *
 * Links strictly to real implemented destinations. Deferred features (Vault, Archive/Trash
 * lifecycle editors, reminders, exports) are intentionally omitted so zero inert buttons exist.
 */
export function TripMoreScreen({
  tripId,
  onBack,
  onOpenDetails,
  onOpenSyncDetails,
  onOpenToday,
  onOpenExplore,
  onOpenAccountSessions,
  onOpenDiagnostics,
  onOpenExecutionTool,
  onSelectTripNav,
}: TripMoreScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    isOffline,
    authSyncState,
    protocolState,
    trips,
    conflicts,
    lastSyncedAt,
    isSyncing,
  } = useAppRuntime();

  const trip = trips.find((item) => item.id === tripId) ?? null;

  if (!trip) {
    return (
      <AdaptiveScreenContainer testID="trip-more-not-found-screen">
        <StateBanner
          testID="trip-more-not-found-banner"
          tone="warning"
          title={t("trips.notFoundTitle")}
          message={t("trips.notFoundBody")}
          actionLabel={onBack ? t("common.back") : undefined}
          onAction={onBack}
        />
      </AdaptiveScreenContainer>
    );
  }

  const tripConflicts = conflicts.filter(
    (c) => c.entityId === trip.id || c.scopeId === trip.scopeId
  );
  const failedCount = trip.syncBadge === "Sync failed" ? 1 : 0;

  return (
    <AdaptiveScreenContainer testID="trip-more-screen">
      <View style={[styles.mainContent, { gap: metrics.sectionGap }]}>
        <View style={styles.headerBlock}>
          <ScalableText style={[styles.eyebrow, { fontSize: metrics.captionFontSize }]}>
            {trip.title}
          </ScalableText>
          <ScalableText
            accessibilityRole="header"
            style={[
              styles.heading,
              { fontSize: metrics.isLargeFont ? metrics.headingFontSize : typography.display },
            ]}
          >
            {t("b51.moreHeadline")}
          </ScalableText>
          <ScalableText style={[styles.subtitle, { fontSize: metrics.captionFontSize }]}>
            {t("b51.moreSubtitle")}
          </ScalableText>
        </View>

        <SectionCard title="Trip tools" testID="trip-more-tools-card">
          {onOpenDetails ? (
            <ActionRow
              testID="more-row-details"
              title={t("b51.overviewOpenDetails")}
              subtitle={t("b51.overviewOpenDetailsSub")}
              onPress={onOpenDetails}
            />
          ) : null}
          {onOpenSyncDetails ? (
            <ActionRow
              testID="more-row-sync"
              title={t("b51.overviewOpenSync")}
              subtitle={t("b51.overviewOpenSyncSub")}
              onPress={onOpenSyncDetails}
            />
          ) : null}
          {onOpenToday ? (
            <ActionRow
              testID="more-row-today"
              title={t("b51.overviewOpenToday")}
              subtitle={t("b51.overviewOpenTodaySub")}
              onPress={onOpenToday}
            />
          ) : null}
          {onOpenExplore ? (
            <ActionRow
              testID="more-row-ideas"
              title={t("b51.overviewOpenIdeas")}
              subtitle={t("b51.overviewOpenIdeasSub")}
              hideDivider
              onPress={onOpenExplore}
            />
          ) : null}
        </SectionCard>

        {onOpenExecutionTool && <SectionCard title="Execution & records" testID="more-execution-tools">
          {[["records/bookings", "Bookings"], ["records/lodgings", "Lodging segments"], ["records/review", "Records needing review"], ["checklist", "Checklist & due tasks"], ["settings", "Trip alert preferences"], ["lifecycle", "Trip lifecycle"], ["boundaries", "Trip boundaries"], ["trash", "Restore from Trash"]].map(([path, title]) => <ActionRow key={path} testID={`more-tool-${path}`} title={title!} onPress={() => onOpenExecutionTool(path!)}/>)}
        </SectionCard>}
        <SectionCard title="Account & device" testID="trip-more-account-card">
          {onOpenAccountSessions ? (
            <ActionRow
              testID="more-row-sessions"
              title={t("navigation.accountSessionsTitle")}
              subtitle="Trusted devices, remote revocation, and sign-out"
              onPress={onOpenAccountSessions}
            />
          ) : null}
          {onOpenDiagnostics ? (
            <ActionRow
              testID="more-row-diagnostics"
              title={t("navigation.diagnosticsTitle")}
              subtitle="Local encrypted storage and hardware Keystore status"
              hideDivider
              onPress={onOpenDiagnostics}
            />
          ) : null}
        </SectionCard>
      </View>

      <View style={styles.footerBlock}>
        {onOpenSyncDetails ? (
          <SyncStatusLine
            testID="trip-more-sync-status-line"
            protocolState={protocolState}
            authSyncState={authSyncState}
            conflictCount={tripConflicts.length}
            failedCount={failedCount}
            pendingCount={trip.pendingCount}
            isSyncing={isSyncing}
            isOffline={isOffline}
            lastSyncedAt={lastSyncedAt}
            onPress={onOpenSyncDetails}
          />
        ) : null}
        {onSelectTripNav ? (
          <TripNavigationBar active="more" onSelect={onSelectTripNav} />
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
  eyebrow: {
    color: colors.textSecondary,
    fontWeight: "600",
  },
  heading: {
    fontWeight: "600",
    color: colors.textPrimary,
    letterSpacing: -0.3,
  },
  subtitle: {
    color: colors.textSecondary,
  },
});
