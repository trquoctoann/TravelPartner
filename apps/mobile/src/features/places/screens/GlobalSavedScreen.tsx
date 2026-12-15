import React from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import { formatTripPhaseLabel } from "@/features/trips/tripHelpers";
import {
  ActionButton,
  ActionRow,
  AdaptiveScreenContainer,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { GlobalNavigationBar, type GlobalNavDestination } from "@/shared/ui/NavigationBar";
import { StateBanner } from "@/shared/ui/StateBanner";
import { SyncStatusLine } from "@/shared/ui/SyncStatusLine";
import { WayfoldBrandHeader } from "@/shared/ui/WayfoldBrandHeader";
import { colors, spacing, typography } from "@/shared/ui/tokens";

export interface GlobalSavedScreenProps {
  readonly onOpenTripPlaces?: (tripId: string) => void;
  readonly onOpenTrips?: () => void;
  readonly onCreateTrip?: () => void;
  readonly onOpenSyncDetails?: () => void;
  readonly onSelectGlobalNav?: (destination: GlobalNavDestination) => void;
}

/**
 * Global Saved screen (`/saved`).
 *
 * Truthfully explains that a separate cross-trip personal Saved collection authority does not
 * exist yet in this release, and provides a direct choose-trip -> trip-Places continuation
 * without inventing a fake empty personal collection.
 */
export function GlobalSavedScreen({
  onOpenTripPlaces,
  onOpenTrips,
  onCreateTrip,
  onOpenSyncDetails,
  onSelectGlobalNav,
}: GlobalSavedScreenProps): React.JSX.Element {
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

  const totalPendingCount = trips.reduce((acc, item) => acc + item.pendingCount, 0);
  const failedCount = trips.filter((item) => item.syncBadge === "Sync failed").length;

  return (
    <AdaptiveScreenContainer testID="global-saved-screen">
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
            {t("b51.savedHeadline")}
          </ScalableText>
          <ScalableText style={[styles.subtitle, { fontSize: metrics.captionFontSize }]}>
            {t("b51.savedSubtitle")}
          </ScalableText>
        </View>

        <StateBanner
          testID="global-saved-unavailable-banner"
          tone="info"
          title="Saved places live inside each trip"
          message="A standalone cross-trip Saved collection is not available in this release. Choose a trip below to open and manage its offline Places wishlist."
        />

        {trips.length > 0 ? (
          <SectionCard
            title="Choose a trip to open its Places"
            testID="global-saved-trips-card"
          >
            {trips.map((trip, index) => (
              <ActionRow
                key={trip.id}
                testID={`saved-open-trip-places-${trip.id}`}
                title={trip.title}
                subtitle={`${trip.destinationSummary} · ${formatTripPhaseLabel(trip.status)}`}
                trailingText="Places"
                hideDivider={index === trips.length - 1}
                onPress={() => onOpenTripPlaces?.(trip.id)}
              />
            ))}
          </SectionCard>
        ) : (
          <SectionCard
            title="Start with a Solo Trip"
            surface="soft"
            testID="global-saved-no-trips-card"
          >
            <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
              Create a Solo Trip first so saved places can attach to its offline wishlist.
            </ScalableText>
            <View style={styles.actionsBlock}>
              {onCreateTrip ? (
                <ActionButton
                  testID="global-saved-create-trip-button"
                  label={t("trips.createButton")}
                  onPress={onCreateTrip}
                />
              ) : null}
              {onOpenTrips ? (
                <ActionButton
                  testID="global-saved-open-trips-button"
                  variant="secondary"
                  label="Go to Trips"
                  onPress={onOpenTrips}
                />
              ) : null}
            </View>
          </SectionCard>
        )}
      </View>

      <View style={styles.footerBlock}>
        {onOpenSyncDetails ? (
          <SyncStatusLine
            testID="global-saved-sync-status-line"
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
          <GlobalNavigationBar active="saved" onSelect={onSelectGlobalNav} />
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
  bodyText: {
    color: colors.textPrimary,
  },
  actionsBlock: {
    gap: spacing.sm,
    marginTop: spacing.xs,
  },
});
