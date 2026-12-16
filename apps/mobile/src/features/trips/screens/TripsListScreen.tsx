import React, { useRef } from "react";
import { Pressable, StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import { StatusChip } from "@/features/r1_1/shared";
import type { VisibleTripView } from "@/platform/sync/syncStore";
import {
  ActionButton,
  AdaptiveScreenContainer,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { useHardwareFocus } from "@/shared/ui/hardwareFocus";
import {
  GlobalNavigationBar,
  type GlobalNavDestination,
} from "@/shared/ui/NavigationBar";
import { StateBanner } from "@/shared/ui/StateBanner";
import { SyncStatusBadge } from "@/shared/ui/SyncStatusBadge";
import { SyncStatusLine } from "@/shared/ui/SyncStatusLine";
import { WayfoldBrandHeader } from "@/shared/ui/WayfoldBrandHeader";
import { colors, radii, spacing, typography } from "@/shared/ui/tokens";
import {
  formatTravelerCount,
  formatTripDateSpan,
  formatTripPhaseLabel,
  mapSyncBadgeToStatus,
  tripPhaseChipTone,
} from "../tripHelpers";

export interface TripsListScreenProps {
  readonly onCreateTrip?: () => void;
  readonly onOpenTrip?: (tripId: string) => void;
  readonly onOpenConflict?: (operationId: string) => void;
  readonly onOpenSyncDetails?: () => void;
  readonly onOpenTrash?: () => void;
  readonly onSelectGlobalNav?: (destination: GlobalNavDestination) => void;
  readonly onOpenAccountSessions?: () => void;
  readonly onOpenDiagnostics?: () => void;
  readonly onOpenSignIn?: () => void;
}

interface TripCardItemProps {
  readonly trip: VisibleTripView;
  readonly onPress?: () => void;
}

function TripCardItem({ trip, onPress }: TripCardItemProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const cardRef = useRef<View>(null);
  const focus = useHardwareFocus(cardRef, !onPress);
  const phaseLabel = formatTripPhaseLabel(trip.status);
  const dateSpan = formatTripDateSpan(
    trip.startAtUtc,
    trip.endAtUtc,
    trip.startTimezone,
    trip.endTimezone
  );

  return (
    <Pressable
      ref={cardRef}
      testID={`trip-card-${trip.id}`}
      accessibilityRole="button"
      accessibilityLabel={`${trip.title}, ${trip.destinationSummary}, ${phaseLabel}, ${trip.syncBadge}`}
      focusable={Boolean(onPress)}
      onFocus={focus.onFocus}
      onBlur={focus.onBlur}
      onPress={onPress}
      style={({ pressed }) => [
        styles.tripCard,
        focus.isFocused ? styles.tripCardFocused : styles.tripCardIdle,
        pressed ? styles.tripCardPressed : null,
      ]}
    >
      <View style={[styles.tripCoverBand, { padding: metrics.cardPadding }]}>
        <View style={styles.tripCoverTopRow}>
          <StatusChip label={phaseLabel} tone={tripPhaseChipTone(trip.status)} />
          <ScalableText
            testID={`trip-card-dates-${trip.id}`}
            style={[styles.coverMeta, { fontSize: metrics.captionFontSize }]}
          >
            {dateSpan}
          </ScalableText>
        </View>
        <ScalableText
          style={[
            styles.tripTitle,
            { fontSize: metrics.isLargeFont ? metrics.cardTitleFontSize : typography.section },
          ]}
        >
          {trip.title}
        </ScalableText>
        <ScalableText style={[styles.destinationText, { fontSize: metrics.bodyFontSize }]}>
          {trip.destinationSummary}
        </ScalableText>
      </View>

      <View
        style={[
          styles.tripCardBody,
          { padding: metrics.cardPadding, gap: metrics.fieldGap },
        ]}
      >
        <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
          {`${t("trips.modeSoloLabel")} · ${formatTravelerCount(trip.expectedTravelers)} · ${trip.baseCurrency}`}
        </ScalableText>
        <SyncStatusBadge
          testID={`trip-badge-${trip.id}`}
          status={mapSyncBadgeToStatus(trip.syncBadge)}
        />
      </View>
    </Pressable>
  );
}

/**
 * Local-first Solo Trips list screen implementing Monochrome Journeys revision 3.
 * Renders Trips strictly from local SQLCipher `SyncStore` state — zero dual server state.
 */
export function TripsListScreen({
  onCreateTrip,
  onOpenTrip,
  onOpenConflict,
  onOpenSyncDetails,
  onOpenTrash,
  onSelectGlobalNav,
  onOpenSignIn,
}: TripsListScreenProps): React.JSX.Element {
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
    syncNow,
  } = useAppRuntime();

  const firstConflict = conflicts[0] ?? null;
  const totalPendingCount = trips.reduce((acc, item) => acc + item.pendingCount, 0);
  const failedCount = trips.filter((item) => item.syncBadge === "Sync failed").length;

  return (
    <AdaptiveScreenContainer testID="trips-list-screen">
      <View style={[styles.mainContent, { gap: metrics.sectionGap }]}>
        <WayfoldBrandHeader />

        <View style={styles.headerBlock}>
          <ScalableText
            accessibilityRole="header"
            style={[
              styles.displayHeading,
              { fontSize: metrics.isLargeFont ? metrics.headingFontSize : typography.display },
            ]}
          >
            {t("b51.tripsHeadline")}
          </ScalableText>
          <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
            {t("b51.tripsSubtitle")}
          </ScalableText>
        </View>

        {isOffline ? (
          <StateBanner
            testID="trips-offline-banner"
            tone="warning"
            title={t("trips.offlineBannerTitle")}
            message={t("trips.offlineBannerBody")}
          />
        ) : null}

        {authSyncState === "REAUTH_REQUIRED" ? (
          <StateBanner
            testID="trips-reauth-offline-banner"
            tone="warning"
            title={t("trips.reauthOfflineTitle")}
            message={t("trips.reauthOfflineBody")}
            actionLabel={!isOffline && onOpenSignIn ? t("trips.reauthSignInAction") : undefined}
            onAction={onOpenSignIn}
          />
        ) : null}

        {protocolState === "UPGRADE_REQUIRED" ? (
          <StateBanner
            testID="trips-upgrade-banner"
            tone="error"
            title={t("sync.upgradeTitle")}
            message={t("sync.upgradeBody")}
          />
        ) : null}

        {firstConflict ? (
          <StateBanner
            testID="trips-conflict-summary-banner"
            tone="warning"
            title={t("trips.conflictSummaryTitle")}
            message={t("trips.conflictSummaryBody", { count: conflicts.length })}
            actionLabel={onOpenConflict ? t("trips.reviewConflictButton") : undefined}
            onAction={
              onOpenConflict
                ? () => {
                    onOpenConflict(firstConflict.operationId);
                  }
                : undefined
            }
          />
        ) : null}

        <View style={styles.primaryActions}>
          {onCreateTrip ? (
            <ActionButton
              testID="trips-create-button"
              label={t("trips.createButton")}
              onPress={onCreateTrip}
            />
          ) : null}
          <ActionButton
            testID="trips-sync-now-button"
            variant="secondary"
            label={isSyncing ? t("sync.syncing") : t("sync.syncNow")}
            busyLabel={t("sync.syncing")}
            loading={isSyncing}
            disabled={isSyncing}
            onPress={() => {
              void syncNow({ force: true, trigger: "manual" });
            }}
          />
        </View>

        {trips.length === 0 ? (
          <SectionCard title={t("trips.emptyTitle")} surface="soft" testID="trips-empty-card">
            <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
              {t("trips.emptyBody")}
            </ScalableText>
          </SectionCard>
        ) : (
          <View style={styles.listStack} testID="trips-list-items">
            {trips.map((trip) => (
              <TripCardItem
                key={trip.id}
                trip={trip}
                onPress={onOpenTrip ? () => onOpenTrip(trip.id) : undefined}
              />
            ))}
          </View>
        )}
      </View>

      <View style={styles.footerBlock}>
        {onOpenTrash && <ActionButton testID="trips-open-trash" label="Restore from Trash" variant="secondary" onPress={onOpenTrash}/>}
        {onOpenSyncDetails ? (
          <SyncStatusLine
            testID="trips-sync-status-line"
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
          <GlobalNavigationBar active="trips" onSelect={onSelectGlobalNav} />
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
  displayHeading: {
    fontWeight: "600",
    color: colors.textPrimary,
    letterSpacing: -0.3,
  },
  bodyText: {
    color: colors.textPrimary,
  },
  metaText: {
    color: colors.textSecondary,
  },
  primaryActions: {
    gap: spacing.sm,
  },
  listStack: {
    gap: spacing.md,
  },
  tripCard: {
    backgroundColor: colors.surface,
    borderRadius: radii.lg,
    borderWidth: 2,
    overflow: "hidden",
  },
  tripCardIdle: {
    borderColor: colors.line,
  },
  tripCardFocused: {
    borderColor: colors.focusRing,
  },
  tripCardPressed: {
    backgroundColor: colors.surfaceMuted,
  },
  tripCoverBand: {
    backgroundColor: colors.surfaceMuted,
    gap: spacing.xs,
    borderBottomWidth: 1,
    borderBottomColor: colors.line,
  },
  tripCoverTopRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    justifyContent: "space-between",
    gap: spacing.sm,
  },
  coverMeta: {
    color: colors.textSecondary,
    fontWeight: "500",
  },
  tripCardBody: {
    backgroundColor: colors.surface,
  },
  tripTitle: {
    fontWeight: "600",
    color: colors.textPrimary,
  },
  destinationText: {
    color: colors.textSecondary,
  },
});
