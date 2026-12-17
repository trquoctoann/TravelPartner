import { useAccountDraftScope, useDraftField } from "@/shared/ui/useAccountDraftScope";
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
  humanizeCode,
  safeFormatMinor,
  StatusChip,
} from "@/features/r1_1/shared";
import { mapSyncBadgeToStatus } from "@/features/trips/tripHelpers";
import type { VisibleEntityOverlay } from "@/platform/sync/syncStore";
import {
  ActionButton,
  AdaptiveScreenContainer,
  FormField,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { StateBanner } from "@/shared/ui/StateBanner";
import { SyncStatusBadge } from "@/shared/ui/SyncStatusBadge";
import { colors, spacing } from "@/shared/ui/tokens";

export interface ExploreRoutesScreenProps {
  readonly tripId: string;
  readonly onOpenRoute?: (routeId: string) => void;
  readonly onCompareRoutes?: () => void;
  readonly onOpenPlan?: () => void;
  readonly onOpenRepreview?: (operationId: string) => void;
  readonly onBack?: () => void;
}

export function ExploreRoutesScreen({
  tripId,
  onOpenRoute,
  onCompareRoutes,
  onOpenPlan,
  onOpenRepreview,
  onBack,
}: ExploreRoutesScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    sessionPhase,
    trips,
    conflicts,
    isOffline,
    localDataRevision,
    mintUuidV4,
    loadTripCandidateRoutes,
    loadTripPlan,
    queueR11CommandLocalFirst,
  } = useAppRuntime();

  const trip = trips.find((item) => item.id === tripId) ?? null;
  const draftOwnership=useAccountDraftScope(useAppRuntime().accountProfile?.accountId,`form:${tripId}:explore`,sessionPhase==="AUTHENTICATED"&&Boolean(trip));
  const tripCurrency = trip?.baseCurrency ?? "USD";
  const isTripExploring = trip?.status === "EXPLORING";
  const isReadOnlyNonExploring = trip !== null && !isTripExploring;
  const routeConflicts = conflicts.filter(
    (c) =>
      c.entityType === "candidate_route" &&
      c.scopeId === `trip:${tripId}` &&
      c.conflictKind === "REPREVIEW_REQUIRED"
  );

  const [routes, setRoutes] = useState<readonly VisibleEntityOverlay[]>([]);
  const [plan, setPlan] = useState<VisibleEntityOverlay | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const [showCreateForm, setShowCreateForm] = useDraftField(draftOwnership,"showCreateForm",false);
  const [newTitle, setNewTitle] = useDraftField(draftOwnership,"newTitle","");
  const [newDays, setNewDays] = useDraftField(draftOwnership,"newDays","5");
  const [newTravelers, setNewTravelers] = useDraftField(draftOwnership,"newTravelers",String(trip?.expectedTravelers ?? 1));
  const [newCity, setNewCity] = useDraftField(draftOwnership,"newCity","TYO");
  const [newCountry, setNewCountry] = useDraftField(draftOwnership,"newCountry","JP");
  const [newTimezone, setNewTimezone] = useDraftField(draftOwnership,"newTimezone","Asia/Tokyo");
  const [newNights, setNewNights] = useDraftField(draftOwnership,"newNights","4");
  const [newStopEstimate, setNewStopEstimate] = useDraftField(draftOwnership,"newStopEstimate","");
  const [newStartBoundaryCode, setNewStartBoundaryCode] = useDraftField(draftOwnership,"newStartBoundaryCode","");
  const [newStartBoundaryCountry, setNewStartBoundaryCountry] = useDraftField(draftOwnership,"newStartBoundaryCountry","");
  const [newStartBoundaryTz, setNewStartBoundaryTz] = useDraftField(draftOwnership,"newStartBoundaryTz","");
  const [newEndBoundaryCode, setNewEndBoundaryCode] = useDraftField(draftOwnership,"newEndBoundaryCode","");
  const [newEndBoundaryCountry, setNewEndBoundaryCountry] = useDraftField(draftOwnership,"newEndBoundaryCountry","");
  const [newEndBoundaryTz, setNewEndBoundaryTz] = useDraftField(draftOwnership,"newEndBoundaryTz","");
  const [savingRoute, setSavingRoute] = useState(false);

  const [showKnownForm, setShowKnownForm] = useDraftField(draftOwnership,"showKnownForm",false);
  const [knownCity, setKnownCity] = useDraftField(draftOwnership,"knownCity","TYO");
  const [knownCountry, setKnownCountry] = useDraftField(draftOwnership,"knownCountry","JP");
  const [knownTimezone, setKnownTimezone] = useDraftField(draftOwnership,"knownTimezone","Asia/Tokyo");
  const [knownNights, setKnownNights] = useDraftField(draftOwnership,"knownNights","4");
  const [startingKnown, setStartingKnown] = useState(false);

  const hasLoadedRef = React.useRef(false);

  useEffect(() => {
    if (sessionPhase === "CHECKING") {
      return;
    }
    let cancelled = false;
    if (!hasLoadedRef.current) {
      setLoading(true);
    }
    setLoadError(null);
    void Promise.all([loadTripCandidateRoutes(tripId), loadTripPlan(tripId)])
      .then(([items, loadedPlan]) => {
        if (!cancelled) setPlan(loadedPlan);
        if (!cancelled) {
          hasLoadedRef.current = true;
          setRoutes(items);
          setLoading(false);
        }
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          hasLoadedRef.current = true;
          setLoadError(error instanceof Error ? error.message : t("shell.errorTitle"));
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [loadTripCandidateRoutes, loadTripPlan, localDataRevision, sessionPhase, t, tripId]);

  const { pair, setPair, accountId } = useRoutePair(tripId,routes,!loading);
  const sourceCandidateId = plan?.data.source_candidate_route_id;
  const parseOptionalBoundary = (
    codeRaw: string,
    countryRaw: string,
    tzRaw: string
  ):
    | { readonly ok: true; readonly value: { location_code: string; country_code: string; timezone: string } | null }
    | { readonly ok: false } => {
    const code = codeRaw.trim().toUpperCase();
    const country = countryRaw.trim().toUpperCase();
    const tz = tzRaw.trim();
    if (!code && !country && !tz) {
      return { ok: true, value: null };
    }
    if (!code || country.length !== 2 || !tz) {
      return { ok: false };
    }
    return {
      ok: true,
      value: { location_code: code, country_code: country, timezone: tz },
    };
  };

  const handleCreateRoute = withDraftAction(async (): Promise<void> => {
    setActionError(null);
    if (!isTripExploring) {
      setActionError(
        t("explore.nonExploringBody", { status: humanizeCode(trip?.status ?? "PLANNING") })
      );
      return;
    }
    const trimmedTitle = newTitle.trim();
    const days = Number.parseInt(newDays.trim(), 10);
    const travelers = Number.parseInt(newTravelers.trim(), 10);
    const nights = Number.parseInt(newNights.trim(), 10);
    const cityCode = newCity.trim().toUpperCase();
    const countryCode = newCountry.trim().toUpperCase();
    const tz = newTimezone.trim() || "UTC";
    const trimmedEstimate = newStopEstimate.trim();

    if (
      !trimmedTitle ||
      !Number.isInteger(days) ||
      days < 1 ||
      days > 90 ||
      !Number.isInteger(travelers) ||
      travelers < 1 ||
      travelers > 20 ||
      !Number.isInteger(nights) ||
      nights < 0 ||
      !cityCode ||
      countryCode.length !== 2
    ) {
      setActionError(t("explore.validationRequired"));
      return;
    }
    if (trimmedEstimate.length > 0 && !/^\d+$/.test(trimmedEstimate)) {
      setActionError(t("explore.validationNonNegativeInt"));
      return;
    }

    const startBoundaryParsed = parseOptionalBoundary(
      newStartBoundaryCode,
      newStartBoundaryCountry,
      newStartBoundaryTz
    );
    const endBoundaryParsed = parseOptionalBoundary(
      newEndBoundaryCode,
      newEndBoundaryCountry,
      newEndBoundaryTz
    );
    if (!startBoundaryParsed.ok || !endBoundaryParsed.ok) {
      setActionError(t("explore.boundaryPartialError"));
      return;
    }

    setSavingRoute(true);
    try {
      const { entityId } = await queueR11CommandLocalFirst({
        commandType: "route.create",
        entityType: "candidate_route",
        tripId,
        baseVersion: 0,
        payload: {
          trip_id: tripId,
          title: trimmedTitle,
          is_anchor: routes.length === 0,
          total_days: days,
          expected_travelers: travelers,
          start_boundary: startBoundaryParsed.value,
          end_boundary: endBoundaryParsed.value,
          day_budget_contexts: [],
          main_stops: [
            {
              stop_key: "stop-1",
              city_code: cityCode,
              country_code: countryCode,
              timezone: tz,
              nights,
              estimated_minor: trimmedEstimate.length > 0 ? trimmedEstimate : null,
              overlap_lodging_minor: "0",
              notes: "",
            },
          ],
          transits: [],
          day_trips: [],
          cost_lines: [],
        },
      });
      setShowCreateForm(false);
      setNewTitle("");
      setNewStopEstimate("");
      onOpenRoute?.(entityId);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setSavingRoute(false);
    }
  });

  const handleStartKnownRoute = withDraftAction(async (): Promise<void> => {
    setActionError(null);
    if (!isTripExploring) {
      setActionError(
        t("explore.nonExploringBody", { status: humanizeCode(trip?.status ?? "PLANNING") })
      );
      return;
    }
    const cityCode = knownCity.trim().toUpperCase();
    const countryCode = knownCountry.trim().toUpperCase();
    const tz = knownTimezone.trim() || "UTC";
    const nights = Number.parseInt(knownNights.trim(), 10);
    if (!cityCode || countryCode.length !== 2 || !Number.isInteger(nights) || nights < 0) {
      setActionError(t("explore.validationRequired"));
      return;
    }

    setStartingKnown(true);
    try {
      const candidateRouteId = await mintUuidV4();
      const planId = await mintUuidV4();
      const budgetId = await mintUuidV4();
      await queueR11CommandLocalFirst({
        commandType: "route.create",
        entityType: "candidate_route",
        entityId: candidateRouteId,
        tripId,
        baseVersion: 0,
        skipAutoSync: true,
        payload: {
          trip_id: tripId,
          title: `Known route: ${cityCode}`,
          is_anchor: routes.length === 0,
          total_days: nights + 1,
          expected_travelers: trip?.expectedTravelers ?? 1,
          main_stops: [
            {
              stop_key: "stop-1",
              city_code: cityCode,
              country_code: countryCode,
              timezone: tz,
              nights,
              estimated_minor: null,
              overlap_lodging_minor: "0",
              notes: "",
            },
          ],
          transits: [],
          day_trips: [],
          cost_lines: [],
        },
      });
      await queueR11CommandLocalFirst({
        commandType: "trip.start_known_route",
        entityType: "trip",
        entityId: tripId,
        tripId,
        payload: {
          candidate_route_id: candidateRouteId,
          plan_id: planId,
          budget_id: budgetId,
        },
      });
      setShowKnownForm(false);
      onOpenPlan?.();
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setStartingKnown(false);
    }
  });

  const handleSetAnchor = withDraftAction(async (routeId: string): Promise<void> => {
    setActionError(null);
    if (!isTripExploring) {
      setActionError(
        t("explore.nonExploringBody", { status: humanizeCode(trip?.status ?? "PLANNING") })
      );
      return;
    }
    try {
      await queueR11CommandLocalFirst({
        commandType: "route.set_anchor",
        entityType: "candidate_route",
        entityId: routeId,
        tripId,
        payload: {},
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  });

  const handleDeleteRoute = withDraftAction(async (routeId: string): Promise<void> => {
    setActionError(null);
    if (!isTripExploring) {
      setActionError(
        t("explore.nonExploringBody", { status: humanizeCode(trip?.status ?? "PLANNING") })
      );
      return;
    }
    try {
      await queueR11CommandLocalFirst({
        commandType: "route.delete",
        entityType: "candidate_route",
        entityId: routeId,
        tripId,
        payload: {},
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  });

  if(!trip) return <AdaptiveScreenContainer testID="route-trip-unavailable"><ScalableText>This trip is unavailable or access was removed.</ScalableText>{onBack && <ActionButton label="Back" onPress={onBack}/>}</AdaptiveScreenContainer>;

  return (
    <AdaptiveScreenContainer testID="explore-routes-screen" draftScope={draftOwnership.scope}
      contentOffset={{x:0,y:readAccountDraft<number>(accountId,`ideas-scroll:${tripId}`) ?? 0}}
      onScroll={e => writeAccountDraft(accountId,`ideas-scroll:${tripId}`,e.nativeEvent.contentOffset.y)} scrollEventThrottle={100}>
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("explore.heading")}
        </ScalableText>
        <ScalableText style={[styles.subtitle, { fontSize: metrics.subheadingFontSize }]}>
          {trip ? `${trip.title} — ${t("explore.subtitle")}` : t("explore.subtitle")}
        </ScalableText>
      </View>

      {isOffline ? (
        <View style={styles.chipRow}>
          <StatusChip
            testID="explore-offline-chip"
            tone="warning"
            label={t("explore.offlineBadge")}
          />
        </View>
      ) : null}

      {isReadOnlyNonExploring ? (
        <StateBanner
          testID="explore-non-exploring-banner"
          tone="info"
          title={t("explore.nonExploringTitle")}
          message={t("explore.nonExploringBody", { status: humanizeCode(trip.status) })}
          actionLabel={onOpenPlan ? t("explore.openPlanButton") : undefined}
          onAction={onOpenPlan}
        />
      ) : null}

      {routeConflicts.length > 0 ? (
        <StateBanner
          testID="explore-repreview-banner"
          tone="warning"
          title={t("plan.previewRepreviewBannerTitle")}
          message={t("plan.previewRepreviewBannerBody")}
          actionLabel={onOpenRepreview ? t("trips.reviewConflictButton") : undefined}
          onAction={
            onOpenRepreview
              ? () => onOpenRepreview(routeConflicts[0]!.operationId)
              : undefined
          }
        />
      ) : null}

      {loadError ? (
        <StateBanner
          testID="explore-load-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={loadError}
        />
      ) : null}

      {actionError ? (
        <StateBanner
          testID="explore-action-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={actionError}
        />
      ) : null}

      {!loading && <>
        <ScalableText testID="ideas-current-identity">{typeof sourceCandidateId === "string" ? routes.some(r=>r.id===sourceCandidateId) ? `Current route: ${routes.find(r=>r.id===sourceCandidateId)?.data.title}` : "Current route unavailable · Retained plan unchanged" : "No chosen candidate route"}</ScalableText>
        <RoutePairPicker routes={routes} pair={pair} onChange={setPair}/>
      </>}
      <View style={styles.actionsStack}>
        <ActionButton
          testID="explore-create-route-toggle"
          label={t("explore.createRouteButton")}
          disabled={!isTripExploring}
          onPress={() => {
            if (!isTripExploring) {
              return;
            }
            setShowCreateForm((prev) => !prev);
            setShowKnownForm(false);
          }}
        />
        {routes.length > 0 && onCompareRoutes ? (
          <ActionButton
            testID="explore-compare-routes-button"
            variant="secondary"
            label="Compare these 2 ideas"
            disabled={pair.length !== 2 || pair.some(id=>!routes.some(r=>r.id===id))}
            onPress={onCompareRoutes}
          />
        ) : null}
        <ActionButton
          testID="explore-known-route-toggle"
          variant="secondary"
          label={t("explore.knownRouteButton")}
          disabled={!isTripExploring}
          onPress={() => {
            if (!isTripExploring) {
              return;
            }
            setShowKnownForm((prev) => !prev);
            setShowCreateForm(false);
          }}
        />
        {onOpenPlan ? (
          <ActionButton
            testID="explore-open-plan-button"
            variant="secondary"
            label={t("explore.openPlanButton")}
            onPress={onOpenPlan}
          />
        ) : null}
      </View>

      {showCreateForm && isTripExploring ? (
        <SectionCard title={t("explore.createRouteTitle")} testID="explore-create-form-card">
          <FormField
            testID="explore-new-title-input"
            label={t("explore.routeTitleLabel")}
            placeholder={t("explore.routeTitlePlaceholder")}
            value={newTitle}
            onChangeText={setNewTitle}
          />
          <FormField
            testID="explore-new-days-input"
            label={t("explore.totalDaysLabel")}
            keyboardType="number-pad"
            value={newDays}
            onChangeText={setNewDays}
          />
          <FormField
            testID="explore-new-travelers-input"
            label={t("explore.travelersLabel")}
            keyboardType="number-pad"
            value={newTravelers}
            onChangeText={setNewTravelers}
          />
          <FormField
            testID="explore-new-city-input"
            label={t("explore.firstCityLabel")}
            autoCapitalize="characters"
            value={newCity}
            onChangeText={setNewCity}
          />
          <FormField
            testID="explore-new-country-input"
            label={t("explore.firstCountryLabel")}
            autoCapitalize="characters"
            value={newCountry}
            onChangeText={setNewCountry}
          />
          <FormField
            testID="explore-new-timezone-input"
            label={t("explore.firstTimezoneLabel")}
            value={newTimezone}
            onChangeText={setNewTimezone}
          />
          <FormField
            testID="explore-new-nights-input"
            label={t("explore.firstNightsLabel")}
            keyboardType="number-pad"
            value={newNights}
            onChangeText={setNewNights}
          />
          <FormField
            testID="explore-new-stop-estimate-input"
            label={t("explore.firstEstimateOptionalLabel")}
            keyboardType="number-pad"
            value={newStopEstimate}
            onChangeText={setNewStopEstimate}
          />
          <FormField
            testID="explore-new-start-boundary-code-input"
            label={t("explore.startBoundaryCodeLabel")}
            autoCapitalize="characters"
            value={newStartBoundaryCode}
            onChangeText={setNewStartBoundaryCode}
          />
          <FormField
            testID="explore-new-start-boundary-country-input"
            label={t("explore.startBoundaryCountryLabel")}
            autoCapitalize="characters"
            value={newStartBoundaryCountry}
            onChangeText={setNewStartBoundaryCountry}
          />
          <FormField
            testID="explore-new-start-boundary-tz-input"
            label={t("explore.startBoundaryTimezoneLabel")}
            value={newStartBoundaryTz}
            onChangeText={setNewStartBoundaryTz}
          />
          <FormField
            testID="explore-new-end-boundary-code-input"
            label={t("explore.endBoundaryCodeLabel")}
            autoCapitalize="characters"
            value={newEndBoundaryCode}
            onChangeText={setNewEndBoundaryCode}
          />
          <FormField
            testID="explore-new-end-boundary-country-input"
            label={t("explore.endBoundaryCountryLabel")}
            autoCapitalize="characters"
            value={newEndBoundaryCountry}
            onChangeText={setNewEndBoundaryCountry}
          />
          <FormField
            testID="explore-new-end-boundary-tz-input"
            label={t("explore.endBoundaryTimezoneLabel")}
            value={newEndBoundaryTz}
            onChangeText={setNewEndBoundaryTz}
          />
          <ActionButton
            testID="explore-create-route-submit"
            label={savingRoute ? t("explore.savingRoute") : t("explore.saveRouteButton")}
            loading={savingRoute}
            onPress={() => {
              void handleCreateRoute();
            }}
          />
        </SectionCard>
      ) : null}

      {showKnownForm && isTripExploring ? (
        <SectionCard title={t("explore.knownRouteHeading")} testID="explore-known-route-card">
          <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
            {t("explore.knownRouteBody")}
          </ScalableText>
          <FormField
            testID="explore-known-city-input"
            label={t("explore.firstCityLabel")}
            autoCapitalize="characters"
            value={knownCity}
            onChangeText={setKnownCity}
          />
          <FormField
            testID="explore-known-country-input"
            label={t("explore.firstCountryLabel")}
            autoCapitalize="characters"
            value={knownCountry}
            onChangeText={setKnownCountry}
          />
          <FormField
            testID="explore-known-timezone-input"
            label={t("explore.firstTimezoneLabel")}
            value={knownTimezone}
            onChangeText={setKnownTimezone}
          />
          <FormField
            testID="explore-known-nights-input"
            label={t("explore.firstNightsLabel")}
            keyboardType="number-pad"
            value={knownNights}
            onChangeText={setKnownNights}
          />
          <ActionButton
            testID="explore-known-route-submit"
            label={startingKnown ? t("explore.startingPlan") : t("explore.knownRouteSubmit")}
            loading={startingKnown}
            onPress={() => {
              void handleStartKnownRoute();
            }}
          />
        </SectionCard>
      ) : null}

      {loading ? (
        <SectionCard testID="explore-loading-card">
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("common.loading")}
          </ScalableText>
        </SectionCard>
      ) : routes.length === 0 ? (
        <SectionCard title={t("explore.emptyTitle")} testID="explore-empty-card">
          <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
            {t("explore.emptyBody")}
          </ScalableText>
        </SectionCard>
      ) : (
        routes.map((route) => {
          const isAnchor = route.data.is_anchor === true;
          const title = String(route.data.title ?? "Untitled route");
          const totalDays = typeof route.data.total_days === "number" ? route.data.total_days : 1;
          const stops = Array.isArray(route.data.main_stops) ? route.data.main_stops : [];
          const summary = evaluateCandidateRouteLocally(route.data, tripCurrency);
          const isComplete = summary.validation.is_complete_for_standard_finalize;
          const missingItems = [
            ...summary.validation.structural_errors,
            ...summary.validation.completeness_issues,
          ];

          return (
            <SectionCard
              key={route.id}
              title={title}
              testID={`explore-route-card-${route.id}`}
            >
              <View style={styles.chipRow}>
                {sourceCandidateId === route.id && <StatusChip label="Current route" />}
                {pair.includes(route.id) && <StatusChip label="In comparison" />}
                {isAnchor ? (
                  <StatusChip
                    testID={`explore-anchor-badge-${route.id}`}
                    tone="info"
                    label={t("explore.anchorBadge")}
                  />
                ) : null}
                <StatusChip
                  testID={`explore-completeness-badge-${route.id}`}
                  tone={isComplete ? "success" : "warning"}
                  label={isComplete ? t("explore.completeBadge") : t("explore.incompleteBadge")}
                />
                <SyncStatusBadge
                  testID={`explore-sync-badge-${route.id}`}
                  status={mapSyncBadgeToStatus(route.syncBadge)}
                />
              </View>

              <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
                {`${t("explore.stopsCountLabel")}: ${stops.length} · ${t("explore.daysLabel")}: ${totalDays}`}
              </ScalableText>
              <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
                {`${t("explore.groupTotalLabel")}: ${comparisonAmount(summary.rollup.groupTotalMinor, tripCurrency, summary.validation.is_complete_for_standard_finalize)}`}
              </ScalableText>
              <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                {`${t("explore.perPersonLabel")}: ${comparisonAmount(summary.rollup.perPersonMinor, tripCurrency, summary.validation.is_complete_for_standard_finalize)}`}
              </ScalableText>

              {missingItems.length > 0 ? (
                <View testID={`explore-missing-list-${route.id}`} style={styles.issueList}>
                  {missingItems.map((issue) => (
                    <ScalableText
                      key={issue}
                      softBreak
                      style={[styles.warningText, { fontSize: metrics.captionFontSize }]}
                    >
                      {`${t("explore.missingItemsPrefix")}: ${humanizeCode(issue)}`}
                    </ScalableText>
                  ))}
                </View>
              ) : null}

              <View style={styles.actionsStack}>
                {onOpenRoute ? (
                  <ActionButton
                    testID={`explore-edit-route-${route.id}`}
                    label={
                      isTripExploring ? t("explore.editRouteButton") : t("explore.viewRouteButton")
                    }
                    onPress={() => onOpenRoute(route.id)}
                  />
                ) : null}
                {!isAnchor ? (
                  <ActionButton
                    testID={`explore-set-anchor-${route.id}`}
                    variant="secondary"
                    label={t("explore.setAnchorButton")}
                    disabled={!isTripExploring}
                    onPress={() => {
                      void handleSetAnchor(route.id);
                    }}
                  />
                ) : null}
                <ActionButton
                  testID={`explore-delete-route-${route.id}`}
                  variant="danger"
                  label={t("explore.deleteRouteButton")}
                  disabled={!isTripExploring}
                  onPress={() => {
                    void handleDeleteRoute(route.id);
                  }}
                />
              </View>
            </SectionCard>
          );
        })
      )}

      {onBack ? (
        <ActionButton
          testID="explore-back-button"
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
  bodyText: {
    color: colors.textPrimary,
  },
  metaText: {
    color: colors.textSecondary,
  },
  warningText: {
    color: colors.warningText,
  },
  issueList: {
    gap: spacing.xs,
  },
  actionsStack: {
    gap: spacing.sm,
  },
});
