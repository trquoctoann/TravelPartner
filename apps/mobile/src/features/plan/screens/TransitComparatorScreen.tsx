import { withDraftAction } from "@/shared/ui/draftCheckpoint";
import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import {
  estimateHaversineOffline,
  humanizeCode,
  safeFormatMinor,
  StatusChip,
} from "@/features/r1_1/shared";
import {
  normalizeTripPlanWire,
  resolveTransitEndpointCoordinates,
} from "@/features/r1_1/wireNormalizers";
import {
  computeTransitOptionDoorToDoorMinutes,
  computeTransitOptionGroupMinor,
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
import { colors, spacing } from "@/shared/ui/tokens";

export interface TransitComparatorScreenProps {
  readonly tripId: string;
  readonly transitId: string;
  readonly onSelected?: () => void;
  readonly onBack?: () => void;
}

interface DurationEstimateView {
  readonly distanceKm: number;
  readonly durationMinutes: number;
  readonly sourceType: string;
  readonly attributionText: string;
  readonly isFallback: boolean;
}

function normalizeRoutingMode(
  raw: string
): "CAR" | "BUS" | "TRAIN" | "PLANE" | "FERRY" | "WALK" | "BIKE" {
  const upper = raw.toUpperCase();
  if (
    upper === "CAR" ||
    upper === "BUS" ||
    upper === "TRAIN" ||
    upper === "PLANE" ||
    upper === "FERRY" ||
    upper === "WALK" ||
    upper === "BIKE"
  ) {
    return upper;
  }
  return "TRAIN";
}

export function TransitComparatorScreen({
  tripId,
  transitId,
  onSelected,
  onBack,
}: TransitComparatorScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    sessionPhase,
    trips,
    isOffline,
    localDataRevision,
    loadTripPlan,
    loadLocalPlaces,
    queueR11CommandLocalFirst,
    estimateTransitDurationOnline,
  } = useAppRuntime();

  const trip = trips.find((item) => item.id === tripId) ?? null;
  const tripCurrency = trip?.baseCurrency ?? "USD";

  const [plan, setPlan] = useState<VisibleEntityOverlay | null>(null);
  const [places, setPlaces] = useState<readonly VisibleEntityOverlay[]>([]);
  const [loading, setLoading] = useState(true);
  const [estimatingOptionId, setEstimatingOptionId] = useState<string | null>(null);
  const [estimatesByOption, setEstimatesByOption] = useState<
    Record<string, DurationEstimateView>
  >({});
  const [selectingOptionId, setSelectingOptionId] = useState<string | null>(null);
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
    void Promise.all([loadTripPlan(tripId), loadLocalPlaces()])
      .then(([loadedPlan, loadedPlaces]) => {
        if (!cancelled) {
          hasLoadedRef.current = true;
          setPlan(loadedPlan);
          setPlaces(loadedPlaces);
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
  }, [loadLocalPlaces, loadTripPlan, localDataRevision, sessionPhase, t, tripId]);

  if (loading) {
    return (
      <AdaptiveScreenContainer testID="transit-comparator-loading-screen">
        <SectionCard>
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("common.loading")}
          </ScalableText>
        </SectionCard>
      </AdaptiveScreenContainer>
    );
  }

  const normalizedPlan = plan ? normalizeTripPlanWire(plan.data) : null;
  const transit =
    normalizedPlan?.interLegTransits.find((item) => item.transitKey === transitId) ?? null;

  if (!plan || !normalizedPlan || !transit) {
    return (
      <AdaptiveScreenContainer testID="transit-comparator-not-found-screen">
        <StateBanner
          testID="transit-not-found-banner"
          tone="warning"
          title={t("plan.transitNotFoundTitle")}
          message={t("plan.transitNotFoundBody")}
          actionLabel={onBack ? t("common.back") : undefined}
          onAction={onBack}
        />
      </AdaptiveScreenContainer>
    );
  }

  const fromLeg = normalizedPlan.legs.find((l) => l.legKey === transit.fromLegKey) ?? null;
  const toLeg = normalizedPlan.legs.find((l) => l.legKey === transit.toLegKey) ?? null;
  const endpointCoords = resolveTransitEndpointCoordinates({ fromLeg, toLeg, places });

  const options = transit.options;
  const selectedOptionId = transit.selectedOptionId;

  const handleEstimateOption = withDraftAction(async (opt: Record<string, unknown>): Promise<void> => {
    if (!endpointCoords) {
      setErrorMessage(t("plan.transitCoordsUnavailableBody"));
      return;
    }
    const optId = String(opt.option_id ?? "");
    const mode = normalizeRoutingMode(String(opt.mode ?? "TRAIN"));
    setErrorMessage(null);
    setEstimatingOptionId(optId);
    try {
      if (!isOffline) {
        const outcome = await estimateTransitDurationOnline({
          origin_latitude: endpointCoords.originLat,
          origin_longitude: endpointCoords.originLon,
          destination_latitude: endpointCoords.destLat,
          destination_longitude: endpointCoords.destLon,
          mode,
          allow_offline_fallback: true,
        });
        if (outcome.ok) {
          setEstimatesByOption((prev) => ({
            ...prev,
            [optId]: {
              distanceKm: outcome.data.estimate.distance_km,
              durationMinutes: outcome.data.estimate.duration_minutes,
              sourceType: outcome.data.estimate.source_type,
              attributionText: outcome.data.estimate.attribution_text,
              isFallback: outcome.data.estimate.is_fallback,
            },
          }));
          return;
        }
      }
      // Graceful offline or provider-degraded fallback using actual resolved endpoint coordinates
      const fallback = estimateHaversineOffline({
        originLat: endpointCoords.originLat,
        originLon: endpointCoords.originLon,
        destLat: endpointCoords.destLat,
        destLon: endpointCoords.destLon,
        mode,
      });
      setEstimatesByOption((prev) => ({
        ...prev,
        [optId]: {
          distanceKm: fallback.distanceKm,
          durationMinutes: fallback.durationMinutes,
          sourceType: fallback.sourceType,
          attributionText: fallback.attributionText,
          isFallback: true,
        },
      }));
    } catch {
      const fallback = estimateHaversineOffline({
        originLat: endpointCoords.originLat,
        originLon: endpointCoords.originLon,
        destLat: endpointCoords.destLat,
        destLon: endpointCoords.destLon,
        mode,
      });
      setEstimatesByOption((prev) => ({
        ...prev,
        [optId]: {
          distanceKm: fallback.distanceKm,
          durationMinutes: fallback.durationMinutes,
          sourceType: fallback.sourceType,
          attributionText: fallback.attributionText,
          isFallback: true,
        },
      }));
    } finally {
      setEstimatingOptionId(null);
    }
  });

  const handleSelectOption = withDraftAction(async (opt: Record<string, unknown>): Promise<void> => {
    const optId = String(opt.option_id ?? "");
    setErrorMessage(null);
    setSelectingOptionId(optId);
    try {
      const estimate = estimatesByOption[optId];
      const segments = (Array.isArray(opt.segments) ? opt.segments : []) as Record<
        string,
        unknown
      >[];
      const layoverMinutes = segments.reduce((sum, seg) => {
        const wps = Array.isArray(seg.waypoints)
          ? (seg.waypoints as Record<string, unknown>[])
          : [];
        return (
          sum +
          wps.reduce(
            (wSum, wp) =>
              wSum + (typeof wp.layover_minutes === "number" ? wp.layover_minutes : 0),
            0
          )
        );
      }, 0);
      const buffer =
        typeof opt.door_to_door_buffer_minutes === "number" ? opt.door_to_door_buffer_minutes : 0;

      // Omit `estimated_minor` so the backend preserves the option's pricing_basis
      // (PER_PERSON / PER_VEHICLE / participant_ids) instead of treating it as a GROUP_FLAT override.
      // Omit `estimated_duration_minutes` when no fresh estimate was requested so the backend
      // derives the exact door-to-door total including segments, waypoint layovers, and buffer.
      await queueR11CommandLocalFirst({
        commandType: "plan.transit.select_option",
        entityType: "trip_plan",
        entityId: plan.id,
        tripId,
        payload: {
          transit_key: transit.transitKey,
          status: "SPECIFIED",
          selected_option_id: optId,
          options,
          ...(estimate
            ? { estimated_duration_minutes: estimate.durationMinutes + layoverMinutes + buffer }
            : {}),
          overnight_kind: String(opt.overnight_kind ?? "NONE"),
          overnight_nights: typeof opt.overnight_nights === "number" ? opt.overnight_nights : 0,
          included_in_main_ticket: Boolean(opt.included_in_main_ticket),
        },
      });
      onSelected?.();
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setSelectingOptionId(null);
    }
  });

  const anyFallback = Object.values(estimatesByOption).some((e) => e.isFallback);
  const fromDisplay = fromLeg ? `${fromLeg.cityCode} (${transit.fromLegKey})` : transit.fromLegKey;
  const toDisplay = toLeg ? `${toLeg.cityCode} (${transit.toLegKey})` : transit.toLegKey;

  return (
    <AdaptiveScreenContainer testID="transit-comparator-screen">
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("plan.transitHeading")}
        </ScalableText>
        <ScalableText softBreak style={[styles.subtitle, { fontSize: metrics.subheadingFontSize }]}>
          {`${fromDisplay} -> ${toDisplay} · ${t("plan.transitSubtitle")}`}
        </ScalableText>
        {isOffline ? (
          <View style={styles.chipRow}>
            <StatusChip tone="warning" label={t("explore.offlineBadge")} />
          </View>
        ) : null}
      </View>

      {!endpointCoords ? (
        <StateBanner
          testID="transit-coords-unavailable-banner"
          tone="info"
          title={t("plan.transitCoordsUnavailableTitle")}
          message={t("plan.transitCoordsUnavailableBody")}
        />
      ) : null}

      {anyFallback ? (
        <StateBanner
          testID="transit-offline-fallback-banner"
          tone="warning"
          title={t("plan.transitOfflineFallbackTitle")}
          message={t("plan.transitOfflineFallbackBody")}
        />
      ) : null}

      {errorMessage ? (
        <StateBanner
          testID="transit-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={errorMessage}
        />
      ) : null}

      {options.map((opt, idx) => {
        const optId = String(opt.option_id ?? `opt-${idx + 1}`);
        const isSelected = selectedOptionId === optId;
        const segments = (Array.isArray(opt.segments) ? opt.segments : []) as Record<
          string,
          unknown
        >[];
        const waypoints = segments.flatMap((seg) =>
          Array.isArray(seg.waypoints) ? (seg.waypoints as Record<string, unknown>[]) : []
        );
        const layoverMinutes = waypoints.reduce(
          (sum, wp) => sum + (typeof wp.layover_minutes === "number" ? wp.layover_minutes : 0),
          0
        );
        const buffer =
          typeof opt.door_to_door_buffer_minutes === "number"
            ? opt.door_to_door_buffer_minutes
            : 0;
        const liveEstimate = estimatesByOption[optId];
        const displayedDuration = liveEstimate
          ? liveEstimate.durationMinutes + layoverMinutes + buffer
          : computeTransitOptionDoorToDoorMinutes(opt);
        const groupMinor = computeTransitOptionGroupMinor(opt, normalizedPlan.expectedTravelers);
        const unitMinor = typeof opt.estimated_minor === "string" ? opt.estimated_minor : null;
        const pricingBasis = String(opt.pricing_basis ?? "PER_PERSON");

        return (
          <SectionCard
            key={optId}
            title={String(opt.label ?? `Option ${idx + 1}`)}
            testID={`transit-option-card-${optId}`}
          >
            <View style={styles.chipRow}>
              <StatusChip tone="info" label={String(opt.mode ?? "TRAIN")} />
              {isSelected ? (
                <StatusChip
                  testID={`transit-selected-badge-${optId}`}
                  tone="success"
                  label={t("plan.transitSelectedBadge")}
                />
              ) : null}
              {liveEstimate ? (
                <StatusChip
                  testID={`transit-source-chip-${optId}`}
                  tone={liveEstimate.isFallback ? "warning" : "info"}
                  label={humanizeCode(liveEstimate.sourceType)}
                />
              ) : null}
            </View>

            {/* 4 mandatory BR-04.8 comparison criteria */}
            <ScalableText
              testID={`transit-cost-${optId}`}
              softBreak
              style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}
            >
              {`${t("plan.transitCriteriaCost")}: ${
                opt.included_in_main_ticket
                  ? t("explore.transitIncludedLabel")
                  : groupMinor !== null && unitMinor !== null && groupMinor !== unitMinor
                    ? `${safeFormatMinor(groupMinor, tripCurrency)} (${safeFormatMinor(unitMinor, tripCurrency)} ${humanizeCode(pricingBasis)})`
                    : safeFormatMinor(groupMinor, tripCurrency)
              }`}
            </ScalableText>
            <ScalableText
              testID={`transit-duration-${optId}`}
              softBreak
              style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}
            >
              {`${t("plan.transitCriteriaDuration")}: ${displayedDuration} min${
                liveEstimate ? ` (${liveEstimate.distanceKm} km)` : ""
              }`}
            </ScalableText>
            <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
              {`${t("plan.transitCriteriaComfort")}: ${Math.max(0, segments.length - 1)} transfer(s), ${buffer} min door-to-door buffer`}
            </ScalableText>
            <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
              {`${t("plan.transitCriteriaOvernight")}: ${humanizeCode(String(opt.overnight_kind ?? "NONE"))} (${typeof opt.overnight_nights === "number" ? opt.overnight_nights : 0} night)`}
            </ScalableText>

            {waypoints.length > 0 ? (
              <View testID={`transit-waypoints-${optId}`} style={styles.subItem}>
                <ScalableText style={[styles.itemTitle, { fontSize: metrics.captionFontSize }]}>
                  {t("plan.transitWaypointsLabel")}
                </ScalableText>
                {waypoints.map((wp, wpIdx) => (
                  <ScalableText
                    key={String(wp.waypoint_id ?? wpIdx)}
                    softBreak
                    style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
                  >
                    {`${String(wp.city_code ?? "")} (${String(wp.country_code ?? "")}) · layover ${typeof wp.layover_minutes === "number" ? wp.layover_minutes : 0} min${wp.transit_hotel_night ? " · transit hotel" : ""}`}
                  </ScalableText>
                ))}
              </View>
            ) : null}

            {liveEstimate ? (
              <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                {liveEstimate.attributionText}
              </ScalableText>
            ) : null}

            <View style={styles.actionsStack}>
              <ActionButton
                testID={`transit-estimate-button-${optId}`}
                variant="secondary"
                label={
                  estimatingOptionId === optId
                    ? t("plan.transitEstimating")
                    : t("plan.transitEstimateButton")
                }
                disabled={!endpointCoords || estimatingOptionId !== null}
                loading={estimatingOptionId === optId}
                onPress={() => {
                  void handleEstimateOption(opt);
                }}
              />
              <ActionButton
                testID={`transit-select-button-${optId}`}
                label={t("plan.transitSelectOptionButton")}
                disabled={isSelected || selectingOptionId !== null}
                loading={selectingOptionId === optId}
                onPress={() => {
                  void handleSelectOption(opt);
                }}
              />
            </View>
          </SectionCard>
        );
      })}

      {onBack ? (
        <ActionButton
          testID="transit-back-button"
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
    color: colors.textSecondary,
  },
  bodyText: {
    color: colors.textPrimary,
  },
  metaText: {
    color: colors.textSecondary,
  },
  actionsStack: {
    gap: spacing.sm,
  },
});
