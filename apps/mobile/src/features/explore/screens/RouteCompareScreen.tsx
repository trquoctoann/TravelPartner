import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import {
  evaluateCandidateRouteLocally,
  formatSignedMinorDelta,
  humanizeCode,
  safeFormatMinor,
  StatusChip,
} from "@/features/r1_1/shared";
import { mapSyncBadgeToStatus } from "@/features/trips/tripHelpers";
import type { VisibleEntityOverlay } from "@/platform/sync/syncStore";
import {
  ActionButton,
  AdaptiveScreenContainer,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { StateBanner } from "@/shared/ui/StateBanner";
import { SyncStatusBadge } from "@/shared/ui/SyncStatusBadge";
import { colors, spacing } from "@/shared/ui/tokens";

export interface RouteCompareScreenProps {
  readonly tripId: string;
  readonly onFinalized?: () => void;
  readonly onOpenRoute?: (routeId: string) => void;
  readonly onBack?: () => void;
}

export function RouteCompareScreen({
  tripId,
  onFinalized,
  onOpenRoute,
  onBack,
}: RouteCompareScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    sessionPhase,
    trips,
    isOffline,
    localDataRevision,
    mintUuidV4,
    loadTripCandidateRoutes,
    queueR11CommandLocalFirst,
  } = useAppRuntime();

  const trip = trips.find((item) => item.id === tripId) ?? null;
  const tripCurrency = trip?.baseCurrency ?? "USD";

  const [routes, setRoutes] = useState<readonly VisibleEntityOverlay[]>([]);
  const [loading, setLoading] = useState(true);
  const [finalizingId, setFinalizingId] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const hasLoadedRef = React.useRef(false);

  useEffect(() => {
    if (sessionPhase === "CHECKING") {
      return;
    }
    let cancelled = false;
    if (!hasLoadedRef.current) {
      setLoading(true);
    }
    void loadTripCandidateRoutes(tripId)
      .then((items) => {
        if (!cancelled) {
          hasLoadedRef.current = true;
          setRoutes(items);
          setLoading(false);
        }
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          hasLoadedRef.current = true;
          setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [loadTripCandidateRoutes, localDataRevision, sessionPhase, t, tripId]);

  const evaluated = routes.map((route) => ({
    route,
    summary: evaluateCandidateRouteLocally(route.data, tripCurrency),
  }));

  const anchorEntry =
    evaluated.find((item) => item.route.data.is_anchor === true) ?? evaluated[0] ?? null;

  const handleFinalize = async (routeId: string): Promise<void> => {
    setErrorMessage(null);
    setFinalizingId(routeId);
    try {
      const planId = await mintUuidV4();
      const budgetId = await mintUuidV4();
      await queueR11CommandLocalFirst({
        commandType: "trip.finalize_route",
        entityType: "trip",
        entityId: tripId,
        tripId,
        payload: {
          candidate_route_id: routeId,
          plan_id: planId,
          budget_id: budgetId,
        },
      });
      onFinalized?.();
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setFinalizingId(null);
    }
  };

  return (
    <AdaptiveScreenContainer testID="route-compare-screen">
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("explore.compareHeading")}
        </ScalableText>
        <ScalableText style={[styles.subtitle, { fontSize: metrics.subheadingFontSize }]}>
          {t("explore.compareSubtitle")}
        </ScalableText>
      </View>

      {isOffline ? (
        <View style={styles.chipRow}>
          <StatusChip tone="warning" label={t("explore.offlineBadge")} />
        </View>
      ) : null}

      {errorMessage ? (
        <StateBanner
          testID="route-compare-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={errorMessage}
        />
      ) : null}

      {loading ? (
        <SectionCard testID="route-compare-loading-card">
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("common.loading")}
          </ScalableText>
        </SectionCard>
      ) : evaluated.length === 0 ? (
        <SectionCard title={t("explore.compareEmptyTitle")} testID="route-compare-empty-card">
          <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
            {t("explore.compareEmptyBody")}
          </ScalableText>
        </SectionCard>
      ) : (
        evaluated.map(({ route, summary }) => {
          const isAnchor = anchorEntry?.route.id === route.id;
          const title = String(route.data.title ?? "Untitled route");
          const canFinalize =
            summary.validation.is_structurally_valid &&
            summary.validation.is_complete_for_standard_finalize;
          const blockingReasons = [
            ...summary.validation.structural_errors,
            ...summary.validation.completeness_issues,
          ];

          const groupDelta = anchorEntry
            ? summary.rollup.groupTotalMinor - anchorEntry.summary.rollup.groupTotalMinor
            : 0n;
          const perPersonDelta = anchorEntry
            ? summary.rollup.perPersonMinor - anchorEntry.summary.rollup.perPersonMinor
            : 0n;
          const perDayDelta = anchorEntry
            ? summary.rollup.perPersonPerDayMinor - anchorEntry.summary.rollup.perPersonPerDayMinor
            : 0n;

          return (
            <SectionCard
              key={route.id}
              title={title}
              testID={`compare-route-card-${route.id}`}
            >
              <View style={styles.chipRow}>
                {isAnchor ? (
                  <StatusChip
                    testID={`compare-anchor-badge-${route.id}`}
                    tone="info"
                    label={t("explore.anchorBadge")}
                  />
                ) : null}
                <StatusChip
                  testID={`compare-status-badge-${route.id}`}
                  tone={canFinalize ? "success" : "warning"}
                  label={canFinalize ? t("explore.completeBadge") : t("explore.incompleteBadge")}
                />
                <SyncStatusBadge status={mapSyncBadgeToStatus(route.syncBadge)} />
              </View>

              <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
                {`${t("explore.groupTotalLabel")}: ${safeFormatMinor(summary.rollup.groupTotalMinor, tripCurrency)}`}
              </ScalableText>
              <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
                {`${t("explore.perPersonLabel")}: ${safeFormatMinor(summary.rollup.perPersonMinor, tripCurrency)}`}
              </ScalableText>
              <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
                {`${t("explore.perPersonPerDayLabel")}: ${safeFormatMinor(summary.rollup.perPersonPerDayMinor, tripCurrency)}`}
              </ScalableText>

              {isAnchor ? (
                <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                  {t("explore.anchorBaselineNote")}
                </ScalableText>
              ) : (
                <View testID={`compare-deltas-${route.id}`} style={styles.detailBlock}>
                  <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                    {`${t("explore.deltaVsAnchorLabel")} (${t("explore.groupTotalLabel")}): ${formatSignedMinorDelta(groupDelta, tripCurrency)}`}
                  </ScalableText>
                  <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                    {`${t("explore.deltaVsAnchorLabel")} (${t("explore.perPersonLabel")}): ${formatSignedMinorDelta(perPersonDelta, tripCurrency)}`}
                  </ScalableText>
                  <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                    {`${t("explore.deltaVsAnchorLabel")} (${t("explore.perPersonPerDayLabel")}): ${formatSignedMinorDelta(perDayDelta, tripCurrency)}`}
                  </ScalableText>
                </View>
              )}

              {summary.fxDates.length > 0 ? (
                <View style={styles.detailBlock}>
                  <ScalableText style={[styles.sectionLabel, { fontSize: metrics.captionFontSize }]}>
                    {t("explore.fxDatesLabel")}
                  </ScalableText>
                  {summary.fxDates.map((fx) => (
                    <ScalableText
                      key={fx}
                      softBreak
                      style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
                    >
                      {fx}
                    </ScalableText>
                  ))}
                </View>
              ) : null}

              {summary.validation.country_reentry_warnings.length > 0 ? (
                <View testID={`compare-reentry-warnings-${route.id}`} style={styles.detailBlock}>
                  <ScalableText style={[styles.warningText, { fontSize: metrics.captionFontSize }]}>
                    {t("explore.reentryWarningsLabel")}
                  </ScalableText>
                  {summary.validation.country_reentry_warnings.map((w) => (
                    <ScalableText
                      key={w}
                      softBreak
                      style={[styles.warningText, { fontSize: metrics.captionFontSize }]}
                    >
                      {humanizeCode(w)}
                    </ScalableText>
                  ))}
                </View>
              ) : null}

              {!canFinalize ? (
                <StateBanner
                  testID={`compare-finalize-blocked-${route.id}`}
                  tone="warning"
                  title={t("explore.finalizeBlockedTitle")}
                  message={t("explore.finalizeBlockedBody")}
                  metadataLines={blockingReasons.map((reason) => humanizeCode(reason))}
                />
              ) : null}

              <View style={styles.actionsStack}>
                <ActionButton
                  testID={`compare-finalize-button-${route.id}`}
                  label={
                    finalizingId === route.id
                      ? t("explore.finalizing")
                      : t("explore.finalizeButton")
                  }
                  disabled={!canFinalize || finalizingId !== null}
                  loading={finalizingId === route.id}
                  onPress={() => {
                    void handleFinalize(route.id);
                  }}
                />
                {onOpenRoute ? (
                  <ActionButton
                    testID={`compare-edit-route-${route.id}`}
                    variant="secondary"
                    label={t("explore.editRouteButton")}
                    onPress={() => onOpenRoute(route.id)}
                  />
                ) : null}
              </View>
            </SectionCard>
          );
        })
      )}

      {onBack ? (
        <ActionButton
          testID="compare-back-button"
          variant="secondary"
          label={t("common.back")}
          onPress={onBack}
        />
      ) : null}
    </AdaptiveScreenContainer>
  );
}

const styles = StyleSheet.create({
  headerBlock: {
    gap: 6,
  },
  heading: {
    fontWeight: "700",
    color: colors.textPrimary,
  },
  subtitle: {
    color: colors.textSecondary,
  },
  chipRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: spacing.sm,
  },
  detailBlock: {
    gap: spacing.xs,
  },
  sectionLabel: {
    fontWeight: "700",
    color: colors.textSecondary,
  },
  bodyText: {
    color: colors.textPrimary,
  },
  metaText: {
    color: colors.textSecondary,
  },
  warningText: {
    color: colors.warningText,
  },
  actionsStack: {
    gap: spacing.sm,
  },
});
