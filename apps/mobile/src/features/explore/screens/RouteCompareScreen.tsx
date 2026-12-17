import { withDraftAction } from "@/shared/ui/draftCheckpoint";
import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { comparisonAmount } from "../comparisonPresentation";
import { RoutePairPicker, useRoutePair } from "../RoutePairPicker";
import { PlanningFooter } from "@/features/plan/planningContext";
import { readAccountDraft, writeAccountDraft } from "@/shared/ui/accountDraftStore";
import { useAppRuntime } from "@/bootstrap/providers";
import {
  evaluateCandidateRouteLocally,
  formatSignedMinorDelta,
  humanizeCode,
  safeFormatMinor,
  StatusChip,
} from "@/features/r1_1/shared";
import { formatBoundaryPoint, mapSyncBadgeToStatus } from "@/features/trips/tripHelpers";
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
          setHardBookingChoices({});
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

  const {pair,setPair,accountId} = useRoutePair(tripId,routes,!loading);
  const finalizingRef = React.useRef(false);
  const activeRef = React.useRef({tripId,accountId,sessionPhase});
  activeRef.current={tripId,accountId,sessionPhase};
  const sourceCandidateId=existingPlan?.data.source_candidate_route_id;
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
    evaluated.find((item) => item.route.data.is_anchor === true) ?? null;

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

  const handleFinalize = withDraftAction(async (
    routeId: string,
    displacedHardBookings: readonly OfflineRefinalizeDisplacedHardItem[]
  ): Promise<void> => {
    if (finalizingRef.current) return;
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

    finalizingRef.current=true;
    setFinalizingId(routeId);
    try {
      const planId = await mintUuidV4();
      const budgetId = await mintUuidV4();
      await queueR11CommandLocalFirst({
        commandType: "trip.finalize_route",
        entityType: "trip",
        entityId: tripId,
        tripId,
        expectedRouteSelection: { candidateId:routeId, candidateData:routes.find(r=>r.id===routeId)!.data, planData:existingPlan?.data ?? null },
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
      if (activeRef.current.tripId===tripId && activeRef.current.accountId===accountId && activeRef.current.sessionPhase==="AUTHENTICATED") onFinalized?.();
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      finalizingRef.current=false;
      setFinalizingId(null);
    }
  });

  if(!trip) return <AdaptiveScreenContainer testID="route-trip-unavailable"><ScalableText>This trip is unavailable or access was removed.</ScalableText>{onBack && <ActionButton label="Back" onPress={onBack}/>}</AdaptiveScreenContainer>;

  return (
    <AdaptiveScreenContainer testID="route-compare-screen"
      contentOffset={{x:0,y:readAccountDraft<number>(accountId,`compare-scroll:${tripId}`) ?? 0}}
      onScroll={e => writeAccountDraft(accountId,`compare-scroll:${tripId}`,e.nativeEvent.contentOffset.y)} scrollEventThrottle={100}>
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

      {!loading && <>
        <RoutePairPicker routes={routes} pair={pair} onChange={next=>{setPair(next);setHardBookingChoices({});}} />
        {pair.length !== 2 && <ScalableText>Choose two distinct ideas for a comparison. You can still review an available idea below.</ScalableText>}
        {pair.some(id=>!routes.some(r=>r.id===id)) && <ScalableText>A comparison idea is unavailable. Choose its replacement explicitly.</ScalableText>}
        {pair.length===2 && pair.every(id=>routes.some(r=>r.id===id)) && <SectionCard title="Which journey fits?" testID="aligned-comparison">
          {[
            ["Duration",(r: VisibleEntityOverlay)=>`${r.data.total_days ?? "Unknown"} days`],
            ["Ordered visits",(r: VisibleEntityOverlay)=>(Array.isArray(r.data.main_stops)?r.data.main_stops:[]).map((v:Record<string,unknown>)=>`${v.city_code} (${v.nights} nights)`).join(" → ") || "Unknown"],
            ["Travelers",(r: VisibleEntityOverlay)=>String(r.data.expected_travelers ?? "Unknown")],
            ["Starts / ends",(r: VisibleEntityOverlay)=>`${formatBoundaryPoint(r.data.start_boundary)} → ${formatBoundaryPoint(r.data.end_boundary)}`],
            ...(["Group total","Per person","Per person / day","Inter-city travel","Visa / documents"] as const).map((label,i)=>[label,(r: VisibleEntityOverlay)=>{const e=evaluated.find(e=>e.route.id===r.id)!;const values=[e.summary.rollup.groupTotalMinor,e.summary.rollup.perPersonMinor,e.summary.rollup.perPersonPerDayMinor,e.summary.rollup.internalTransitTotalMinor,e.summary.rollup.countryVisaTotalMinor];return comparisonAmount(values[i]!,tripCurrency,e.summary.validation.is_complete_for_standard_finalize);}]),
            ["Estimate coverage",(r: VisibleEntityOverlay)=>evaluated.find(e=>e.route.id===r.id)?.summary.validation.is_complete_for_standard_finalize?"Complete":"Incomplete · Unknown components remain unknown"],
            ["Provenance",(r: VisibleEntityOverlay)=>{const e=evaluated.find(e=>e.route.id===r.id)!;return e.summary.fxDates.join(" · ") || "No FX snapshot supplied · See idea cost sources";}],
          ].map(([label,format])=><View key={String(label)} testID={`comparison-row-${label}`} style={styles.detailBlock}>
            <ScalableText accessibilityRole="header">{String(label)}</ScalableText>
            <View style={{flexDirection:metrics.isLargeFont ? "column" : "row",gap:12}}>{pair.map(id=>{const r=routes.find(r=>r.id===id)!;return <View key={id} style={{flex:1,minWidth:0}}><ScalableText>{`${r.data.title}: ${(format as (r:VisibleEntityOverlay)=>string)(r)}`}</ScalableText></View>;})}</View>
          </View>)}
          {(()=>{const [a,b]=pair.map(id=>routes.find(r=>r.id===id)!);const ad=a?.data.total_days,bd=b?.data.total_days;return typeof ad==="number"&&typeof bd==="number"&&ad!==bd?<ScalableText>{`${ad<bd?a?.data.title:b?.data.title} is ${Math.abs(ad-bd)} day(s) shorter. Duration alone is not a suitability recommendation.`}</ScalableText>:null;})()}
        </SectionCard>}
      </>}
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
        evaluated.filter(e=>pair.includes(e.route.id)).map(({ route, summary, refinalizePreview }) => {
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
                {sourceCandidateId === route.id && <StatusChip label="Current route"/>}
                <StatusChip label="In comparison"/>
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
                {`${t("explore.groupTotalLabel")}: ${comparisonAmount(summary.rollup.groupTotalMinor, tripCurrency, summary.validation.is_complete_for_standard_finalize)}`}
              </ScalableText>
              <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
                {`${t("explore.perPersonLabel")}: ${comparisonAmount(summary.rollup.perPersonMinor, tripCurrency, summary.validation.is_complete_for_standard_finalize)}`}
              </ScalableText>
              <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
                {`${t("explore.perPersonPerDayLabel")}: ${comparisonAmount(summary.rollup.perPersonPerDayMinor, tripCurrency, summary.validation.is_complete_for_standard_finalize)}`}
              </ScalableText>

              {isAnchor ? (
                <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                  {t("explore.anchorBaselineNote")}
                </ScalableText>
              ) : anchorEntry && summary.validation.is_complete_for_standard_finalize && anchorEntry.summary.validation.is_complete_for_standard_finalize ? (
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
              ) : <ScalableText>Anchor comparison unavailable or incomplete.</ScalableText>}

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

              <View style={styles.detailBlock} testID={`compare-consequences-${route.id}`}>
                <ScalableText>{`${isExactRestore ? "Resume the same plan without duplication." : existingPlan ? "Replace the current route projection. Existing records are retained; affected records require decisions above." : "Create relative route structure and empty days. Dates, places, hotels and bookings are not added."} Duration: ${route.data.total_days} days. Travelers: ${route.data.expected_travelers}.`}</ScalableText>
                <ScalableText>{existingPlan ? "Original budget remains unchanged." : "A complete estimate can establish the original budget under the existing confirmation rules."}</ScalableText>
              </View>
              <View style={styles.actionsStack}>
                <ActionButton
                  testID={`compare-finalize-button-${route.id}`}
                  label={
                    finalizingId === route.id
                      ? t("explore.finalizing")
                      : "Use this route"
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
      <PlanningFooter tripId={tripId} active="plan"/>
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
