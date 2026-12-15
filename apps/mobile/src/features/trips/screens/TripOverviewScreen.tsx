import React, { useEffect, useRef, useState } from "react";
import { StyleSheet, View } from "react-native";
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
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { TripNavigationBar, type TripNavDestination } from "@/shared/ui/NavigationBar";
import { StateBanner } from "@/shared/ui/StateBanner";
import { SyncStatusBadge } from "@/shared/ui/SyncStatusBadge";
import { SyncStatusLine } from "@/shared/ui/SyncStatusLine";
import { colors, radii, spacing, typography } from "@/shared/ui/tokens";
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
      baselineText: "Not set yet",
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
      : "Not set (baseline unlocked)";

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
 * Strict invariants:
 * - Resolves chosen route identity ONLY from `plan.data.source_candidate_route_id` matched against
 *   authorized candidate routes; never substitutes the first or anchor candidate route.
 * - Derives time-sensitive phase strictly from accepted B4 `evaluateTripEffectiveStateLocalFirst`
 *   with zero lifecycle writes on open.
 * - Binds every async read to `(loadSeqRef, accountId, sessionPhase, tripId, localDataRevision)`
 *   so slow reads from trip A or revoked/stale sessions never overwrite current view state.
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
  onOpenSyncDetails,
  onOpenConflict,
  onSelectTripNav,
}: TripOverviewScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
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
  const chosenRouteUnavailable = Boolean(sourceRouteId && !chosenCandidateRoute && !safeLoaded.loading);

  const normalizedPlan = safeLoaded.plan
    ? normalizeTripPlanWire(safeLoaded.plan.data, {
        startAtUtc: trip.startAtUtc,
        endAtUtc: trip.endAtUtc,
        startTimezone: trip.startTimezone,
      })
    : null;
  const durationText = readPlanDurationSummary(normalizedPlan);
  const dateSpanText = formatTripDateSpan(trip.startAtUtc, trip.endAtUtc);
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

  return (
    <AdaptiveScreenContainer testID="trip-overview-screen">
      <View style={[styles.mainContent, { gap: metrics.sectionGap }]}>
        <View style={styles.heroHeader}>
          <View style={styles.badgeRow}>
            <StatusChip
              testID="trip-overview-phase-chip"
              label={formatTripPhaseLabel(effectiveStatus)}
              tone={tripPhaseChipTone(effectiveStatus)}
            />
            <SyncStatusBadge
              testID="trip-overview-sync-badge"
              status={mapSyncBadgeToStatus(trip.syncBadge)}
            />
          </View>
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
            testID="trip-overview-destination"
            style={[styles.destination, { fontSize: metrics.bodyFontSize }]}
          >
            {trip.destinationSummary}
          </ScalableText>
          {phaseDiffers ? (
            <ScalableText
              testID="trip-overview-stored-phase-note"
              style={[styles.quietNote, { fontSize: metrics.captionFontSize }]}
            >
              {`${t("b51.overviewStoredStateLabel")}: ${formatTripPhaseLabel(storedStatus)} · ${t("b51.overviewEffectiveStateLabel")}: ${formatTripPhaseLabel(effectiveStatus)}`}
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

        {safeLoaded.error ? (
          <StateBanner
            testID="trip-overview-error-banner"
            tone="error"
            title={t("shell.errorTitle")}
            message={safeLoaded.error}
          />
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

        <ActionButton
          testID="trip-overview-primary-cta"
          label={primaryAction.label}
          onPress={handlePrimaryAction}
        />

        <SectionCard title={t("b51.overviewSectionFacts")} testID="trip-overview-facts-card">
          <View style={styles.factsGrid}>
            <View style={styles.factCell}>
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
            <View style={styles.factCell}>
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
            <View style={styles.factCell}>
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
            <View style={styles.factCell}>
              <ScalableText style={[styles.factLabel, { fontSize: metrics.captionFontSize }]}>
                Start / End
              </ScalableText>
              <ScalableText
                softBreak
                testID="trip-overview-boundaries"
                style={[styles.factValue, { fontSize: metrics.bodyFontSize }]}
              >
                {`${startBoundaryText} → ${endBoundaryText}`}
              </ScalableText>
            </View>
          </View>
        </SectionCard>

        <SectionCard title={t("b51.overviewSectionRoute")} testID="trip-overview-route-card">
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
                {t("b51.overviewNoRouteDetail")}
              </ScalableText>
            </View>
          )}
        </SectionCard>

        <SectionCard title={t("b51.overviewSectionBudget")} testID="trip-overview-budget-card">
          <View style={styles.factsGrid}>
            <View style={styles.factCell}>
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
            <View style={styles.factCell}>
              <ScalableText style={[styles.factLabel, { fontSize: metrics.captionFontSize }]}>
                Current forecast
              </ScalableText>
              <ScalableText
                softBreak
                testID="trip-overview-budget-forecast"
                style={[styles.factValue, { fontSize: metrics.bodyFontSize }]}
              >
                {budgetSummary.forecastText}
              </ScalableText>
            </View>
            <View style={styles.factCell}>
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
            <View style={styles.factCell}>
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
          {budgetSummary.completenessText ? (
            <ScalableText style={[styles.quietNote, { fontSize: metrics.captionFontSize }]}>
              {budgetSummary.completenessText}
            </ScalableText>
          ) : null}
        </SectionCard>

        <SectionCard testID="trip-overview-actions-card">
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
          {onOpenDetails ? (
            <ActionRow
              testID="trip-overview-row-details"
              title={t("b51.overviewOpenDetails")}
              subtitle={t("b51.overviewOpenDetailsSub")}
              hideDivider
              onPress={onOpenDetails}
            />
          ) : null}
        </SectionCard>
      </View>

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
  heroHeader: {
    backgroundColor: colors.surfaceMuted,
    borderRadius: radii.lg,
    borderWidth: 1,
    borderColor: colors.line,
    padding: spacing.lg,
    gap: spacing.xs,
  },
  badgeRow: {
    flexDirection: "row",
    flexWrap: "wrap",
    alignItems: "center",
    gap: spacing.sm,
  },
  title: {
    fontWeight: "600",
    color: colors.textPrimary,
    letterSpacing: -0.3,
  },
  destination: {
    color: colors.textSecondary,
  },
  quietNote: {
    color: colors.textSecondary,
  },
  factsGrid: {
    gap: spacing.md,
  },
  factCell: {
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
});
