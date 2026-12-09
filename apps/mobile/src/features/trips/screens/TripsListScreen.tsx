import React from "react";
import { Pressable, StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import {
  ActionButton,
  AdaptiveScreenContainer,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { StateBanner } from "@/shared/ui/StateBanner";
import { SyncStatusBadge } from "@/shared/ui/SyncStatusBadge";
import { colors, radii } from "@/shared/ui/tokens";
import { mapSyncBadgeToStatus } from "../tripHelpers";

export interface TripsListScreenProps {
  readonly onCreateTrip?: () => void;
  readonly onOpenTrip?: (tripId: string) => void;
  readonly onOpenConflict?: (operationId: string) => void;
  readonly onOpenAccountSessions?: () => void;
  readonly onOpenDiagnostics?: () => void;
  readonly onOpenSignIn?: () => void;
}

/**
 * Local-first Solo Trips list screen (plan v1.5 §5.5).
 * Renders Trips strictly from local SQLCipher `SyncStore` state — zero dual server state.
 */
export function TripsListScreen({
  onCreateTrip,
  onOpenTrip,
  onOpenConflict,
  onOpenAccountSessions,
  onOpenDiagnostics,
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

  return (
    <AdaptiveScreenContainer testID="trips-list-screen">
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("trips.heading")}
        </ScalableText>
        <ScalableText
          softBreak
          testID="trips-last-synced"
          style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
        >
          {`${t("sync.lastSyncedLabel")}: ${lastSyncedAt ?? t("sync.neverSynced")}`}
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
          loading={isSyncing}
          disabled={isSyncing}
          onPress={() => {
            void syncNow({ force: true, trigger: "manual" });
          }}
        />
      </View>

      {trips.length === 0 ? (
        <SectionCard title={t("trips.emptyTitle")} testID="trips-empty-card">
          <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
            {t("trips.emptyBody")}
          </ScalableText>
        </SectionCard>
      ) : (
        <View style={styles.listStack} testID="trips-list-items">
          {trips.map((trip) => (
            <Pressable
              key={trip.id}
              testID={`trip-card-${trip.id}`}
              accessibilityRole="button"
              accessibilityLabel={`${trip.title}, ${trip.destinationSummary}, ${trip.syncBadge}`}
              onPress={() => onOpenTrip?.(trip.id)}
              style={({ pressed }) => [
                styles.tripCard,
                {
                  padding: metrics.cardPadding,
                  borderWidth: metrics.cardBorderWidth,
                  gap: metrics.fieldGap,
                },
                pressed ? styles.tripCardPressed : null,
              ]}
            >
              <ScalableText style={[styles.tripTitle, { fontSize: metrics.cardTitleFontSize }]}>
                {trip.title}
              </ScalableText>
              <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
                {trip.destinationSummary}
              </ScalableText>
              <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                {`${t("trips.modeSoloLabel")} • ${trip.baseCurrency} • ${t("trips.travelersMetaLabel")}: ${trip.expectedTravelers} • ${trip.status}`}
              </ScalableText>
              <SyncStatusBadge
                testID={`trip-badge-${trip.id}`}
                status={mapSyncBadgeToStatus(trip.syncBadge)}
              />
            </Pressable>
          ))}
        </View>
      )}

      <View style={styles.secondaryActions}>
        {onOpenAccountSessions ? (
          <ActionButton
            testID="trips-account-button"
            variant="secondary"
            label={t("trips.accountButton")}
            onPress={onOpenAccountSessions}
          />
        ) : null}
        {onOpenDiagnostics ? (
          <ActionButton
            testID="trips-diagnostics-button"
            variant="secondary"
            label={t("trips.diagnosticsButton")}
            onPress={onOpenDiagnostics}
          />
        ) : null}
      </View>
    </AdaptiveScreenContainer>
  );
}

const styles = StyleSheet.create({
  headerBlock: {
    gap: 4,
  },
  heading: {
    fontWeight: "700",
    color: colors.textPrimary,
  },
  bodyText: {
    color: colors.textPrimary,
  },
  metaText: {
    color: colors.textSecondary,
  },
  primaryActions: {
    gap: 10,
  },
  secondaryActions: {
    gap: 10,
  },
  listStack: {
    gap: 12,
  },
  tripCard: {
    backgroundColor: colors.surface,
    borderColor: colors.border,
    borderRadius: radii.md,
  },
  tripCardPressed: {
    opacity: 0.85,
  },
  tripTitle: {
    fontWeight: "700",
    color: colors.textPrimary,
  },
});
