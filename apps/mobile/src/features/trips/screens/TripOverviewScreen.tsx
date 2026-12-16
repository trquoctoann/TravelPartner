import React, { useEffect, useRef, useState } from "react";
import { Pressable, StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import { StatusChip } from "@/features/r1_1/shared";
import {
  normalizeTripBudgetWire,
  normalizeTripPlanWire,
  type NormalizedTripPlanWire,
} from "@/features/r1_1/wireNormalizers";
import type { VisibleEntityOverlay } from "@/platform/sync/syncStore";
import {
  type OfflineEffectiveTripStateResult,
  ScopeAccessRevokedError,
  StaleTripBasisError,
} from "@/platform/time/trustedClock";
import {
  ActionButton,
  ActionRow,
  AdaptiveScreenContainer,
  ScalableText,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { useHardwareFocus } from "@/shared/ui/hardwareFocus";
import { TripNavigationBar, type TripNavDestination } from "@/shared/ui/NavigationBar";
import { StateBanner } from "@/shared/ui/StateBanner";
import { SyncStatusBadge } from "@/shared/ui/SyncStatusBadge";
import { SyncStatusLine } from "@/shared/ui/SyncStatusLine";
import { colors, geometry, radii, spacing, typography } from "@/shared/ui/tokens";
import {
  extractCandidateRoutePath,
  formatBoundaryPoint,
  formatClockTrustNote,
  formatGroupedMinor,
  formatTravelerCount,
  formatTripDateSpan,
  formatTripPhaseLabel,
  mapSyncBadgeToStatus,
  resolveOverviewPrimaryAction,
  tripPhaseChipTone,
} from "../tripHelpers";

export interface TripOverviewScreenProps {
  readonly tripId: string;
  readonly onBack?: () => void;
  readonly onOpenDetails?: () => void;
  readonly onOpenExplore?: () => void;
  readonly onOpenPlan?: () => void;
  readonly onOpenPlaces?: () => void;
  readonly onOpenToday?: () => void;
  readonly onOpenMoney?: () => void;
  readonly onOpenMore?: () => void;
  readonly onOpenReview?: () => void;
  readonly onOpenLifecycle?: () => void;
  readonly onOpenSyncDetails?: () => void;
  readonly onOpenConflict?: (operationId: string) => void;
  readonly onSelectTripNav?: (destination: TripNavDestination) => void;
}

interface LoadedOverviewState {
  readonly tripId: string;
  readonly loading: boolean;
  readonly error: string | null;
  readonly accessRevoked: boolean;
  readonly plan: VisibleEntityOverlay | null;
  readonly candidateRoutes: readonly VisibleEntityOverlay[];
  readonly budget: VisibleEntityOverlay | null;
  readonly effectiveState: OfflineEffectiveTripStateResult | null;
  readonly openNeedsReviewCount: number;
  readonly scheduledItemCount: number;
  readonly needsReviewAvailabilityKnown: boolean;
}

function createEmptyOverviewState(tripId: string, loading: boolean): LoadedOverviewState {
  return {
    tripId,
    loading,
    error: null,
    accessRevoked: false,
    plan: null,
    candidateRoutes: [],
    budget: null,
    effectiveState: null,
    openNeedsReviewCount: 0,
    scheduledItemCount: 0,
    needsReviewAvailabilityKnown: false,
  };
}

function countOpenNeedsReview(
  normalizedPlan: NormalizedTripPlanWire | null,
  scheduleItems: readonly VisibleEntityOverlay[] | null
): number {
  const seenKeys = new Set<string>();
  if (normalizedPlan) {
    for (const entry of normalizedPlan.openNeedsReview) {
      seenKeys.add(entry.sourceId || entry.entryKey);
    }
  }
  if (scheduleItems) {
    for (const item of scheduleItems) {
      const planStatus = String(item.data.plan_status ?? item.data.status ?? "").toUpperCase();
      if (planStatus === "NEEDS_REVIEW") {
        const key = String(item.data.item_key ?? item.id);
        seenKeys.add(key);
      }
    }
  }
  return seenKeys.size;
}

function readPlanDurationSummary(normalizedPlan: NormalizedTripPlanWire | null): string {
  if (!normalizedPlan) {
    return "Not set yet";
  }
  const totalDays =
    normalizedPlan.totalDays > 0
      ? normalizedPlan.totalDays
      : normalizedPlan.legs.reduce((maxDay, leg) => Math.max(maxDay, leg.endDay), 0);
  if (totalDays <= 0) {
    return "Not set yet";
  }
  const nights = Math.max(0, totalDays - 1);
  return `${totalDays} ${totalDays === 1 ? "day" : "days"} · ${nights} ${nights === 1 ? "night" : "nights"}`;
}

function readBoundaryTimezone(boundaryObj: unknown): string | null {
  if (!boundaryObj || typeof boundaryObj !== "object") {
    return null;
  }
  const tz = (boundaryObj as Record<string, unknown>).timezone;
  return typeof tz === "string" && tz.trim().length > 0 ? tz.trim() : null;
}

function resolveBoundaryLabel(
  boundaryObj: unknown,
  normalizedPlan: NormalizedTripPlanWire | null,
  kind: "START" | "END",
  fallbackTimezone?: string | null
): string {
  const direct = formatBoundaryPoint(boundaryObj, null);
  if (direct !== "Not set") {
    return direct;
  }
  const bt = normalizedPlan?.boundaryTransits.find(
    (entry) => entry.boundaryKind.toUpperCase() === kind
  );
  if (bt) {
    const code = kind === "START" ? bt.fromLocationCode : bt.toLocationCode;
    if (code.trim().length > 0) {
      return code.trim();
    }
  }
  return formatBoundaryPoint(null, fallbackTimezone);
}

function readBudgetSummary(
  budget: VisibleEntityOverlay | null,
  tripCurrency: string
): {
  readonly baselineText: string;
  readonly forecastText: string;
  readonly completenessText: string | null;
} {
  if (!budget) {
    return {
      baselineText: "Not set",
      forecastText: "No plan budget yet",
      completenessText: null,
    };
  }
  const currency =
    typeof budget.data.currency === "string" && budget.data.currency.trim().length === 3
      ? budget.data.currency.trim().toUpperCase()
      : tripCurrency;
  const normalized = normalizeTripBudgetWire(budget.data, currency);
  const baselineText =
    normalized.baselineStatus === "SET" && normalized.initialTargetBudgetMinorStr !== null
      ? formatGroupedMinor(normalized.initialTargetBudgetMinorStr, currency)
      : "Not set";

  let forecastMinorStr: string | null = normalized.authoritativeForecastMinorStr;
  if (forecastMinorStr === null && normalized.estimates.length > 0) {
    let sum = 0n;
    for (const est of normalized.estimates) {
      if (est.isActive && !est.includedInMainTicket) {
        try {
          sum += BigInt(est.convertedTripMinorStr);
        } catch {
          // Skip unparseable item without coercing through Number
        }
      }
    }
    forecastMinorStr = sum.toString();
  }

  const isIncomplete =
    Boolean(budget.data.is_incomplete) ||
    String(
      budget.data.forecast_completeness ?? budget.data.completeness_status ?? ""
    ).toUpperCase() === "INCOMPLETE" ||
    forecastMinorStr === null;

  const forecastText =
    forecastMinorStr !== null
      ? formatGroupedMinor(forecastMinorStr, currency)
      : "Unknown / incomplete";

  const completenessText = isIncomplete
    ? "Forecast is incomplete — some route or transit costs are still unknown."
    : null;

  return { baselineText, forecastText, completenessText };
}

/**
 * Monochrome Journeys revision 3 Trip Overview screen (`/trips/[tripId]`).
 *
 * Preserves the approved DUX-01 / DUX-03 / DUX-04 normal-screen hierarchy:
 * 1. Header / phase & boundary-local date summary
 * 2. Neutral destination cover fallback (no synthetic photography)
 * 3. Trip facts (duration, dates, travelers & currency, starts in, ends in)
 * 4. Current route (strictly resolved from `plan.data.source_candidate_route_id`)
 * 5. Compact forecast / original-budget summary + distinct Needs Review & Sync Conflict counts
 * 6. Conditional notices (errors, Needs Review, sync conflicts)
 * 7. Primary continuation CTA (zero lifecycle writes; ARCHIVED never says "Resume travel")
 * 8. Secondary route / navigation links (Route ideas, Today read-only, Trip details)
 * 9. Quiet `SyncStatusLine` + `TripNavigationBar`
 */
export function TripOverviewScreen({
  tripId,
  onBack,
  onOpenDetails,
  onOpenExplore,
  onOpenPlan,
  onOpenPlaces,
  onOpenToday,
  onOpenMoney,
  onOpenMore,
  onOpenReview,
  onOpenLifecycle,
  onOpenSyncDetails,
  onOpenConflict,
  onSelectTripNav,
}: TripOverviewScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const budgetStripRef = useRef<View>(null);
  const budgetFocus = useHardwareFocus(budgetStripRef, !onOpenMoney);

  const {
    sessionPhase,
    accountProfile,
    isOffline,
    authSyncState,
    protocolState,
    trips,
    conflicts,
    lastSyncedAt,
    isSyncing,
    localDataRevision,
    loadTripPlan,
    loadTripCandidateRoutes,
    loadTripBudget,
    loadTripScheduleItems,
    evaluateTripEffectiveStateLocalFirst,
  } = useAppRuntime();

  const accountId = accountProfile?.accountId ?? null;
  const trip = trips.find((item) => item.id === tripId) ?? null;
  const tripScope = trip?.scopeId ?? null;
  const tripConflicts = conflicts.filter(
    (c) => c.entityId === tripId || (tripScope !== null && c.scopeId === tripScope)
  );
  const firstConflict = tripConflicts[0] ?? null;

  const [loaded, setLoaded] = useState<LoadedOverviewState>(() =>
    createEmptyOverviewState(tripId, Boolean(trip))
  );
  const loadSeqRef = useRef(0);
  const activeKeyRef = useRef({
    tripId,
    accountId,
    sessionPhase,
  });
  activeKeyRef.current = { tripId, accountId, sessionPhase };

  useEffect(() => {
    loadSeqRef.current += 1;
    const seq = loadSeqRef.current;

    if (!trip || sessionPhase !== "AUTHENTICATED" || !accountId) {
      setLoaded(createEmptyOverviewState(tripId, false));
      return;
    }

    // Reset immediately when switching trips so slow trip A results can never show under trip B.
    setLoaded((prev) =>
      prev.tripId === tripId
        ? { ...prev, loading: true, error: null, accessRevoked: false }
        : createEmptyOverviewState(tripId, true)
    );

    let cancelled = false;
    const isStillCurrent = (): boolean =>
      !cancelled &&
      loadSeqRef.current === seq &&
      activeKeyRef.current.tripId === tripId &&
      activeKeyRef.current.accountId === accountId &&
      activeKeyRef.current.sessionPhase === "AUTHENTICATED";

    const runLoad = async (): Promise<void> => {
      try {
        const [plan, candidateRoutes, budget, scheduleResult, effectiveState] = await Promise.all([
          loadTripPlan(tripId),
          loadTripCandidateRoutes(tripId),
          loadTripBudget(tripId),
          loadTripScheduleItems(tripId),
          evaluateTripEffectiveStateLocalFirst(tripId),
        ]);
        if (!isStillCurrent()) {
          return;
        }
        const scheduleItems = scheduleResult.availability === "READY" ? scheduleResult.data : null;
        const normalizedPlan = plan
          ? normalizeTripPlanWire(plan.data, {
              startAtUtc: trip.startAtUtc,
              endAtUtc: trip.endAtUtc,
              startTimezone: trip.startTimezone,
            })
          : null;
        const openNeedsReviewCount = countOpenNeedsReview(normalizedPlan, scheduleItems);
        setLoaded({
          tripId,
          loading: false,
          error: null,
          accessRevoked: false,
          plan,
          candidateRoutes,
          budget,
          effectiveState,
          openNeedsReviewCount,
          scheduledItemCount: scheduleItems ? scheduleItems.length : 0,
          needsReviewAvailabilityKnown:
            Boolean(plan) || scheduleResult.availability === "READY",
        });
      } catch (error) {
        if (!isStillCurrent()) {
          return;
        }
        if (error instanceof ScopeAccessRevokedError) {
          setLoaded({
            ...createEmptyOverviewState(tripId, false),
            accessRevoked: true,
            error: "Access to this trip was revoked on this device.",
          });
          return;
        }
        if (error instanceof StaleTripBasisError) {
          setLoaded((prev) => ({
            ...prev,
            loading: false,
            error: "Trip data updated while loading. Refresh or reopen to see the latest summary.",
          }));
          return;
        }
        setLoaded((prev) => ({
          ...prev,
          loading: false,
          error: error instanceof Error ? error.message : t("shell.errorTitle"),
        }));
      }
    };

    void runLoad();
    return () => {
      cancelled = true;
    };
  }, [
    accountId,
    evaluateTripEffectiveStateLocalFirst,
    loadTripBudget,
    loadTripCandidateRoutes,
    loadTripPlan,
    loadTripScheduleItems,
    localDataRevision,
    sessionPhase,
    t,
    trip,
    tripId,
  ]);

  if (!trip || loaded.accessRevoked) {
    return (
      <AdaptiveScreenContainer testID="trip-overview-not-found-screen">
        <StateBanner
          testID="trip-overview-not-found-banner"
          tone="warning"
          title={t("trips.notFoundTitle")}
          message={loaded.error ?? t("trips.notFoundBody")}
          actionLabel={onBack ? t("common.back") : undefined}
          onAction={onBack}
        />
      </AdaptiveScreenContainer>
    );
  }

  // Strictly match displayed data to the active tripId (defense in depth against async lag).
  const safeLoaded = loaded.tripId === tripId ? loaded : createEmptyOverviewState(tripId, true);
  const effectiveStatus = safeLoaded.effectiveState?.effectiveTripState ?? trip.status;
  const storedStatus = safeLoaded.effectiveState?.storedTripState ?? trip.status;
  const effectivePhaseLabel = formatTripPhaseLabel(effectiveStatus);
  const phaseDiffers =
    effectiveStatus.trim().toUpperCase() !== storedStatus.trim().toUpperCase();
  const primaryAction = resolveOverviewPrimaryAction(effectiveStatus);

  // Chosen route resolution strictly from plan.data.source_candidate_route_id (never first/anchor).
  const sourceRouteId =
    safeLoaded.plan &&
    typeof safeLoaded.plan.data.source_candidate_route_id === "string" &&
    safeLoaded.plan.data.source_candidate_route_id.trim().length > 0
      ? safeLoaded.plan.data.source_candidate_route_id.trim()
      : null;
  const chosenCandidateRoute = sourceRouteId
    ? (safeLoaded.candidateRoutes.find((route) => route.id === sourceRouteId) ?? null)
    : null;
  const chosenRouteUnavailable = Boolean(
    sourceRouteId && !chosenCandidateRoute && !safeLoaded.loading
  );

  const normalizedPlan = safeLoaded.plan
    ? normalizeTripPlanWire(safeLoaded.plan.data, {
        startAtUtc: trip.startAtUtc,
        endAtUtc: trip.endAtUtc,
        startTimezone: trip.startTimezone,
      })
    : null;
  const durationText = readPlanDurationSummary(normalizedPlan);

  // Format each trip boundary instant in its own accepted IANA boundary timezone (never UTC slice or device tz).
  const effectiveStartTz =
    trip.startTimezone?.trim() || readBoundaryTimezone(safeLoaded.plan?.data.start_boundary);
  const effectiveEndTz =
    trip.endTimezone?.trim() || readBoundaryTimezone(safeLoaded.plan?.data.end_boundary);
  const dateSpanText = formatTripDateSpan(
    trip.startAtUtc,
    trip.endAtUtc,
    effectiveStartTz,
    effectiveEndTz
  );

  const startBoundaryText = resolveBoundaryLabel(
    safeLoaded.plan?.data.start_boundary,
    normalizedPlan,
    "START",
    trip.startTimezone
  );
  const endBoundaryText = resolveBoundaryLabel(
    safeLoaded.plan?.data.end_boundary,
    normalizedPlan,
    "END",
    trip.endTimezone
  );
  const budgetSummary = readBudgetSummary(safeLoaded.budget, trip.baseCurrency);

  const handlePrimaryAction = (): void => {
    switch (primaryAction.target) {
      case "explore":
        onOpenExplore?.();
        break;
      case "plan":
        onOpenPlan?.();
        break;
      case "today":
        onOpenToday?.();
        break;
      case "details":
        onOpenDetails?.();
        break;
    }
  };

  const handleTripNav = (destination: TripNavDestination): void => {
    if (onSelectTripNav) {
      onSelectTripNav(destination);
      return;
    }
    switch (destination) {
      case "plan":
        onOpenPlan?.();
        break;
      case "places":
        onOpenPlaces?.();
        break;
      case "money":
        onOpenMoney?.();
        break;
      case "more":
        onOpenMore?.();
        break;
      case "overview":
      default:
        break;
    }
  };

  const failedCount = trip.syncBadge === "Sync failed" ? 1 : 0;
  const factsCellStyle = metrics.isLargeFont ? styles.factCellFull : styles.factCellHalf;
  const staysCount = normalizedPlan?.legs.length ?? 0;

  return (
    <AdaptiveScreenContainer testID="trip-overview-screen">
      <View style={[styles.mainContent, { gap: metrics.sectionGap }]}>
        {/* 1. Header / phase & boundary-local date subtitle */}
        <View testID="trip-overview-header" style={styles.headerBlock}>
          <ScalableText
            testID="trip-overview-title"
            accessibilityRole="header"
            style={[
              styles.title,
              { fontSize: metrics.isLargeFont ? metrics.headingFontSize : typography.display },
            ]}
          >
            {trip.title}
          </ScalableText>
          <ScalableText
            testID="trip-overview-subtitle"
            style={[styles.subtitle, { fontSize: metrics.captionFontSize }]}
          >
            {`${effectivePhaseLabel} · ${dateSpanText}`}
          </ScalableText>
          <View style={styles.badgeRow}>
            <StatusChip
              testID="trip-overview-phase-chip"
              label={effectivePhaseLabel}
              tone={tripPhaseChipTone(effectiveStatus)}
            />
            <SyncStatusBadge
              testID="trip-overview-sync-badge"
              status={mapSyncBadgeToStatus(trip.syncBadge)}
            />
          </View>
          {phaseDiffers ? (
            <ScalableText
              testID="trip-overview-stored-phase-note"
              style={[styles.quietNote, { fontSize: metrics.captionFontSize }]}
            >
              {`${t("b51.overviewStoredStateLabel")}: ${formatTripPhaseLabel(storedStatus)} · ${t("b51.overviewEffectiveStateLabel")}: ${effectivePhaseLabel}`}
            </ScalableText>
          ) : null}
          {safeLoaded.effectiveState ? (
            <ScalableText
              testID="trip-overview-clock-provenance"
              style={[styles.quietNote, { fontSize: metrics.captionFontSize }]}
            >
              {formatClockTrustNote(safeLoaded.effectiveState.clock)}
            </ScalableText>
          ) : null}
        </View>

        {/* 2. Neutral destination cover fallback (no synthetic photography) */}
        <View
          testID="trip-overview-cover"
          accessible
          accessibilityRole="image"
          accessibilityLabel={`Destination cover: ${trip.destinationSummary}`}
          style={[styles.coverSurface, { padding: metrics.cardPadding }]}
        >
          <ScalableText style={[styles.coverEyebrow, { fontSize: metrics.captionFontSize }]}>
            {t("trips.modeSoloLabel")}
          </ScalableText>
          <ScalableText
            testID="trip-overview-destination"
            style={[
              styles.coverDestination,
              { fontSize: metrics.isLargeFont ? metrics.cardTitleFontSize : typography.section },
            ]}
          >
            {trip.destinationSummary}
          </ScalableText>
          <ScalableText style={[styles.coverCaption, { fontSize: metrics.captionFontSize }]}>
            Neutral destination cover · Saved offline on this device
          </ScalableText>
        </View>

        {/* 3. Trip facts (approved editorial grid, reflows to single column at large text) */}
        <View
          testID="trip-overview-facts-section"
          accessibilityLabel={t("b51.overviewSectionFacts")}
          style={styles.sectionRule}
        >
          <View style={metrics.isLargeFont ? styles.factsStack : styles.factsGrid}>
            <View style={factsCellStyle}>
              <ScalableText style={[styles.factLabel, { fontSize: metrics.captionFontSize }]}>
                Duration
              </ScalableText>
              <ScalableText
                testID="trip-overview-duration"
                style={[styles.factValue, { fontSize: metrics.bodyFontSize }]}
              >
                {durationText}
              </ScalableText>
            </View>
            <View style={factsCellStyle}>
              <ScalableText style={[styles.factLabel, { fontSize: metrics.captionFontSize }]}>
                Dates
              </ScalableText>
              <ScalableText
                testID="trip-overview-dates"
                style={[styles.factValue, { fontSize: metrics.bodyFontSize }]}
              >
                {dateSpanText}
              </ScalableText>
            </View>
            <View style={factsCellStyle}>
              <ScalableText style={[styles.factLabel, { fontSize: metrics.captionFontSize }]}>
                Travelers & currency
              </ScalableText>
              <ScalableText
                testID="trip-overview-travelers-currency"
                style={[styles.factValue, { fontSize: metrics.bodyFontSize }]}
              >
                {`${formatTravelerCount(trip.expectedTravelers)} · ${trip.baseCurrency}`}
              </ScalableText>
            </View>
            <View style={factsCellStyle}>
              <ScalableText style={[styles.factLabel, { fontSize: metrics.captionFontSize }]}>
                Starts in
              </ScalableText>
              <ScalableText
                softBreak
                testID="trip-overview-start-boundary"
                style={[styles.factValue, { fontSize: metrics.bodyFontSize }]}
              >
                {startBoundaryText}
              </ScalableText>
            </View>
            <View style={factsCellStyle}>
              <ScalableText style={[styles.factLabel, { fontSize: metrics.captionFontSize }]}>
                Ends in
              </ScalableText>
              <ScalableText
                softBreak
                testID="trip-overview-end-boundary"
                style={[styles.factValue, { fontSize: metrics.bodyFontSize }]}
              >
                {endBoundaryText}
              </ScalableText>
            </View>
          </View>
        </View>

        {/* 4. Current route section */}
        <View testID="trip-overview-route-section" style={styles.sectionRule}>
          <ScalableText
            accessibilityRole="header"
            style={[styles.sectionHeading, { fontSize: metrics.cardTitleFontSize }]}
          >
            {safeLoaded.plan ? t("b51.overviewSectionRoute") : "Find the route that fits"}
          </ScalableText>
          {chosenCandidateRoute ? (
            <View style={styles.routeBlock}>
              <ScalableText
                testID="trip-overview-chosen-route-name"
                style={[styles.routeTitle, { fontSize: metrics.bodyFontSize }]}
              >
                {String(chosenCandidateRoute.data.title ?? "Chosen candidate route")}
              </ScalableText>
              <ScalableText
                testID="trip-overview-chosen-route-path"
                style={[styles.quietNote, { fontSize: metrics.captionFontSize }]}
              >
                {extractCandidateRoutePath(chosenCandidateRoute.data)}
              </ScalableText>
              {staysCount > 0 ? (
                <ScalableText style={[styles.quietNote, { fontSize: metrics.captionFontSize }]}>
                  {`${staysCount} ${staysCount === 1 ? "stay" : "stays"} · ${safeLoaded.scheduledItemCount} scheduled ${safeLoaded.scheduledItemCount === 1 ? "item" : "items"}`}
                </ScalableText>
              ) : null}
            </View>
          ) : chosenRouteUnavailable ? (
            <StateBanner
              testID="trip-overview-chosen-route-unavailable"
              tone="warning"
              title={t("b51.overviewRouteUnavailableTitle")}
              message={t("b51.overviewRouteUnavailableBody")}
            />
          ) : safeLoaded.plan ? (
            <View style={styles.routeBlock}>
              <ScalableText
                testID="trip-overview-known-route-label"
                style={[styles.routeTitle, { fontSize: metrics.bodyFontSize }]}
              >
                Direct Trip Plan (started from known route)
              </ScalableText>
              <ScalableText style={[styles.quietNote, { fontSize: metrics.captionFontSize }]}>
                No separate candidate route is attached to this plan.
              </ScalableText>
            </View>
          ) : (
            <View style={styles.routeBlock}>
              <ScalableText
                testID="trip-overview-no-route"
                style={[styles.routeTitle, { fontSize: metrics.bodyFontSize }]}
              >
                {t("b51.overviewNoRoute")}
              </ScalableText>
              <ScalableText style={[styles.quietNote, { fontSize: metrics.captionFontSize }]}>
                {safeLoaded.candidateRoutes.length > 0
                  ? `${safeLoaded.candidateRoutes.length} saved ${safeLoaded.candidateRoutes.length === 1 ? "idea" : "ideas"} · Compare duration, pace, and cost before choosing.`
                  : t("b51.overviewNoRouteDetail")}
              </ScalableText>
            </View>
          )}
        </View>

        {/* 5. Compact forecast & original budget summary + distinct Needs Review & Sync Conflict counts */}
        <View testID="trip-overview-budget-summary" style={styles.budgetSection}>
          <Pressable
            ref={budgetStripRef}
            testID="trip-overview-budget-strip"
            accessibilityRole={onOpenMoney ? "button" : "summary"}
            accessibilityLabel={`Current estimate ${budgetSummary.forecastText}. Original budget ${budgetSummary.baselineText}.${onOpenMoney ? " Open budget summary." : ""}`}
            disabled={!onOpenMoney}
            focusable={Boolean(onOpenMoney)}
            onFocus={budgetFocus.onFocus}
            onBlur={budgetFocus.onBlur}
            onPress={onOpenMoney}
            style={({ pressed }) => [
              styles.budgetStrip,
              budgetFocus.isFocused ? styles.budgetStripFocused : styles.budgetStripIdle,
              pressed && onOpenMoney ? styles.budgetStripPressed : null,
            ]}
          >
            <View style={styles.budgetCols}>
              <View style={metrics.isLargeFont ? styles.factsStack : styles.factsGrid}>
                <View style={factsCellStyle}>
                  <ScalableText style={[styles.factLabel, { fontSize: metrics.captionFontSize }]}>
                    Current estimate
                  </ScalableText>
                  <ScalableText
                    softBreak
                    testID="trip-overview-budget-forecast"
                    style={[styles.factValue, { fontSize: metrics.bodyFontSize }]}
                  >
                    {budgetSummary.forecastText}
                  </ScalableText>
                </View>
                <View style={factsCellStyle}>
                  <ScalableText style={[styles.factLabel, { fontSize: metrics.captionFontSize }]}>
                    Original budget
                  </ScalableText>
                  <ScalableText
                    softBreak
                    testID="trip-overview-budget-baseline"
                    style={[styles.factValue, { fontSize: metrics.bodyFontSize }]}
                  >
                    {budgetSummary.baselineText}
                  </ScalableText>
                </View>
              </View>
              {budgetSummary.completenessText ? (
                <ScalableText style={[styles.quietNote, { fontSize: metrics.captionFontSize }]}>
                  {budgetSummary.completenessText}
                </ScalableText>
              ) : null}
            </View>
            {onOpenMoney ? (
              <ScalableText accessible={false} style={styles.budgetChevron}>
                ›
              </ScalableText>
            ) : null}
          </Pressable>

          <View
            testID="trip-overview-review-counts"
            style={metrics.isLargeFont ? styles.factsStack : styles.factsGrid}
          >
            <View style={factsCellStyle}>
              <ScalableText style={[styles.factLabel, { fontSize: metrics.captionFontSize }]}>
                {t("b51.overviewNeedsReviewLabel")}
              </ScalableText>
              <ScalableText
                testID="trip-overview-needs-review-count"
                style={[styles.factValue, { fontSize: metrics.bodyFontSize }]}
              >
                {safeLoaded.loading
                  ? t("common.loading")
                  : `${safeLoaded.openNeedsReviewCount} open`}
              </ScalableText>
            </View>
            <View style={factsCellStyle}>
              <ScalableText style={[styles.factLabel, { fontSize: metrics.captionFontSize }]}>
                {t("b51.overviewConflictsLabel")}
              </ScalableText>
              <ScalableText
                testID="trip-overview-sync-conflict-count"
                style={[styles.factValue, { fontSize: metrics.bodyFontSize }]}
              >
                {`${tripConflicts.length} open`}
              </ScalableText>
            </View>
          </View>
        </View>

        {/* 6. Conditional notices (errors, Needs Review, sync conflicts) */}
        {safeLoaded.error ? (
          <StateBanner
            testID="trip-overview-error-banner"
            tone="error"
            title={t("shell.errorTitle")}
            message={safeLoaded.error}
          />
        ) : null}

        {!safeLoaded.loading && safeLoaded.openNeedsReviewCount > 0 ? (
          <View testID="trip-overview-needs-review-notice" style={styles.reviewNotice}>
            <ScalableText style={[styles.reviewNoticeText, { fontSize: metrics.captionFontSize }]}>
              {`${safeLoaded.openNeedsReviewCount} itinerary ${safeLoaded.openNeedsReviewCount === 1 ? "record needs" : "records need"} review in your plan.`}
            </ScalableText>
            {onOpenReview && <ActionButton testID="overview-open-review" label="Review affected records" variant="secondary" onPress={onOpenReview}/>}
          </View>
        ) : null}

        {firstConflict ? (
          <StateBanner
            testID="trip-overview-conflict-banner"
            tone="warning"
            title={t("trips.conflictSummaryTitle")}
            message={t("conflicts.subtitle")}
            actionLabel={onOpenConflict ? t("trips.reviewConflictButton") : undefined}
            onAction={
              onOpenConflict ? () => onOpenConflict(firstConflict.operationId) : undefined
            }
          />
        ) : null}

        {/* 7. Primary continuation CTA (strictly after cover, facts, route, budget, and notices) */}
        <ActionButton
          testID="trip-overview-primary-cta"
          label={primaryAction.label}
          onPress={handlePrimaryAction}
        />

        {/* 8. Secondary route & navigation links */}
        <View testID="trip-overview-secondary-links" style={styles.secondaryLinks}>
          {onOpenExplore ? (
            <ActionRow
              testID="trip-overview-row-ideas"
              title={t("b51.overviewOpenIdeas")}
              subtitle={
                safeLoaded.candidateRoutes.length > 0
                  ? `${safeLoaded.candidateRoutes.length} ${safeLoaded.candidateRoutes.length === 1 ? "idea" : "ideas"} · Browsing keeps your chosen plan intact`
                  : t("b51.overviewOpenIdeasSub")
              }
              onPress={onOpenExplore}
            />
          ) : null}
          {onOpenToday ? (
            <ActionRow
              testID="trip-overview-row-today"
              title={t("b51.overviewOpenToday")}
              subtitle={t("b51.overviewOpenTodaySub")}
              onPress={onOpenToday}
            />
          ) : null}
          {onOpenLifecycle && <ActionRow testID="overview-lifecycle" title="Trip lifecycle & boundaries" subtitle="Explicit status changes, protected records and current trusted time" onPress={onOpenLifecycle}/>}
          {onOpenDetails ? (
            <ActionRow
              testID="trip-overview-row-details"
              title={t("b51.overviewOpenDetails")}
              subtitle={t("b51.overviewOpenDetailsSub")}
              hideDivider
              onPress={onOpenDetails}
            />
          ) : null}
        </View>
      </View>

      {/* 9. Quiet sync line + single Trip navigation capsule */}
      <View style={styles.footerBlock}>
        {onOpenSyncDetails ? (
          <SyncStatusLine
            testID="trip-overview-sync-status-line"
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
        <TripNavigationBar active="overview" onSelect={handleTripNav} />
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
  badgeRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    gap: spacing.sm,
    marginTop: spacing.xs,
  },
  title: {
    fontWeight: "600",
    color: colors.textPrimary,
    letterSpacing: -0.3,
  },
  subtitle: {
    color: colors.textSecondary,
    fontWeight: "500",
  },
  quietNote: {
    color: colors.textSecondary,
  },
  coverSurface: {
    minHeight: 112,
    backgroundColor: colors.surfaceMuted,
    borderRadius: radii.lg,
    borderWidth: 1,
    borderColor: colors.line,
    justifyContent: "flex-end",
    gap: spacing.xs,
  },
  coverEyebrow: {
    color: colors.textSecondary,
    fontWeight: "600",
  },
  coverDestination: {
    color: colors.textPrimary,
    fontWeight: "600",
  },
  coverCaption: {
    color: colors.textSecondary,
  },
  sectionRule: {
    paddingBottom: spacing.md,
    borderBottomWidth: 1,
    borderBottomColor: colors.line,
    gap: spacing.sm,
  },
  sectionHeading: {
    fontWeight: "600",
    color: colors.textPrimary,
  },
  factsGrid: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: spacing.md,
  },
  factsStack: {
    gap: spacing.md,
  },
  factCellHalf: {
    width: "46%",
    gap: 2,
  },
  factCellFull: {
    width: "100%",
    gap: 2,
  },
  factLabel: {
    color: colors.textSecondary,
    fontWeight: "500",
  },
  factValue: {
    color: colors.textPrimary,
    fontWeight: "600",
  },
  routeBlock: {
    gap: spacing.xs,
  },
  routeTitle: {
    fontWeight: "600",
    color: colors.textPrimary,
  },
  budgetSection: {
    gap: spacing.md,
  },
  budgetStrip: {
    minHeight: geometry.primaryMinHeight,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    gap: spacing.md,
    backgroundColor: colors.surfaceMuted,
    borderRadius: radii.lg,
    borderWidth: 2,
    padding: spacing.md,
  },
  budgetStripIdle: {
    borderColor: colors.line,
  },
  budgetStripFocused: {
    borderColor: colors.focusRing,
  },
  budgetStripPressed: {
    backgroundColor: colors.secondaryPressed,
  },
  budgetCols: {
    flex: 1,
    gap: spacing.xs,
  },
  budgetChevron: {
    fontSize: 20,
    color: colors.textPrimary,
    fontWeight: "600",
  },
  reviewNotice: {
    backgroundColor: colors.warningBg,
    borderColor: colors.warningBorder,
    borderWidth: 1,
    borderRadius: radii.md,
    padding: spacing.md,
  },
  reviewNoticeText: {
    color: colors.warningText,
    fontWeight: "500",
  },
  secondaryLinks: {
    gap: spacing.xs,
  },
});
