import { useAccountDraftScope, useDraftField } from "@/shared/ui/useAccountDraftScope";
import { withDraftAction } from "@/shared/ui/draftCheckpoint";
import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import { evaluateThreeViewBudgetTs } from "@/domain/money";
import {
  formatSignedMinorDelta,
  humanizeCode,
  safeFormatMinor,
  StatusChip,
} from "@/features/r1_1/shared";
import { setPendingStructureDraft } from "@/features/r1_1/structureDraftBridge";
import {
  CURRENCY_REGISTRY_VERSION,
  normalizeCostCategory,
  normalizeTripBudgetWire,
  normalizeTripPlanWire,
} from "@/features/r1_1/wireNormalizers";
import { mapSyncBadgeToStatus } from "@/features/trips/tripHelpers";
import type { MaterializationPreviewResponseDto } from "@/platform/api/errors";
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

type DstResolutionChoice = {
  readonly ambiguous_policy: "REJECT" | "EARLIER" | "LATER";
  readonly nonexistent_policy: "REJECT" | "NEXT_VALID" | "SHIFT_FORWARD";
};

export interface TripPlanScreenProps {
  readonly tripId: string;
  readonly onOpenExplore?: () => void;
  readonly onOpenStructurePreview?: (repreviewOperationId?: string) => void;
  readonly onOpenTransit?: (transitId: string) => void;
  readonly onOpenWishlist?: () => void;
  readonly onOpenAddPlace?: () => void;
  readonly onBack?: () => void;
}

export function TripPlanScreen({
  tripId,
  onOpenExplore,
  onOpenStructurePreview,
  onOpenTransit,
  onOpenWishlist,
  onOpenAddPlace,
  onBack,
}: TripPlanScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    sessionPhase,
    trips,
    conflicts,
    isOffline,
    refreshConnectivity,
    localDataRevision,
    mintUuidV4,
    loadTripPlan,
    loadTripBudget,
    queueR11CommandLocalFirst,
    previewMaterializeTripDatesOnline,
  } = useAppRuntime();

  const trip = trips.find((item) => item.id === tripId) ?? null;
  const draftOwnership=useAccountDraftScope(useAppRuntime().accountProfile?.accountId,`form:${tripId}:planning`,sessionPhase==="AUTHENTICATED"&&Boolean(trip));
  const tripCurrency = trip?.baseCurrency ?? "USD";
  const planConflicts = conflicts.filter(
    (c) =>
      c.entityType === "trip_plan" &&
      c.scopeId === `trip:${tripId}` &&
      c.conflictKind === "REPREVIEW_REQUIRED"
  );

  const [plan, setPlan] = useState<VisibleEntityOverlay | null>(null);
  const [budget, setBudget] = useState<VisibleEntityOverlay | null>(null);
  const [loading, setLoading] = useState(true);
  const [actionError, setActionError] = useState<string | null>(null);

  // Insert leg form
  const [insertCity, setInsertCity] = useDraftField(draftOwnership,"insertCity","KIX");
  const [insertCountry, setInsertCountry] = useDraftField(draftOwnership,"insertCountry","JP");
  const [insertTimezone, setInsertTimezone] = useDraftField(draftOwnership,"insertTimezone","Asia/Tokyo");
  const [insertNights, setInsertNights] = useDraftField(draftOwnership,"insertNights","2");

  // Add & schedule day-trip forms (Planning-phase day-trip entry points)
  const [newDtBaseLegKey, setNewDtBaseLegKey] = useDraftField(draftOwnership,"newDtBaseLegKey","");
  const [newDtCity, setNewDtCity] = useDraftField(draftOwnership,"newDtCity","NIKKO");
  const [newDtCountry, setNewDtCountry] = useDraftField(draftOwnership,"newDtCountry","JP");
  const [newDtScheduleDay, setNewDtScheduleDay] = useDraftField(draftOwnership,"newDtScheduleDay","");
  const [newDtEstimateMinor, setNewDtEstimateMinor] = useDraftField(draftOwnership,"newDtEstimateMinor","5000");
  const [scheduleDayDraftByDt, setScheduleDayDraftByDt] = useDraftField<Record<string, string>>(draftOwnership,"scheduleDayDraftByDt",{});

  // Budget controls
  const [baselineInput, setBaselineInput] = useDraftField(draftOwnership,"baselineInput","50000");
  const [confirmingBaseline, setConfirmingBaseline] = useState(false);
  const [estimateLabel, setEstimateLabel] = useDraftField(draftOwnership,"estimateLabel","FOOD");
  const [estimateMinorInput, setEstimateMinorInput] = useDraftField(draftOwnership,"estimateMinorInput","12000");

  // Date materialization + DST resolutions + HardBooking placement conflict confirmation
  const [startDateInput, setStartDateInput] = useDraftField(draftOwnership,"startDateInput","2026-10-10");
  const [matPreview, setMatPreview] = useState<MaterializationPreviewResponseDto | null>(null);
  const [dstResolutions, setDstResolutions] = useState<Record<string, DstResolutionChoice>>({});
  const [confirmHbNeedsReview, setConfirmHbNeedsReview] = useState(false);
  const [previewingMat, setPreviewingMat] = useState(false);
  const [applyingMat, setApplyingMat] = useState(false);
  const [returningExploring, setReturningExploring] = useState(false);

  const hasLoadedRef = React.useRef(false);

  useEffect(() => {
    if (sessionPhase === "CHECKING") {
      return;
    }
    let cancelled = false;
    if (!hasLoadedRef.current) {
      setLoading(true);
    }
    void Promise.all([loadTripPlan(tripId), loadTripBudget(tripId)])
      .then(([loadedPlan, loadedBudget]) => {
        if (!cancelled) {
          hasLoadedRef.current = true;
          setPlan(loadedPlan);
          setBudget(loadedBudget);
          if (loadedPlan) {
            const norm = normalizeTripPlanWire(loadedPlan.data);
            if (norm.legs.length > 0) {
              setNewDtBaseLegKey((prev) =>
                prev && norm.legs.some((l) => l.legKey === prev) ? prev : norm.legs[0]!.legKey
              );
            }
          }
          setLoading(false);
        }
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          hasLoadedRef.current = true;
          setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [loadTripBudget, loadTripPlan, localDataRevision, sessionPhase, t, tripId]);

  if (loading) {
    return (
      <AdaptiveScreenContainer testID="trip-plan-loading-screen">
        <SectionCard>
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("common.loading")}
          </ScalableText>
        </SectionCard>
      </AdaptiveScreenContainer>
    );
  }

  if (!plan) {
    return (
      <AdaptiveScreenContainer testID="trip-plan-empty-screen">
        <View style={styles.headerBlock}>
          <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
            {t("plan.heading")}
          </ScalableText>
        </View>
        <SectionCard title={t("plan.emptyTitle")} testID="trip-plan-empty-card">
          <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
            {t("plan.emptyBody")}
          </ScalableText>
          <View style={styles.actionsStack}>
            {onOpenExplore ? (
              <ActionButton
                testID="plan-empty-go-explore"
                label={t("plan.goExploreButton")}
                onPress={onOpenExplore}
              />
            ) : null}
            {onBack ? (
              <ActionButton
                testID="plan-empty-back"
                variant="secondary"
                label={t("common.back")}
                onPress={onBack}
              />
            ) : null}
          </View>
        </SectionCard>
      </AdaptiveScreenContainer>
    );
  }

  const normalizedPlan = normalizeTripPlanWire(plan.data, {
    startAtUtc: trip?.startAtUtc,
    endAtUtc: trip?.endAtUtc,
    startTimezone: trip?.startTimezone,
  });
  const { legs, interLegTransits, boundaryTransits, dayTrips, openNeedsReview, timeBasis } =
    normalizedPlan;
  const legByKey = new Map(legs.map((l) => [l.legKey, l]));

  // Compute authoritative Three-View Budget purely in BigInt from canonical backend wire DTO
  const normalizedBudget = normalizeTripBudgetWire(budget?.data ?? {}, tripCurrency);
  const { baselineStatus, initialTargetBudgetMinorStr, forecastRevision } = normalizedBudget;

  const effectiveEstimateInputs =
    normalizedBudget.estimates.length > 0
      ? normalizedBudget.estimates.map((item) => ({
          estimate_id: item.estimateKey,
          amount_minor_str: item.convertedTripMinorStr,
          included_in_main_ticket: item.includedInMainTicket,
          is_active: item.isActive,
        }))
      : normalizedBudget.authoritativeForecastMinorStr !== null
        ? [
            {
              estimate_id: "authoritative-forecast",
              amount_minor_str: normalizedBudget.authoritativeForecastMinorStr,
              included_in_main_ticket: false,
              is_active: true,
            },
          ]
        : [];

  const threeView = (() => {
    try {
      return evaluateThreeViewBudgetTs({
        trip_currency: tripCurrency,
        baseline_status: baselineStatus,
        initial_target_budget_minor_str: initialTargetBudgetMinorStr,
        estimates: effectiveEstimateInputs,
        bookings: [],
        expenses: [],
      });
    } catch {
      return null;
    }
  })();

  const launchPlanStructurePreview = (command: Record<string, unknown>, label: string): void => {
    setPendingStructureDraft({
      targetKind: "trip_plan",
      tripId,
      entityId: plan.id,
      command,
      summaryLabel: label,
    },draftOwnership.scope.accountId,draftOwnership.lease());
    onOpenStructurePreview?.();
  };

  const handleConfirmBaseline = withDraftAction(async (): Promise<void> => {
    setActionError(null);
    const trimmed = baselineInput.trim();
    if (!/^\d+$/.test(trimmed)) {
      setActionError(t("explore.validationRequired"));
      return;
    }
    setConfirmingBaseline(true);
    try {
      await queueR11CommandLocalFirst({
        commandType: "budget.confirm_initial_baseline",
        entityType: "trip_budget",
        entityId: budget?.id,
        tripId,
        payload: {
          target_amount_minor: trimmed,
        },
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setConfirmingBaseline(false);
    }
  });

  const handleUpsertEstimate = withDraftAction(async (): Promise<void> => {
    setActionError(null);
    const trimmed = estimateMinorInput.trim();
    const rawLabel = estimateLabel.trim();
    if (!rawLabel || !/^\d+$/.test(trimmed)) {
      setActionError(t("explore.validationRequired"));
      return;
    }
    const normalizedCategory = normalizeCostCategory(rawLabel);
    const existingEstKeys = new Set(normalizedBudget.estimates.map((e) => e.estimateKey));
    let estSeq = normalizedBudget.estimates.length + 1;
    while (existingEstKeys.has(`est-${estSeq}`)) {
      estSeq += 1;
    }
    const estimateKey = `est-${estSeq}`;
    try {
      await queueR11CommandLocalFirst({
        commandType: "budget.estimate.upsert",
        entityType: "trip_budget",
        entityId: budget?.id,
        tripId,
        payload: {
          estimate_key: estimateKey,
          level: "TRIP_LEVEL",
          source_ref_id: "trip",
          category: normalizedCategory,
          source_amount_minor: trimmed,
          source_currency: tripCurrency,
          currency_registry_version: CURRENCY_REGISTRY_VERSION,
          fx_snapshot: {
            snapshot_key: `fx-${estimateKey}-${Date.now()}`,
            base_currency: tripCurrency,
            quote_currency: tripCurrency,
            rate: "1",
            source_type: "PROVIDER_REFERENCE",
            source_ref: "identity",
            observed_at_utc: new Date().toISOString(),
            rounding_mode: "ROUND_HALF_EVEN",
            currency_registry_version: CURRENCY_REGISTRY_VERSION,
          },
          included_in_main_ticket: false,
          is_active: true,
          reason: "USER_ESTIMATE_UPDATED",
          notes: rawLabel.toUpperCase() === normalizedCategory ? "" : rawLabel,
        },
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  });

  const handlePreviewMaterialize = withDraftAction(async (
    resolutionsOverride?: Readonly<Record<string, DstResolutionChoice>>
  ): Promise<void> => {
    setActionError(null);
    const trimmedDate = startDateInput.trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(trimmedDate)) {
      setActionError(t("explore.validationRequired"));
      return;
    }
    if (await refreshConnectivity()) {
      setActionError(t("plan.materializeOfflineNote"));
      return;
    }
    setPreviewingMat(true);
    try {
      const effectiveResolutions = resolutionsOverride ?? {};
      const hasResolutions = Object.keys(effectiveResolutions).length > 0;
      const outcome = await previewMaterializeTripDatesOnline(tripId, {
        trip_start_date: trimmedDate,
        ...(hasResolutions ? { resolutions: effectiveResolutions } : {}),
      });
      if (outcome.ok) {
        setMatPreview(outcome.data);
        if (!resolutionsOverride) {
          setDstResolutions({});
          setConfirmHbNeedsReview(false);
        }
      } else {
        setActionError(t("shell.errorTitle"));
      }
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setPreviewingMat(false);
    }
  });

  const handleApplyMaterialize = withDraftAction(async (): Promise<void> => {
    if (!matPreview) {
      return;
    }
    setActionError(null);
    setApplyingMat(true);
    try {
      await queueR11CommandLocalFirst({
        commandType: "plan.dates.materialize",
        entityType: "trip_plan",
        entityId: plan.id,
        tripId,
        baseVersion: matPreview.base_plan_revision,
        payload: {
          trip_start_date: matPreview.trip_start_date,
          rule_set_version: matPreview.rule_set_version,
          preview_input_hash: matPreview.preview_input_hash,
          preview_token: matPreview.preview_token,
          resolutions: dstResolutions,
          confirm_hard_booking_needs_review: confirmHbNeedsReview,
        },
      });
      setMatPreview(null);
      setDstResolutions({});
      setConfirmHbNeedsReview(false);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setApplyingMat(false);
    }
  });

  const handleReturnToExploring = withDraftAction(async (): Promise<void> => {
    setActionError(null);
    setReturningExploring(true);
    try {
      const newRouteId = await mintUuidV4();
      await queueR11CommandLocalFirst({
        commandType: "trip.return_to_exploring",
        entityType: "trip",
        entityId: tripId,
        tripId,
        payload: { new_route_id: newRouteId },
      });
      onOpenExplore?.();
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setReturningExploring(false);
    }
  });

  const matItemsById = new Map<string, Record<string, unknown>>();
  if (matPreview) {
    for (const rawItem of matPreview.items) {
      const id = typeof rawItem.item_id === "string" ? rawItem.item_id : "";
      if (id) {
        matItemsById.set(id, rawItem);
      }
    }
  }

  const dstItemIds = matPreview
    ? Array.from(
        new Set([
          ...matPreview.unresolved_dst_item_ids,
          ...matPreview.items
            .filter(
              (it) =>
                it.dst_status === "AMBIGUOUS_LOCAL_TIME" ||
                it.dst_status === "NONEXISTENT_LOCAL_TIME"
            )
            .map((it) => String(it.item_id ?? ""))
            .filter(Boolean),
        ])
      )
    : [];

  const canApplyMaterialize =
    matPreview !== null &&
    matPreview.out_of_range_item_ids.length === 0 &&
    matPreview.unresolved_dst_item_ids.length === 0 &&
    (matPreview.hard_booking_conflict_ids.length === 0 || confirmHbNeedsReview);

  return (
    <AdaptiveScreenContainer testID="trip-plan-screen" draftScope={draftOwnership.scope}>
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("plan.heading")}
        </ScalableText>
        <ScalableText style={[styles.subtitle, { fontSize: metrics.subheadingFontSize }]}>
          {trip ? `${trip.title} — ${t("plan.subtitle")}` : t("plan.subtitle")}
        </ScalableText>
        <View style={styles.chipRow}>
          <SyncStatusBadge status={mapSyncBadgeToStatus(plan.syncBadge)} />
          <StatusChip
            testID="plan-time-basis-chip"
            tone="info"
            label={`Time basis: ${humanizeCode(timeBasis)}`}
          />
          {isOffline ? <StatusChip tone="warning" label={t("explore.offlineBadge")} /> : null}
        </View>
      </View>

      {planConflicts.length > 0 ? (
        <StateBanner
          testID="plan-repreview-conflict-banner"
          tone="warning"
          title={t("plan.previewRepreviewBannerTitle")}
          message={t("plan.previewRepreviewBannerBody")}
          actionLabel={onOpenStructurePreview ? t("trips.reviewConflictButton") : undefined}
          onAction={
            onOpenStructurePreview
              ? () => onOpenStructurePreview(planConflicts[0]!.operationId)
              : undefined
          }
        />
      ) : null}

      {openNeedsReview.length > 0 ? (
        <StateBanner
          testID="plan-needs-review-banner"
          tone="warning"
          title={t("plan.needsReviewTitle")}
          message={t("plan.needsReviewBody", { count: openNeedsReview.length })}
          metadataLines={openNeedsReview.map((entry) =>
            humanizeCode(`${entry.sourceKind} ${entry.reason}`)
          )}
        />
      ) : null}

      {actionError ? (
        <StateBanner
          testID="plan-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={actionError}
        />
      ) : null}

      <View style={styles.actionsStack}>
        {onOpenWishlist ? (
          <ActionButton
            testID="plan-open-wishlist-button"
            label={t("plan.openWishlistButton")}
            onPress={onOpenWishlist}
          />
        ) : null}
        {onOpenAddPlace ? (
          <ActionButton
            testID="plan-add-place-button"
            variant="secondary"
            label={t("plan.addPlaceButton")}
            onPress={onOpenAddPlace}
          />
        ) : null}
      </View>

      <SectionCard title={t("plan.legsSectionTitle")} testID="plan-legs-card">
        {legs.map((leg, idx) => (
          <View key={leg.legKey} style={styles.subItem} testID={`plan-leg-row-${leg.legKey}`}>
            <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
              {`${idx + 1}. ${leg.cityCode} (${leg.countryCode}) · Day ${leg.startDay}–${leg.endDay} (${leg.nights} nights)`}
            </ScalableText>
            {leg.nights === 0 ? (
              <StatusChip
                testID={`plan-leg-zero-night-${leg.legKey}`}
                tone="info"
                label={t("explore.zeroNightNotice")}
              />
            ) : null}
            <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
              {`Timezone: ${leg.timezone}`}
            </ScalableText>
            <View style={styles.actionsStack}>
              {idx > 0 ? (
                <ActionButton
                  testID={`plan-leg-move-up-${leg.legKey}`}
                  variant="secondary"
                  label={t("plan.moveLegUpButton")}
                  onPress={() => {
                    const order = legs.map((l) => l.legKey);
                    const prevKey = order[idx - 1]!;
                    order[idx - 1] = order[idx]!;
                    order[idx] = prevKey;
                    launchPlanStructurePreview(
                      { type: "MoveTripLeg", new_leg_order: order },
                      `Move ${leg.cityCode} earlier`
                    );
                  }}
                />
              ) : null}
              {legs.length > 1 ? (
                <ActionButton
                  testID={`plan-leg-remove-${leg.legKey}`}
                  variant="danger"
                  label={t("plan.removeLegButton")}
                  onPress={() => {
                    launchPlanStructurePreview(
                      { type: "RemoveTripLeg", leg_key: leg.legKey },
                      `Remove ${leg.cityCode}`
                    );
                  }}
                />
              ) : null}
            </View>
          </View>
        ))}

        <FormField
          testID="plan-insert-city-input"
          label={t("explore.firstCityLabel")}
          autoCapitalize="characters"
          value={insertCity}
          onChangeText={setInsertCity}
        />
        <FormField
          testID="plan-insert-country-input"
          label={t("explore.firstCountryLabel")}
          autoCapitalize="characters"
          value={insertCountry}
          onChangeText={setInsertCountry}
        />
        <FormField
          testID="plan-insert-timezone-input"
          label={t("explore.firstTimezoneLabel")}
          value={insertTimezone}
          onChangeText={setInsertTimezone}
        />
        <FormField
          testID="plan-insert-nights-input"
          label={t("explore.stopNightsLabel")}
          keyboardType="number-pad"
          value={insertNights}
          onChangeText={setInsertNights}
        />
        <ActionButton
          testID="plan-insert-leg-preview-button"
          label={t("plan.insertLegButton")}
          onPress={() => {
            const nights = Math.max(0, Number.parseInt(insertNights.trim(), 10) || 0);
            let legSeq = legs.length + 1;
            while (legByKey.has(`leg-${legSeq}`)) {
              legSeq += 1;
            }
            const newLegKey = `leg-${legSeq}`;
            const city = insertCity.trim().toUpperCase() || "KIX";
            const country = insertCountry.trim().toUpperCase() || "JP";
            const tz = insertTimezone.trim() || "Asia/Tokyo";
            launchPlanStructurePreview(
              {
                type: "InsertTripLeg",
                insert_index: legs.length,
                duration_strategy: "EXTEND_TRIP",
                added_days: nights,
                redistributed_leg_nights: [],
                new_leg: {
                  leg_key: newLegKey,
                  city_code: city,
                  country_code: country,
                  timezone: tz,
                  nights,
                  start_day: 1,
                  end_day: 1 + nights,
                  estimated_minor: null,
                },
              },
              `Insert leg ${city}`
            );
          }}
        />
      </SectionCard>

      <SectionCard title={t("plan.transitsSectionTitle")} testID="plan-transits-card">
        {interLegTransits.length === 0 ? (
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("explore.transitEmpty")}
          </ScalableText>
        ) : (
          interLegTransits.map((tr) => {
            const fromLeg = legByKey.get(tr.fromLegKey);
            const toLeg = legByKey.get(tr.toLegKey);
            const fromLabel = fromLeg ? `${fromLeg.cityCode} (${tr.fromLegKey})` : tr.fromLegKey;
            const toLabel = toLeg ? `${toLeg.cityCode} (${tr.toLegKey})` : tr.toLegKey;
            return (
              <View
                key={tr.transitKey}
                style={styles.subItem}
                testID={`plan-transit-row-${tr.transitKey}`}
              >
                <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                  {`${fromLabel} -> ${toLabel} (${tr.status})`}
                </ScalableText>
                <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                  {`Cost: ${safeFormatMinor(tr.estimatedMinor, tripCurrency)} · Overnight: ${humanizeCode(tr.overnightKind)}`}
                </ScalableText>
                {onOpenTransit ? (
                  <ActionButton
                    testID={`plan-open-transit-${tr.transitKey}`}
                    variant="secondary"
                    label={t("plan.compareTransitButton")}
                    onPress={() => onOpenTransit(tr.transitKey)}
                  />
                ) : null}
              </View>
            );
          })
        )}

        {boundaryTransits.length > 0 ? (
          <View style={styles.subItem}>
            <ScalableText style={[styles.itemTitle, { fontSize: metrics.captionFontSize }]}>
              {t("plan.boundaryTransitsTitle")}
            </ScalableText>
            {boundaryTransits.map((bt) => (
              <ScalableText
                key={bt.boundaryKey}
                softBreak
                style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
              >
                {`${bt.boundaryKind}: ${bt.fromLocationCode} -> ${bt.toLocationCode}`}
              </ScalableText>
            ))}
          </View>
        ) : null}
      </SectionCard>

      <SectionCard title={t("plan.dayTripsSectionTitle")} testID="plan-daytrips-card">
        {dayTrips.length === 0 ? (
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("plan.dayTripsEmpty")}
          </ScalableText>
        ) : (
          dayTrips.map((dt) => {
            const baseLeg = legByKey.get(dt.baseLegKey);
            const defaultSchedDay = String(dt.scheduledDay ?? baseLeg?.startDay ?? 1);
            const draftSchedDay = scheduleDayDraftByDt[dt.dayTripKey] ?? defaultSchedDay;
            return (
              <View
                key={dt.dayTripKey}
                style={styles.subItem}
                testID={`plan-daytrip-row-${dt.dayTripKey}`}
              >
                <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                  {`${dt.cityCode} (${dt.countryCode}) from ${baseLeg ? `${baseLeg.cityCode} (${dt.baseLegKey})` : dt.baseLegKey}`}
                </ScalableText>
                <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                  {dt.scheduledDay !== null
                    ? `Scheduled: Day ${dt.scheduledDay}`
                    : "Unscheduled day-trip"}
                </ScalableText>
                <FormField
                  testID={`plan-daytrip-schedule-input-${dt.dayTripKey}`}
                  label={t("plan.dayTripScheduleDayLabel")}
                  keyboardType="number-pad"
                  value={draftSchedDay}
                  onChangeText={(value) => {
                    setScheduleDayDraftByDt((prev) => ({ ...prev, [dt.dayTripKey]: value }));
                  }}
                />
                <View style={styles.actionsStack}>
                  <ActionButton
                    testID={`plan-daytrip-schedule-${dt.dayTripKey}`}
                    variant="secondary"
                    label={t("plan.scheduleDayTripButton")}
                    onPress={() => {
                      const parsedDay = Number.parseInt(draftSchedDay.trim(), 10);
                      const targetDay =
                        Number.isInteger(parsedDay) && parsedDay >= 1
                          ? parsedDay
                          : (baseLeg?.startDay ?? 1);
                      launchPlanStructurePreview(
                        {
                          type: "ScheduleDayTrip",
                          day_trip_key: dt.dayTripKey,
                          scheduled_day: targetDay,
                          return_minute_of_day: dt.returnMinuteOfDay ?? 1080,
                        },
                        `Schedule ${dt.cityCode} on Day ${targetDay}`
                      );
                    }}
                  />
                  <ActionButton
                    testID={`plan-daytrip-promote-${dt.dayTripKey}`}
                    variant="secondary"
                    label={t("plan.promoteDayTripButton")}
                    onPress={() => {
                      launchPlanStructurePreview(
                        {
                          type: "PromoteDayTripToTripLeg",
                          day_trip_key: dt.dayTripKey,
                          new_leg_key: `leg-promoted-${dt.dayTripKey}`,
                          new_leg_timezone: baseLeg?.timezone ?? "Asia/Tokyo",
                          nights: 1,
                          split_base_leg: true,
                          return_leg_key: null,
                          added_days: 1,
                          duration_strategy: "EXTEND_TRIP",
                          redistributed_leg_nights: [],
                        },
                        `Promote ${dt.cityCode}`
                      );
                    }}
                  />
                  <ActionButton
                    testID={`plan-daytrip-remove-${dt.dayTripKey}`}
                    variant="danger"
                    label={t("plan.removeDayTripButton")}
                    onPress={() => {
                      launchPlanStructurePreview(
                        { type: "RemoveDayTrip", day_trip_key: dt.dayTripKey },
                        `Remove ${dt.cityCode}`
                      );
                    }}
                  />
                </View>
              </View>
            );
          })
        )}

        {legs.length > 0 ? (
          <View style={styles.subItem} testID="plan-add-daytrip-form">
            <ScalableText style={[styles.itemTitle, { fontSize: metrics.captionFontSize }]}>
              {`${t("plan.dayTripBaseLegLabel")}: ${newDtBaseLegKey || legs[0]!.legKey}`}
            </ScalableText>
            {legs.length > 1 ? (
              <View style={styles.chipRow}>
                {legs.map((leg) => (
                  <ActionButton
                    key={leg.legKey}
                    testID={`plan-add-daytrip-base-${leg.legKey}`}
                    variant={
                      (newDtBaseLegKey || legs[0]!.legKey) === leg.legKey
                        ? "primary"
                        : "secondary"
                    }
                    label={`${leg.cityCode} (${leg.legKey})`}
                    onPress={() => setNewDtBaseLegKey(leg.legKey)}
                  />
                ))}
              </View>
            ) : null}
            <FormField
              testID="plan-add-daytrip-city-input"
              label={t("explore.firstCityLabel")}
              autoCapitalize="characters"
              value={newDtCity}
              onChangeText={setNewDtCity}
            />
            <FormField
              testID="plan-add-daytrip-country-input"
              label={t("explore.firstCountryLabel")}
              autoCapitalize="characters"
              value={newDtCountry}
              onChangeText={setNewDtCountry}
            />
            <FormField
              testID="plan-add-daytrip-day-input"
              label={t("plan.dayTripScheduleDayLabel")}
              keyboardType="number-pad"
              value={newDtScheduleDay}
              onChangeText={setNewDtScheduleDay}
            />
            <FormField
              testID="plan-add-daytrip-estimate-input"
              label={t("explore.stopEstimateLabel")}
              keyboardType="number-pad"
              value={newDtEstimateMinor}
              onChangeText={setNewDtEstimateMinor}
            />
            <ActionButton
              testID="plan-daytrip-add-preview-button"
              variant="secondary"
              label={t("plan.addDayTripButton")}
              onPress={() => {
                const city = newDtCity.trim().toUpperCase();
                const country = newDtCountry.trim().toUpperCase();
                const baseKey = newDtBaseLegKey || legs[0]!.legKey;
                if (!city || country.length !== 2 || !baseKey) {
                  setActionError(t("explore.validationRequired"));
                  return;
                }
                const trimmedDay = newDtScheduleDay.trim();
                const parsedDay =
                  trimmedDay.length > 0 && /^\d+$/.test(trimmedDay)
                    ? Number.parseInt(trimmedDay, 10)
                    : null;
                const parsedEst = /^\d+$/.test(newDtEstimateMinor.trim())
                  ? newDtEstimateMinor.trim()
                  : null;
                const existingDtKeys = new Set(dayTrips.map((d) => d.dayTripKey));
                let dtSeq = dayTrips.length + 1;
                while (existingDtKeys.has(`dt-${city.toLowerCase()}-${dtSeq}`)) {
                  dtSeq += 1;
                }
                const dtKey = `dt-${city.toLowerCase()}-${dtSeq}`;
                launchPlanStructurePreview(
                  {
                    type: "AddDayTrip",
                    day_trip: {
                      day_trip_key: dtKey,
                      base_leg_key: baseKey,
                      city_code: city,
                      country_code: country,
                      scheduled_day: parsedDay,
                      return_minute_of_day: parsedDay !== null ? 1080 : null,
                      place_ids: [],
                      estimated_minor: parsedEst,
                      notes: "",
                    },
                  },
                  `Add day-trip ${city}`
                );
              }}
            />
          </View>
        ) : null}
      </SectionCard>

      <SectionCard title={t("plan.budgetSectionTitle")} testID="plan-budget-card">
        <View style={styles.chipRow}>
          <StatusChip
            testID="plan-baseline-status-chip"
            tone={baselineStatus === "SET" ? "success" : "warning"}
            label={
              baselineStatus === "SET"
                ? t("plan.baselineSetBadge")
                : t("plan.baselineUnsetBadge")
            }
          />
          {budget ? <SyncStatusBadge status={mapSyncBadgeToStatus(budget.syncBadge)} /> : null}
        </View>

        <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
          {`${t("plan.baselineLabel")}: ${
            baselineStatus === "SET" && threeView?.initialTargetBudgetDecimal !== null
              ? `${threeView?.initialTargetBudgetDecimal} ${tripCurrency}`
              : "UNSET"
          }`}
        </ScalableText>

        {baselineStatus === "UNSET" ? (
          <View testID="plan-baseline-unset-panel" style={styles.subItem}>
            <ScalableText style={[styles.warningText, { fontSize: metrics.captionFontSize }]}>
              {t("plan.baselineUnsetNotice")}
            </ScalableText>
            <FormField
              testID="plan-baseline-input"
              label={t("plan.baselineConfirmLabel")}
              keyboardType="number-pad"
              value={baselineInput}
              onChangeText={setBaselineInput}
            />
            <ActionButton
              testID="plan-baseline-confirm-button"
              label={
                confirmingBaseline ? t("plan.baselineConfirming") : t("plan.baselineConfirmButton")
              }
              loading={confirmingBaseline}
              onPress={() => {
                void handleConfirmBaseline();
              }}
            />
          </View>
        ) : threeView?.varianceForecastVsBaselineMinor !== null &&
          threeView?.varianceForecastVsBaselineMinor !== undefined ? (
          <ScalableText
            testID="plan-baseline-variance"
            softBreak
            style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
          >
            {`Forecast vs baseline: ${formatSignedMinorDelta(threeView.varianceForecastVsBaselineMinor, tripCurrency)}`}
          </ScalableText>
        ) : null}

        <ScalableText
          testID="plan-current-forecast-text"
          softBreak
          style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}
        >
          {`${t("plan.forecastLabel")}: ${threeView ? `${threeView.currentForecastDecimal} ${tripCurrency}` : `0 ${tripCurrency}`}`}
        </ScalableText>
        <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
          {`${t("plan.forecastRevisionLabel")}: r${forecastRevision}`}
        </ScalableText>

        <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
          {`${t("plan.actualLabel")}: ${
            normalizedBudget.authoritativeActualMinorStr !== null
              ? safeFormatMinor(normalizedBudget.authoritativeActualMinorStr, tripCurrency)
              : threeView
                ? `${threeView.actualNetDecimal} ${tripCurrency}`
                : `0 ${tripCurrency}`
          }`}
        </ScalableText>
        <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
          {t("plan.actualR11Note")}
        </ScalableText>

        <View style={styles.subItem}>
          <FormField
            testID="plan-estimate-label-input"
            label={t("explore.costCategoryLabel")}
            value={estimateLabel}
            onChangeText={setEstimateLabel}
          />
          <FormField
            testID="plan-estimate-minor-input"
            label={t("explore.costAmountLabel")}
            keyboardType="number-pad"
            value={estimateMinorInput}
            onChangeText={setEstimateMinorInput}
          />
          <ActionButton
            testID="plan-estimate-save-button"
            variant="secondary"
            label={t("plan.addEstimateButton")}
            onPress={() => {
              void handleUpsertEstimate();
            }}
          />
        </View>
      </SectionCard>

      <SectionCard title={t("plan.materializeSectionTitle")} testID="plan-materialize-card">
        <FormField
          testID="plan-materialize-date-input"
          label={t("plan.materializeDateLabel")}
          value={startDateInput}
          onChangeText={(value) => {
            setStartDateInput(value);
            setMatPreview(null);
            setDstResolutions({});
            setConfirmHbNeedsReview(false);
          }}
        />
        <ActionButton
          testID="plan-materialize-preview-button"
          variant="secondary"
          label={previewingMat ? t("common.loading") : t("plan.materializePreviewButton")}
          loading={previewingMat}
          onPress={() => {
            void handlePreviewMaterialize();
          }}
        />
        {matPreview ? (
          <View testID="plan-materialize-preview-result" style={styles.subItem}>
            <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
              {`${matPreview.trip_start_date} -> ${matPreview.trip_end_date} (tzdb ${matPreview.tzdb_version})`}
            </ScalableText>

            {matPreview.out_of_range_item_ids.length > 0 ? (
              <ScalableText
                testID="plan-materialize-out-of-range"
                softBreak
                style={[styles.warningText, { fontSize: metrics.captionFontSize }]}
              >
                {`Out of range: ${matPreview.out_of_range_item_ids.join(", ")}`}
              </ScalableText>
            ) : null}

            {dstItemIds.length > 0 ? (
              <View testID="plan-materialize-dst-controls" style={styles.subItem}>
                <ScalableText style={[styles.warningText, { fontSize: metrics.captionFontSize }]}>
                  {t("plan.materializeDstTitle")}
                </ScalableText>
                {dstItemIds.map((itemId) => {
                  const itemMeta = matItemsById.get(itemId);
                  const dstStatus = String(itemMeta?.dst_status ?? "AMBIGUOUS_LOCAL_TIME");
                  const isGap = dstStatus === "NONEXISTENT_LOCAL_TIME";
                  const currentChoice = dstResolutions[itemId];
                  return (
                    <View
                      key={itemId}
                      style={styles.subItem}
                      testID={`plan-mat-dst-row-${itemId}`}
                    >
                      <ScalableText
                        softBreak
                        style={[styles.itemTitle, { fontSize: metrics.captionFontSize }]}
                      >
                        {`${itemId} · ${humanizeCode(dstStatus)}`}
                      </ScalableText>
                      <View style={styles.actionsStack}>
                        {isGap
                          ? (["NEXT_VALID", "SHIFT_FORWARD"] as const).map((policy) => (
                              <ActionButton
                                key={policy}
                                testID={`plan-mat-dst-${itemId}-${policy}`}
                                variant={
                                  currentChoice?.nonexistent_policy === policy
                                    ? "primary"
                                    : "secondary"
                                }
                                label={humanizeCode(policy)}
                                onPress={() => {
                                  setDstResolutions((prev) => ({
                                    ...prev,
                                    [itemId]: {
                                      ambiguous_policy: "REJECT",
                                      nonexistent_policy: policy,
                                    },
                                  }));
                                }}
                              />
                            ))
                          : (["EARLIER", "LATER"] as const).map((policy) => (
                              <ActionButton
                                key={policy}
                                testID={`plan-mat-dst-${itemId}-${policy}`}
                                variant={
                                  currentChoice?.ambiguous_policy === policy
                                    ? "primary"
                                    : "secondary"
                                }
                                label={humanizeCode(policy)}
                                onPress={() => {
                                  setDstResolutions((prev) => ({
                                    ...prev,
                                    [itemId]: {
                                      ambiguous_policy: policy,
                                      nonexistent_policy: "REJECT",
                                    },
                                  }));
                                }}
                              />
                            ))}
                      </View>
                    </View>
                  );
                })}
                <ActionButton
                  testID="plan-materialize-repreview-button"
                  variant="secondary"
                  label={
                    previewingMat ? t("common.loading") : t("plan.materializeRepreviewButton")
                  }
                  loading={previewingMat}
                  onPress={() => {
                    void handlePreviewMaterialize(dstResolutions);
                  }}
                />
              </View>
            ) : null}

            {matPreview.hard_booking_conflict_ids.length > 0 ? (
              <View testID="plan-materialize-hb-conflicts" style={styles.subItem}>
                <ScalableText style={[styles.warningText, { fontSize: metrics.captionFontSize }]}>
                  {`${t("plan.materializeHbConflictsTitle")}: ${matPreview.hard_booking_conflict_ids.join(", ")}`}
                </ScalableText>
                <ActionButton
                  testID="plan-materialize-confirm-hb-toggle"
                  variant={confirmHbNeedsReview ? "primary" : "secondary"}
                  label={
                    confirmHbNeedsReview
                      ? "[ON] Park conflicts in Needs Review"
                      : "[OFF] Confirm parking conflicts in Needs Review"
                  }
                  onPress={() => setConfirmHbNeedsReview((prev) => !prev)}
                />
              </View>
            ) : null}

            <ActionButton
              testID="plan-materialize-apply-button"
              label={applyingMat ? t("plan.previewApplying") : t("plan.materializeApplyButton")}
              disabled={!canApplyMaterialize}
              loading={applyingMat}
              onPress={() => {
                void handleApplyMaterialize();
              }}
            />
          </View>
        ) : null}
      </SectionCard>

      <View style={styles.actionsStack}>
        {trip?.status !== "ACTIVE" ? (
          <ActionButton
            testID="plan-return-exploring-button"
            variant="secondary"
            label={
              returningExploring ? t("plan.returningExploring") : t("plan.returnExploringButton")
            }
            loading={returningExploring}
            onPress={() => {
              void handleReturnToExploring();
            }}
          />
        ) : null}
        {onBack ? (
          <ActionButton
            testID="plan-back-button"
            variant="secondary"
            label={t("common.back")}
            onPress={onBack}
          />
        ) : null}
      </View>
    </AdaptiveScreenContainer>
  );
}

const styles = StyleSheet.create({
  headerBlock: {
    gap: 8,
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
  subItem: {
    borderTopWidth: 1,
    borderTopColor: colors.border,
    paddingTop: spacing.sm,
    gap: spacing.xs,
  },
  itemTitle: {
    fontWeight: "600",
    color: colors.textPrimary,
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
