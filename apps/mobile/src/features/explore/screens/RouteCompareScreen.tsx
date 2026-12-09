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
import {
  type OfflineRefinalizeDisplacedHardItem,
  type OfflineRefinalizeImpactPreview,
  previewOfflineRefinalizePlanWire,
} from "@/platform/sync/offlineStructure";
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
    loadTripPlan,
    queueR11CommandLocalFirst,
  } = useAppRuntime();

  const trip = trips.find((item) => item.id === tripId) ?? null;
  const tripCurrency = trip?.baseCurrency ?? "USD";
  const isTripExploring = trip?.status === "EXPLORING";
  const isReadOnlyNonExploring = trip !== null && !isTripExploring;

  const [routes, setRoutes] = useState<readonly VisibleEntityOverlay[]>([]);
  const [existingPlan, setExistingPlan] = useState<VisibleEntityOverlay | null>(null);
  const [hardBookingChoices, setHardBookingChoices] = useState<
    Record<string, Record<string, "KEEP_IN_NEEDS_REVIEW" | "CANCEL_OPERATION">>
  >({});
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
    void Promise.all([loadTripCandidateRoutes(tripId), loadTripPlan(tripId)])
      .then(([items, plan]) => {
        if (!cancelled) {
          hasLoadedRef.current = true;
          setRoutes(items);
          setExistingPlan(plan);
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
  }, [loadTripCandidateRoutes, loadTripPlan, localDataRevision, sessionPhase, t, tripId]);

  const evaluated = routes.map((route) => {
    const summary = evaluateCandidateRouteLocally(route.data, tripCurrency);
    let refinalizePreview: OfflineRefinalizeImpactPreview | null = null;
    if (existingPlan && summary.validation.is_structurally_valid) {
      try {
        refinalizePreview = previewOfflineRefinalizePlanWire({
          routeWire: route.data,
          tripCurrency,
          existingPlanWire: existingPlan.data,
        });
      } catch {
        refinalizePreview = null;
      }
    }
    return {
      route,
      summary,
      refinalizePreview,
    };
  });

  const anchorEntry =
    evaluated.find((item) => item.route.data.is_anchor === true) ?? evaluated[0] ?? null;

  const setHardBookingChoice = (
    routeId: string,
    itemId: string,
    action: "KEEP_IN_NEEDS_REVIEW" | "CANCEL_OPERATION"
  ): void => {
    setHardBookingChoices((prev) => ({
      ...prev,
      [routeId]: {
        ...(prev[routeId] ?? {}),
        [itemId]: action,
      },
    }));
  };

  const handleFinalize = async (
    routeId: string,
    displacedHardBookings: readonly OfflineRefinalizeDisplacedHardItem[]
  ): Promise<void> => {
    setErrorMessage(null);
    if (!isTripExploring) {
      setErrorMessage(
        t("explore.nonExploringBody", { status: humanizeCode(trip?.status ?? "PLANNING") })
      );
      return;
    }
    const routeChoices = hardBookingChoices[routeId] ?? {};
    if (displacedHardBookings.length > 0) {
      const hasCancelled = displacedHardBookings.some(
        (hb) => routeChoices[hb.id] === "CANCEL_OPERATION"
      );
      if (hasCancelled) {
        setErrorMessage(t("explore.refinalizeDecisionsCancelledNote"));
        return;
      }
      const hasUndecided = displacedHardBookings.some(
        (hb) => routeChoices[hb.id] !== "KEEP_IN_NEEDS_REVIEW"
      );
      if (hasUndecided) {
        setErrorMessage(t("explore.refinalizeDecisionsPendingNote"));
        return;
      }
    }
    const hardBookingActions = displacedHardBookings
      .map((hb) => [hb.id, "KEEP_IN_NEEDS_REVIEW"] as const)
      .sort((a, b) => a[0].localeCompare(b[0]));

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
          ...(hardBookingActions.length > 0
            ? {
                decisions: {
                  hard_booking_actions: hardBookingActions.map(([id, act]) => [id, act]),
                },
              }
            : {}),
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

      {isReadOnlyNonExploring ? (
        <StateBanner
          testID="route-compare-non-exploring-banner"
          tone="info"
          title={t("explore.nonExploringTitle")}
          message={t("explore.nonExploringBody", { status: humanizeCode(trip.status) })}
        />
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
        evaluated.map(({ route, summary, refinalizePreview }) => {
          const isAnchor = anchorEntry?.route.id === route.id;
          const title = String(route.data.title ?? "Untitled route");
          const isExactRestore = refinalizePreview?.isExactRestore === true;
          const canFinalize =
            summary.validation.is_structurally_valid &&
            (summary.validation.is_complete_for_standard_finalize || isExactRestore);
          const blockingReasons = [
            ...summary.validation.structural_errors,
            ...(isExactRestore ? [] : summary.validation.completeness_issues),
          ];
          const displacedHardBookings = refinalizePreview?.displacedHardBookings ?? [];
          const routeChoices = hardBookingChoices[route.id] ?? {};
          const hasCancelledHardBooking = displacedHardBookings.some(
            (hb) => routeChoices[hb.id] === "CANCEL_OPERATION"
          );
          const hasPendingHardBookingDecisions = displacedHardBookings.some(
            (hb) => routeChoices[hb.id] !== "KEEP_IN_NEEDS_REVIEW"
          );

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

              {displacedHardBookings.length > 0 ? (
                <View
                  testID={`compare-refinalize-hb-card-${route.id}`}
                  style={styles.hardBookingBlock}
                >
                  <StateBanner
                    tone="warning"
                    title={t("explore.refinalizeHardBookingsTitle")}
                    message={t("explore.refinalizeHardBookingsBody")}
                  />
                  {displacedHardBookings.map((hb) => {
                    const selected = routeChoices[hb.id];
                    return (
                      <View
                        key={hb.id}
                        testID={`compare-hb-row-${route.id}-${hb.id}`}
                        style={styles.hardBookingRow}
                      >
                        <ScalableText
                          softBreak
                          style={[styles.sectionLabel, { fontSize: metrics.bodyFontSize }]}
                        >
                          {hb.title}
                        </ScalableText>
                        <ScalableText
                          softBreak
                          style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
                        >
                          {`${humanizeCode(hb.targetKind)}: ${hb.targetId}`}
                        </ScalableText>
                        <View style={styles.actionsStack}>
                          <ActionButton
                            testID={`compare-hb-action-${route.id}-${hb.id}-KEEP_IN_NEEDS_REVIEW`}
                            variant={selected === "KEEP_IN_NEEDS_REVIEW" ? "primary" : "secondary"}
                            label={t("explore.refinalizeMoveToNeedsReview")}
                            onPress={() =>
                              setHardBookingChoice(route.id, hb.id, "KEEP_IN_NEEDS_REVIEW")
                            }
                          />
                          <ActionButton
                            testID={`compare-hb-action-${route.id}-${hb.id}-CANCEL_OPERATION`}
                            variant={selected === "CANCEL_OPERATION" ? "danger" : "secondary"}
                            label={t("explore.refinalizeCancelOperation")}
                            onPress={() =>
                              setHardBookingChoice(route.id, hb.id, "CANCEL_OPERATION")
                            }
                          />
                        </View>
                      </View>
                    );
                  })}
                  {hasPendingHardBookingDecisions ? (
                    <ScalableText
                      softBreak
                      testID={`compare-hb-status-${route.id}`}
                      style={[styles.warningText, { fontSize: metrics.captionFontSize }]}
                    >
                      {hasCancelledHardBooking
                        ? t("explore.refinalizeDecisionsCancelledNote")
                        : t("explore.refinalizeDecisionsPendingNote")}
                    </ScalableText>
                  ) : null}
                </View>
              ) : null}

              <View style={styles.actionsStack}>
                <ActionButton
                  testID={`compare-finalize-button-${route.id}`}
                  label={
                    finalizingId === route.id
                      ? t("explore.finalizing")
                      : t("explore.finalizeButton")
                  }
                  disabled={
                    !isTripExploring ||
                    !canFinalize ||
                    hasPendingHardBookingDecisions ||
                    finalizingId !== null
                  }
                  loading={finalizingId === route.id}
                  onPress={() => {
                    void handleFinalize(route.id, displacedHardBookings);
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
  hardBookingBlock: {
    gap: spacing.sm,
  },
  hardBookingRow: {
    gap: spacing.xs,
    paddingTop: spacing.xs,
    borderTopWidth: 1,
    borderTopColor: colors.border,
  },
});
