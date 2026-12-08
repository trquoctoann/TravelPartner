import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import {
  evaluateThreeViewBudgetTs,
  type BaselineStatus,
} from "@/domain/money";
import {
  formatSignedMinorDelta,
  humanizeCode,
  safeFormatMinor,
  StatusChip,
} from "@/features/r1_1/shared";
import { setPendingStructureDraft } from "@/features/r1_1/structureDraftBridge";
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
    localDataRevision,
    loadTripPlan,
    loadTripBudget,
    queueR11CommandLocalFirst,
    previewMaterializeTripDatesOnline,
  } = useAppRuntime();

  const trip = trips.find((item) => item.id === tripId) ?? null;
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
  const [insertCity, setInsertCity] = useState("KIX");
  const [insertCountry, setInsertCountry] = useState("JP");
  const [insertTimezone, setInsertTimezone] = useState("Asia/Tokyo");
  const [insertNights, setInsertNights] = useState("2");

  // Budget controls
  const [baselineInput, setBaselineInput] = useState("50000");
  const [confirmingBaseline, setConfirmingBaseline] = useState(false);
  const [estimateLabel, setEstimateLabel] = useState("Food & local transport");
  const [estimateMinorInput, setEstimateMinorInput] = useState("12000");

  // Date materialization
  const [startDateInput, setStartDateInput] = useState("2026-10-10");
  const [matPreview, setMatPreview] = useState<MaterializationPreviewResponseDto | null>(null);
  const [previewingMat, setPreviewingMat] = useState(false);
  const [applyingMat, setApplyingMat] = useState(false);
  const [returningExploring, setReturningExploring] = useState(false);

  useEffect(() => {
    if (sessionPhase === "CHECKING") {
      return;
    }
    let cancelled = false;
    setLoading(true);
    void Promise.all([loadTripPlan(tripId), loadTripBudget(tripId)])
      .then(([loadedPlan, loadedBudget]) => {
        if (!cancelled) {
          setPlan(loadedPlan);
          setBudget(loadedBudget);
          setLoading(false);
        }
      })
      .catch((error: unknown) => {
        if (!cancelled) {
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

  const legs = (Array.isArray(plan.data.legs) ? plan.data.legs : []) as Record<string, unknown>[];
  const interLegTransits = (
    Array.isArray(plan.data.inter_leg_transits) ? plan.data.inter_leg_transits : []
  ) as Record<string, unknown>[];
  const boundaryTransits = (
    Array.isArray(plan.data.boundary_transits) ? plan.data.boundary_transits : []
  ) as Record<string, unknown>[];
  const dayTrips = (Array.isArray(plan.data.day_trips) ? plan.data.day_trips : []) as Record<
    string,
    unknown
  >[];
  const needsReviewEntries = (
    Array.isArray(plan.data.needs_review_entries) ? plan.data.needs_review_entries : []
  ) as Record<string, unknown>[];
  const timeBasis = String(plan.data.time_basis ?? "RELATIVE_DAY");

  // Compute authoritative Three-View Budget purely in BigInt from local SQLCipher budget payload
  const budgetData = budget?.data ?? {};
  const baselineStatus: BaselineStatus =
    budgetData.initial_target_budget_status === "SET" ? "SET" : "UNSET";
  const initialBaselineMinorStr =
    typeof budgetData.initial_target_budget_minor === "string"
      ? budgetData.initial_target_budget_minor
      : null;
  const forecastRevision =
    typeof budgetData.forecast_revision === "number" ? budgetData.forecast_revision : 1;
  const rawEstimateItems = Array.isArray(budgetData.estimate_items)
    ? (budgetData.estimate_items as Record<string, unknown>[])
    : Array.isArray(budgetData.estimates)
      ? (budgetData.estimates as Record<string, unknown>[])
      : [];

  const threeView = (() => {
    try {
      return evaluateThreeViewBudgetTs({
        trip_currency: tripCurrency,
        baseline_status: baselineStatus,
        initial_target_budget_minor_str: initialBaselineMinorStr,
        estimates: rawEstimateItems.map((item, idx) => ({
          estimate_id: String(item.estimate_id ?? item.item_key ?? `est-${idx + 1}`),
          amount_minor_str: String(
            item.amount_minor ?? item.amount_minor_str ?? item.estimated_minor ?? "0"
          ),
          included_in_main_ticket: Boolean(item.included_in_main_ticket),
          is_active: item.is_active !== false,
        })),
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
    });
    onOpenStructurePreview?.();
  };

  const handleConfirmBaseline = async (): Promise<void> => {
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
          trip_id: tripId,
          initial_target_budget_minor: trimmed,
        },
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setConfirmingBaseline(false);
    }
  };

  const handleUpsertEstimate = async (): Promise<void> => {
    setActionError(null);
    const trimmed = estimateMinorInput.trim();
    if (!estimateLabel.trim() || !/^\d+$/.test(trimmed)) {
      setActionError(t("explore.validationRequired"));
      return;
    }
    try {
      await queueR11CommandLocalFirst({
        commandType: "budget.estimate.upsert",
        entityType: "trip_budget",
        entityId: budget?.id,
        tripId,
        payload: {
          estimate_id: `est-${rawEstimateItems.length + 1}`,
          category: estimateLabel.trim(),
          amount_minor: trimmed,
          included_in_main_ticket: false,
          is_active: true,
        },
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  };

  const handlePreviewMaterialize = async (): Promise<void> => {
    setActionError(null);
    const trimmedDate = startDateInput.trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(trimmedDate)) {
      setActionError(t("explore.validationRequired"));
      return;
    }
    if (isOffline) {
      setActionError(t("plan.materializeOfflineNote"));
      return;
    }
    setPreviewingMat(true);
    try {
      const outcome = await previewMaterializeTripDatesOnline(tripId, {
        trip_start_date: trimmedDate,
      });
      if (outcome.ok) {
        setMatPreview(outcome.data);
      } else {
        setActionError(t("shell.errorTitle"));
      }
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setPreviewingMat(false);
    }
  };

  const handleApplyMaterialize = async (): Promise<void> => {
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
          resolutions: {},
        },
      });
      setMatPreview(null);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setApplyingMat(false);
    }
  };

  const handleReturnToExploring = async (): Promise<void> => {
    setActionError(null);
    setReturningExploring(true);
    try {
      await queueR11CommandLocalFirst({
        commandType: "trip.return_to_exploring",
        entityType: "trip",
        entityId: tripId,
        tripId,
        payload: { trip_id: tripId },
      });
      onOpenExplore?.();
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setReturningExploring(false);
    }
  };

  return (
    <AdaptiveScreenContainer testID="trip-plan-screen">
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

      {needsReviewEntries.length > 0 ? (
        <StateBanner
          testID="plan-needs-review-banner"
          tone="warning"
          title={t("plan.needsReviewTitle")}
          message={t("plan.needsReviewBody", { count: needsReviewEntries.length })}
          metadataLines={needsReviewEntries.map((entry) =>
            humanizeCode(`${String(entry.source_kind ?? "ITEM")} ${String(entry.reason ?? "")}`)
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
        {legs.map((leg, idx) => {
          const legId = String(leg.leg_id ?? `leg-${idx + 1}`);
          const cityCode = String(leg.city_code ?? "");
          const countryCode = String(leg.country_code ?? "");
          const nights = typeof leg.nights === "number" ? leg.nights : 0;
          const startDay = typeof leg.start_day === "number" ? leg.start_day : idx + 1;
          const endDay = typeof leg.end_day === "number" ? leg.end_day : startDay + nights;
          return (
            <View key={legId} style={styles.subItem} testID={`plan-leg-row-${legId}`}>
              <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                {`${idx + 1}. ${cityCode} (${countryCode}) · Day ${startDay}–${endDay} (${nights} nights)`}
              </ScalableText>
              {nights === 0 ? (
                <StatusChip
                  testID={`plan-leg-zero-night-${legId}`}
                  tone="info"
                  label={t("explore.zeroNightNotice")}
                />
              ) : null}
              <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                {`Timezone: ${String(leg.timezone ?? "UTC")}`}
              </ScalableText>
              <View style={styles.actionsStack}>
                {idx > 0 ? (
                  <ActionButton
                    testID={`plan-leg-move-up-${legId}`}
                    variant="secondary"
                    label={t("plan.moveLegUpButton")}
                    onPress={() => {
                      launchPlanStructurePreview(
                        { type: "MoveTripLeg", leg_id: legId, target_index: idx - 1 },
                        `Move ${cityCode} earlier`
                      );
                    }}
                  />
                ) : null}
                {legs.length > 1 ? (
                  <ActionButton
                    testID={`plan-leg-remove-${legId}`}
                    variant="danger"
                    label={t("plan.removeLegButton")}
                    onPress={() => {
                      launchPlanStructurePreview(
                        { type: "RemoveTripLeg", leg_id: legId },
                        `Remove ${cityCode}`
                      );
                    }}
                  />
                ) : null}
              </View>
            </View>
          );
        })}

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
            const newLegId = `leg-${legs.length + 1}`;
            launchPlanStructurePreview(
              {
                type: "InsertTripLeg",
                insert_index: legs.length,
                duration_strategy: "EXTEND_TRIP",
                leg: {
                  leg_id: newLegId,
                  city_code: insertCity.trim().toUpperCase() || "KIX",
                  country_code: insertCountry.trim().toUpperCase() || "JP",
                  timezone: insertTimezone.trim() || "Asia/Tokyo",
                  nights,
                  start_day: 1,
                  end_day: 1 + nights,
                },
              },
              `Insert leg ${insertCity.trim().toUpperCase() || "KIX"}`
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
          interLegTransits.map((tr, idx) => {
            const transitId = String(tr.transit_id ?? tr.transit_key ?? `tr-${idx + 1}`);
            const fromLeg = String(tr.from_leg_id ?? tr.from_stop_id ?? "");
            const toLeg = String(tr.to_leg_id ?? tr.to_stop_id ?? "");
            const status = String(tr.status ?? "UNSPECIFIED");
            return (
              <View key={transitId} style={styles.subItem} testID={`plan-transit-row-${transitId}`}>
                <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                  {`${fromLeg} -> ${toLeg} (${status})`}
                </ScalableText>
                <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                  {`Cost: ${safeFormatMinor(tr.estimated_minor as string | null, tripCurrency)} · Overnight: ${humanizeCode(String(tr.overnight_kind ?? "NONE"))}`}
                </ScalableText>
                {onOpenTransit ? (
                  <ActionButton
                    testID={`plan-open-transit-${transitId}`}
                    variant="secondary"
                    label={t("plan.compareTransitButton")}
                    onPress={() => onOpenTransit(transitId)}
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
            {boundaryTransits.map((bt, idx) => (
              <ScalableText
                key={String(bt.boundary_transit_id ?? idx)}
                softBreak
                style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
              >
                {`${String(bt.boundary_kind ?? "START")}: ${String(bt.from_location_code ?? "")} -> ${String(bt.to_location_code ?? "")}`}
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
          dayTrips.map((dt, idx) => {
            const dtId = String(dt.day_trip_id ?? dt.day_trip_key ?? `dt-${idx + 1}`);
            return (
              <View key={dtId} style={styles.subItem} testID={`plan-daytrip-row-${dtId}`}>
                <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                  {`${String(dt.city_code ?? "")} (${String(dt.country_code ?? "")}) from ${String(dt.base_leg_id ?? dt.base_stop_id ?? "")}`}
                </ScalableText>
                <View style={styles.actionsStack}>
                  <ActionButton
                    testID={`plan-daytrip-promote-${dtId}`}
                    variant="secondary"
                    label={t("plan.promoteDayTripButton")}
                    onPress={() => {
                      launchPlanStructurePreview(
                        {
                          type: "PromoteDayTripToTripLeg",
                          day_trip_id: dtId,
                          new_leg_id: `leg-promoted-${dtId}`,
                          nights: 1,
                          timezone: "Asia/Tokyo",
                          duration_strategy: "EXTEND_TRIP",
                        },
                        `Promote ${String(dt.city_code ?? dtId)}`
                      );
                    }}
                  />
                  <ActionButton
                    testID={`plan-daytrip-remove-${dtId}`}
                    variant="danger"
                    label={t("plan.removeDayTripButton")}
                    onPress={() => {
                      launchPlanStructurePreview(
                        { type: "RemoveDayTrip", day_trip_id: dtId },
                        `Remove ${String(dt.city_code ?? dtId)}`
                      );
                    }}
                  />
                </View>
              </View>
            );
          })
        )}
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

        <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
          {`${t("plan.forecastLabel")}: ${threeView ? `${threeView.currentForecastDecimal} ${tripCurrency}` : `0 ${tripCurrency}`}`}
        </ScalableText>
        <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
          {`${t("plan.forecastRevisionLabel")}: r${forecastRevision}`}
        </ScalableText>

        <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
          {`${t("plan.actualLabel")}: ${threeView ? `${threeView.actualNetDecimal} ${tripCurrency}` : `0 ${tripCurrency}`}`}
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
          onChangeText={setStartDateInput}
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
            {matPreview.unresolved_dst_item_ids.length > 0 ? (
              <ScalableText softBreak style={[styles.warningText, { fontSize: metrics.captionFontSize }]}>
                {`Unresolved DST items: ${matPreview.unresolved_dst_item_ids.join(", ")}`}
              </ScalableText>
            ) : null}
            <ActionButton
              testID="plan-materialize-apply-button"
              label={applyingMat ? t("plan.previewApplying") : t("plan.materializeApplyButton")}
              disabled={!matPreview.can_apply_directly}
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
