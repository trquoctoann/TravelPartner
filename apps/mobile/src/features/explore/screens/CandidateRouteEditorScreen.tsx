import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import {
  evaluateCandidateRouteLocally,
  humanizeCode,
  safeFormatMinor,
  StatusChip,
} from "@/features/r1_1/shared";
import { setPendingStructureDraft } from "@/features/r1_1/structureDraftBridge";
import {
  CURRENCY_REGISTRY_VERSION,
  normalizeCostCategory,
} from "@/features/r1_1/wireNormalizers";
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

export interface CandidateRouteEditorScreenProps {
  readonly tripId: string;
  readonly routeId: string;
  readonly onOpenStructurePreview?: () => void;
  readonly onCompareRoutes?: () => void;
  readonly onBack?: () => void;
}

export function CandidateRouteEditorScreen({
  tripId,
  routeId,
  onOpenStructurePreview,
  onCompareRoutes,
  onBack,
}: CandidateRouteEditorScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    sessionPhase,
    trips,
    isOffline,
    localDataRevision,
    loadCandidateRoute,
    queueR11CommandLocalFirst,
  } = useAppRuntime();

  const trip = trips.find((item) => item.id === tripId) ?? null;
  const tripCurrency = trip?.baseCurrency ?? "USD";

  const [route, setRoute] = useState<VisibleEntityOverlay | null>(null);
  const [loading, setLoading] = useState(true);
  const [actionError, setActionError] = useState<string | null>(null);

  const [titleInput, setTitleInput] = useState("");
  const [totalDaysInput, setTotalDaysInput] = useState("5");
  const [travelersInput, setTravelersInput] = useState("1");

  const [insertCity, setInsertCity] = useState("OSA");
  const [insertCountry, setInsertCountry] = useState("JP");
  const [insertTimezone, setInsertTimezone] = useState("Asia/Tokyo");
  const [insertNights, setInsertNights] = useState("2");

  const [dayTripBaseStop, setDayTripBaseStop] = useState("");
  const [dayTripCity, setDayTripCity] = useState("NARA");
  const [dayTripCountry, setDayTripCountry] = useState("JP");
  const [dayTripEstimate, setDayTripEstimate] = useState("5000");

  const [costCategory, setCostCategory] = useState("MAIN_TICKET");
  const [costAmountMinor, setCostAmountMinor] = useState("10000");
  const [costCurrency, setCostCurrency] = useState(tripCurrency);
  const [costFxRate, setCostFxRate] = useState("1");

  const hasLoadedRef = React.useRef(false);

  useEffect(() => {
    if (sessionPhase === "CHECKING") {
      return;
    }
    let cancelled = false;
    if (!hasLoadedRef.current) {
      setLoading(true);
    }
    void loadCandidateRoute(routeId)
      .then((item) => {
        if (!cancelled) {
          hasLoadedRef.current = true;
          setRoute(item);
          if (item) {
            setTitleInput(String(item.data.title ?? ""));
            setTotalDaysInput(String(item.data.total_days ?? 1));
            setTravelersInput(String(item.data.expected_travelers ?? 1));
            const stops = Array.isArray(item.data.main_stops) ? item.data.main_stops : [];
            if (stops.length > 0) {
              const first = stops[0] as Record<string, unknown>;
              setDayTripBaseStop(String(first.stop_key ?? first.stop_id ?? ""));
            }
          }
          setLoading(false);
        }
      })
      .catch(() => {
        if (!cancelled) {
          hasLoadedRef.current = true;
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [loadCandidateRoute, localDataRevision, routeId, sessionPhase]);

  if (loading) {
    return (
      <AdaptiveScreenContainer testID="route-editor-loading-screen">
        <SectionCard>
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("common.loading")}
          </ScalableText>
        </SectionCard>
      </AdaptiveScreenContainer>
    );
  }

  if (!route) {
    return (
      <AdaptiveScreenContainer testID="route-editor-not-found-screen">
        <StateBanner
          testID="route-editor-not-found-banner"
          tone="warning"
          title={t("explore.editorNotFoundTitle")}
          message={t("explore.editorNotFoundBody")}
          actionLabel={onBack ? t("common.back") : undefined}
          onAction={onBack}
        />
      </AdaptiveScreenContainer>
    );
  }

  const summary = evaluateCandidateRouteLocally(route.data, tripCurrency);
  const isAnchor = route.data.is_anchor === true;
  const stops = (Array.isArray(route.data.main_stops) ? route.data.main_stops : []) as Record<
    string,
    unknown
  >[];
  const transits = (Array.isArray(route.data.transits) ? route.data.transits : []) as Record<
    string,
    unknown
  >[];
  const dayTrips = (Array.isArray(route.data.day_trips) ? route.data.day_trips : []) as Record<
    string,
    unknown
  >[];
  const costLines = (Array.isArray(route.data.cost_lines) ? route.data.cost_lines : []) as Record<
    string,
    unknown
  >[];

  const launchStructuralPreview = (command: Record<string, unknown>, label: string): void => {
    setPendingStructureDraft({
      targetKind: "candidate_route",
      tripId,
      entityId: route.id,
      command,
      summaryLabel: label,
    });
    onOpenStructurePreview?.();
  };

  const handleSaveMeta = async (): Promise<void> => {
    setActionError(null);
    const days = Number.parseInt(totalDaysInput.trim(), 10);
    const travelers = Number.parseInt(travelersInput.trim(), 10);
    if (!titleInput.trim() || !Number.isInteger(days) || days < 1 || !Number.isInteger(travelers) || travelers < 1) {
      setActionError(t("explore.validationRequired"));
      return;
    }
    try {
      await queueR11CommandLocalFirst({
        commandType: "route.update_meta",
        entityType: "candidate_route",
        entityId: route.id,
        tripId,
        payload: {
          title: titleInput.trim(),
          total_days: days,
          expected_travelers: travelers,
        },
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  };

  const handleUpdateStopEstimate = async (stopKey: string, currentNights: number): Promise<void> => {
    setActionError(null);
    try {
      await queueR11CommandLocalFirst({
        commandType: "route.stop.update_details",
        entityType: "candidate_route",
        entityId: route.id,
        tripId,
        payload: {
          stop_key: stopKey,
          nights: currentNights,
          estimated_minor: currentNights === 0 ? "0" : "20000",
        },
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  };

  const handleMarkTransitSpecified = async (transit: Record<string, unknown>): Promise<void> => {
    setActionError(null);
    const transitKey = String(transit.transit_key ?? transit.transit_id ?? "");
    try {
      await queueR11CommandLocalFirst({
        commandType: "route.transit.upsert",
        entityType: "candidate_route",
        entityId: route.id,
        tripId,
        payload: {
          transit_key: transitKey,
          status: "SPECIFIED",
          estimated_minor: String(transit.estimated_minor ?? "5000"),
          estimated_duration_minutes:
            typeof transit.estimated_duration_minutes === "number"
              ? transit.estimated_duration_minutes
              : 120,
          overnight_kind: String(transit.overnight_kind ?? "NONE"),
          overnight_nights: typeof transit.overnight_nights === "number" ? transit.overnight_nights : 0,
          included_in_main_ticket: Boolean(transit.included_in_main_ticket),
        },
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  };

  const handleAddDayTrip = async (): Promise<void> => {
    setActionError(null);
    const baseStop = dayTripBaseStop.trim();
    const city = dayTripCity.trim().toUpperCase();
    const country = dayTripCountry.trim().toUpperCase();
    if (!baseStop || !city || country.length !== 2) {
      setActionError(t("explore.validationRequired"));
      return;
    }
    try {
      const existingDtKeys = new Set(
        dayTrips.map((d) => String(d.day_trip_key ?? d.day_trip_id ?? ""))
      );
      let dtSeq = dayTrips.length + 1;
      while (existingDtKeys.has(`dt-${city.toLowerCase()}-${dtSeq}`)) {
        dtSeq += 1;
      }
      await queueR11CommandLocalFirst({
        commandType: "route.day_trip.upsert",
        entityType: "candidate_route",
        entityId: route.id,
        tripId,
        payload: {
          day_trip_key: `dt-${city.toLowerCase()}-${dtSeq}`,
          base_stop_key: baseStop,
          city_code: city,
          country_code: country,
          estimated_minor: /^\d+$/.test(dayTripEstimate.trim()) ? dayTripEstimate.trim() : "0",
          notes: "",
        },
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  };

  const handleAddCostLine = async (): Promise<void> => {
    setActionError(null);
    const currency = costCurrency.trim().toUpperCase();
    const minor = costAmountMinor.trim();
    const rate = costFxRate.trim() || "1";
    const rawCat = costCategory.trim();
    if (!rawCat || currency.length !== 3 || !/^\d+$/.test(minor)) {
      setActionError(t("explore.validationRequired"));
      return;
    }
    const normalizedCategory = normalizeCostCategory(rawCat);
    const existingLineKeys = new Set(
      costLines.map((l) => String(l.line_key ?? l.cost_line_id ?? ""))
    );
    let lineSeq = costLines.length + 1;
    while (existingLineKeys.has(`line-${lineSeq}`)) {
      lineSeq += 1;
    }
    const lineKey = `line-${lineSeq}`;
    const isSameCurrency = currency === tripCurrency;
    try {
      await queueR11CommandLocalFirst({
        commandType: "route.cost_line.upsert",
        entityType: "candidate_route",
        entityId: route.id,
        tripId,
        payload: {
          line_key: lineKey,
          level: "TRIP_LEVEL",
          source_ref_id: "trip",
          category: normalizedCategory,
          unit_basis: "GROUP_FLAT",
          unit_amount_minor: minor,
          unit_currency: currency,
          currency_registry_version: CURRENCY_REGISTRY_VERSION,
          included_in_main_ticket: false,
          notes: rawCat.toUpperCase() === normalizedCategory ? "" : rawCat,
          fx_snapshot: {
            snapshot_key: `fx-${lineKey}-${Date.now()}`,
            base_currency: currency,
            quote_currency: tripCurrency,
            rate: isSameCurrency ? "1" : rate,
            source_type: isSameCurrency ? "PROVIDER_REFERENCE" : "MANUAL_OVERRIDE",
            source_ref: isSameCurrency ? "identity" : "user-entered",
            observed_at_utc: new Date().toISOString(),
            rounding_mode: "ROUND_HALF_EVEN",
            currency_registry_version: CURRENCY_REGISTRY_VERSION,
          },
        },
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  };

  const handleRemoveCostLine = async (lineKey: string): Promise<void> => {
    setActionError(null);
    try {
      await queueR11CommandLocalFirst({
        commandType: "route.cost_line.remove",
        entityType: "candidate_route",
        entityId: route.id,
        tripId,
        payload: { line_key: lineKey },
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  };

  return (
    <AdaptiveScreenContainer testID="route-editor-screen">
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("explore.editorHeading")}
        </ScalableText>
        <View style={styles.chipRow}>
          {isAnchor ? (
            <StatusChip tone="info" label={t("explore.anchorBadge")} />
          ) : null}
          <StatusChip
            testID="route-editor-completeness-chip"
            tone={summary.validation.is_complete_for_standard_finalize ? "success" : "warning"}
            label={
              summary.validation.is_complete_for_standard_finalize
                ? t("explore.completeBadge")
                : t("explore.incompleteBadge")
            }
          />
          <SyncStatusBadge status={mapSyncBadgeToStatus(route.syncBadge)} />
          {isOffline ? <StatusChip tone="warning" label={t("explore.offlineBadge")} /> : null}
        </View>
      </View>

      {actionError ? (
        <StateBanner
          testID="route-editor-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={actionError}
        />
      ) : null}

      <SectionCard title={t("explore.metaSectionTitle")} testID="route-editor-meta-card">
        <FormField
          testID="route-editor-title-input"
          label={t("explore.routeTitleLabel")}
          value={titleInput}
          onChangeText={setTitleInput}
        />
        <FormField
          testID="route-editor-days-input"
          label={t("explore.totalDaysLabel")}
          keyboardType="number-pad"
          value={totalDaysInput}
          onChangeText={setTotalDaysInput}
        />
        <FormField
          testID="route-editor-travelers-input"
          label={t("explore.travelersLabel")}
          keyboardType="number-pad"
          value={travelersInput}
          onChangeText={setTravelersInput}
        />
        <ActionButton
          testID="route-editor-save-meta"
          label={t("explore.saveMetaButton")}
          onPress={() => {
            void handleSaveMeta();
          }}
        />
      </SectionCard>

      <SectionCard title={t("explore.validationSectionTitle")} testID="route-editor-validation-card">
        <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
          {`${t("explore.groupTotalLabel")}: ${safeFormatMinor(summary.rollup.groupTotalMinor, tripCurrency)}`}
        </ScalableText>
        <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
          {`${t("explore.perPersonLabel")}: ${safeFormatMinor(summary.rollup.perPersonMinor, tripCurrency)} · ${t("explore.perPersonPerDayLabel")}: ${safeFormatMinor(summary.rollup.perPersonPerDayMinor, tripCurrency)}`}
        </ScalableText>
        {summary.validation.structural_errors.map((err) => (
          <ScalableText key={err} softBreak style={[styles.errorText, { fontSize: metrics.captionFontSize }]}>
            {humanizeCode(err)}
          </ScalableText>
        ))}
        {summary.validation.completeness_issues.map((issue) => (
          <ScalableText key={issue} softBreak style={[styles.warningText, { fontSize: metrics.captionFontSize }]}>
            {`${t("explore.missingItemsPrefix")}: ${humanizeCode(issue)}`}
          </ScalableText>
        ))}
        {summary.validation.country_reentry_warnings.map((warn) => (
          <ScalableText key={warn} softBreak style={[styles.warningText, { fontSize: metrics.captionFontSize }]}>
            {humanizeCode(warn)}
          </ScalableText>
        ))}
      </SectionCard>

      <SectionCard title={t("explore.stopsSectionTitle")} testID="route-editor-stops-card">
        {stops.map((stop, idx) => {
          const stopKey = String(stop.stop_key ?? stop.stop_id ?? `stop-${idx + 1}`);
          const cityCode = String(stop.city_code ?? "");
          const countryCode = String(stop.country_code ?? "");
          const nights = typeof stop.nights === "number" ? stop.nights : 0;
          const nextStop = idx + 1 < stops.length ? (stops[idx + 1] ?? null) : null;
          const canMergeNext =
            nextStop !== null &&
            String(nextStop.city_code ?? "").toUpperCase() === cityCode.toUpperCase();

          return (
            <View key={stopKey} style={styles.subItem} testID={`route-stop-row-${stopKey}`}>
              <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                {`${idx + 1}. ${cityCode} (${countryCode}) — ${nights} night(s)`}
              </ScalableText>
              {nights === 0 ? (
                <StatusChip
                  testID={`route-stop-zero-night-${stopKey}`}
                  tone="info"
                  label={t("explore.zeroNightNotice")}
                />
              ) : null}
              <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                {`Estimate: ${safeFormatMinor(stop.estimated_minor as string | null, tripCurrency)} · TZ: ${String(stop.timezone ?? "UTC")}`}
              </ScalableText>
              <View style={styles.actionsStack}>
                <ActionButton
                  testID={`route-stop-quick-estimate-${stopKey}`}
                  variant="secondary"
                  label={t("explore.saveStopDetailsButton")}
                  onPress={() => {
                    void handleUpdateStopEstimate(stopKey, nights);
                  }}
                />
                {idx > 0 ? (
                  <ActionButton
                    testID={`route-stop-move-up-${stopKey}`}
                    variant="secondary"
                    label={t("explore.moveUpButton")}
                    onPress={() => {
                      const ids = stops.map((s, i) => String(s.stop_key ?? s.stop_id ?? `stop-${i + 1}`));
                      const swapped = [...ids];
                      const prev = swapped[idx - 1]!;
                      swapped[idx - 1] = swapped[idx]!;
                      swapped[idx] = prev;
                      launchStructuralPreview(
                        { type: "CandidateReorderStops", ordered_stop_keys: swapped },
                        `Reorder ${cityCode}`
                      );
                    }}
                  />
                ) : null}
                {canMergeNext && nextStop ? (
                  <ActionButton
                    testID={`route-stop-merge-${stopKey}`}
                    variant="secondary"
                    label={t("explore.mergeAdjacentButton")}
                    onPress={() => {
                      const secondKey = String(nextStop.stop_key ?? nextStop.stop_id ?? "");
                      launchStructuralPreview(
                        {
                          type: "CandidateMergeAdjacentStops",
                          first_stop_key: stopKey,
                          second_stop_key: secondKey,
                        },
                        `Merge ${cityCode}`
                      );
                    }}
                  />
                ) : null}
                {stops.length > 1 ? (
                  <ActionButton
                    testID={`route-stop-remove-${stopKey}`}
                    variant="danger"
                    label={t("explore.removeStopButton")}
                    onPress={() => {
                      launchStructuralPreview(
                        { type: "CandidateRemoveStop", stop_key: stopKey },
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
          testID="route-insert-city-input"
          label={t("explore.firstCityLabel")}
          autoCapitalize="characters"
          value={insertCity}
          onChangeText={setInsertCity}
        />
        <FormField
          testID="route-insert-country-input"
          label={t("explore.firstCountryLabel")}
          autoCapitalize="characters"
          value={insertCountry}
          onChangeText={setInsertCountry}
        />
        <FormField
          testID="route-insert-timezone-input"
          label={t("explore.firstTimezoneLabel")}
          value={insertTimezone}
          onChangeText={setInsertTimezone}
        />
        <FormField
          testID="route-insert-nights-input"
          label={t("explore.stopNightsLabel")}
          keyboardType="number-pad"
          value={insertNights}
          onChangeText={setInsertNights}
        />
        <ActionButton
          testID="route-insert-stop-preview-button"
          label={t("explore.addStopButton")}
          onPress={() => {
            const nights = Math.max(0, Number.parseInt(insertNights.trim(), 10) || 0);
            const existingStopKeys = new Set(
              stops.map((s) => String(s.stop_key ?? s.stop_id ?? ""))
            );
            let stopSeq = stops.length + 1;
            while (existingStopKeys.has(`stop-${stopSeq}`)) {
              stopSeq += 1;
            }
            const newStopKey = `stop-${stopSeq}`;
            launchStructuralPreview(
              {
                type: "CandidateInsertStop",
                insert_index: stops.length,
                stop: {
                  stop_key: newStopKey,
                  city_code: insertCity.trim().toUpperCase() || "OSA",
                  country_code: insertCountry.trim().toUpperCase() || "JP",
                  timezone: insertTimezone.trim() || "Asia/Tokyo",
                  nights,
                  estimated_minor: nights === 0 ? "0" : "15000",
                  overlap_lodging_minor: "0",
                  notes: "",
                },
              },
              `Insert ${insertCity.trim().toUpperCase() || "OSA"}`
            );
          }}
        />
      </SectionCard>

      <SectionCard title={t("explore.transitsSectionTitle")} testID="route-editor-transits-card">
        {transits.length === 0 ? (
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("explore.transitEmpty")}
          </ScalableText>
        ) : (
          transits.map((tr, idx) => {
            const transitKey = String(tr.transit_key ?? tr.transit_id ?? `tr-${idx + 1}`);
            const fromKey = String(tr.from_stop_key ?? tr.from_stop_id ?? "");
            const toKey = String(tr.to_stop_key ?? tr.to_stop_id ?? "");
            const status = String(tr.status ?? "UNSPECIFIED");
            return (
              <View key={transitKey} style={styles.subItem} testID={`route-transit-row-${transitKey}`}>
                <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                  {`${fromKey} -> ${toKey} (${status})`}
                </ScalableText>
                <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                  {`Cost: ${safeFormatMinor(tr.estimated_minor as string | null, tripCurrency)} · Overnight: ${String(tr.overnight_kind ?? "NONE")}`}
                </ScalableText>
                <ActionButton
                  testID={`route-transit-specify-${transitKey}`}
                  variant="secondary"
                  label={t("explore.saveTransitButton")}
                  onPress={() => {
                    void handleMarkTransitSpecified(tr);
                  }}
                />
              </View>
            );
          })
        )}
      </SectionCard>

      <SectionCard title={t("explore.dayTripsSectionTitle")} testID="route-editor-daytrips-card">
        {dayTrips.length === 0 ? (
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("explore.dayTripsEmpty")}
          </ScalableText>
        ) : (
          dayTrips.map((dt, idx) => {
            const dtKey = String(dt.day_trip_key ?? dt.day_trip_id ?? `dt-${idx + 1}`);
            return (
              <View key={dtKey} style={styles.subItem} testID={`route-daytrip-row-${dtKey}`}>
                <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                  {`${String(dt.city_code ?? "")} (${String(dt.country_code ?? "")}) from ${String(dt.base_stop_key ?? dt.base_stop_id ?? "")}`}
                </ScalableText>
                <ActionButton
                  testID={`route-daytrip-remove-${dtKey}`}
                  variant="danger"
                  label={t("explore.removeDayTripButton")}
                  onPress={() => {
                    launchStructuralPreview(
                      { type: "CandidateRemoveDayTrip", day_trip_key: dtKey },
                      `Remove day-trip ${String(dt.city_code ?? dtKey)}`
                    );
                  }}
                />
              </View>
            );
          })
        )}
        <FormField
          testID="route-daytrip-city-input"
          label={t("explore.firstCityLabel")}
          autoCapitalize="characters"
          value={dayTripCity}
          onChangeText={setDayTripCity}
        />
        <FormField
          testID="route-daytrip-country-input"
          label={t("explore.firstCountryLabel")}
          autoCapitalize="characters"
          value={dayTripCountry}
          onChangeText={setDayTripCountry}
        />
        <FormField
          testID="route-daytrip-estimate-input"
          label={t("explore.stopEstimateLabel")}
          keyboardType="number-pad"
          value={dayTripEstimate}
          onChangeText={setDayTripEstimate}
        />
        <ActionButton
          testID="route-daytrip-add-button"
          variant="secondary"
          label={t("explore.addDayTripButton")}
          onPress={() => {
            void handleAddDayTrip();
          }}
        />
      </SectionCard>

      <SectionCard title={t("explore.costLinesSectionTitle")} testID="route-editor-costs-card">
        <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
          {`Destination: ${safeFormatMinor(summary.rollup.destinationTotalMinor, tripCurrency)} · Transit: ${safeFormatMinor(summary.rollup.internalTransitTotalMinor, tripCurrency)} · Visa: ${safeFormatMinor(summary.rollup.countryVisaTotalMinor, tripCurrency)} · Trip: ${safeFormatMinor(summary.rollup.tripLevelTotalMinor, tripCurrency)}`}
        </ScalableText>
        {costLines.map((line, idx) => {
          const lineKey = String(line.line_key ?? line.line_id ?? `line-${idx + 1}`);
          return (
            <View key={lineKey} style={styles.subItem} testID={`route-cost-line-${lineKey}`}>
              <ScalableText softBreak style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
                {`${humanizeCode(String(line.level ?? "TRIP_LEVEL"))} — ${humanizeCode(String(line.category ?? ""))}`}
              </ScalableText>
              <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                {safeFormatMinor(
                  line.unit_amount_minor as string | null,
                  String(line.unit_currency ?? tripCurrency)
                )}
              </ScalableText>
              <ActionButton
                testID={`route-cost-line-remove-${lineKey}`}
                variant="danger"
                label={t("explore.removeCostLineButton")}
                onPress={() => {
                  void handleRemoveCostLine(lineKey);
                }}
              />
            </View>
          );
        })}
        <FormField
          testID="route-cost-category-input"
          label={t("explore.costCategoryLabel")}
          value={costCategory}
          onChangeText={setCostCategory}
        />
        <FormField
          testID="route-cost-amount-input"
          label={t("explore.costAmountLabel")}
          keyboardType="number-pad"
          value={costAmountMinor}
          onChangeText={setCostAmountMinor}
        />
        <FormField
          testID="route-cost-currency-input"
          label={t("explore.costCurrencyLabel")}
          autoCapitalize="characters"
          value={costCurrency}
          onChangeText={setCostCurrency}
        />
        <FormField
          testID="route-cost-fx-input"
          label={t("explore.costFxRateLabel")}
          value={costFxRate}
          onChangeText={setCostFxRate}
        />
        <ActionButton
          testID="route-cost-add-button"
          variant="secondary"
          label={t("explore.addCostLineButton")}
          onPress={() => {
            void handleAddCostLine();
          }}
        />
      </SectionCard>

      <View style={styles.actionsStack}>
        {onCompareRoutes ? (
          <ActionButton
            testID="route-editor-compare-button"
            label={t("explore.compareRoutesButton")}
            onPress={onCompareRoutes}
          />
        ) : null}
        {onBack ? (
          <ActionButton
            testID="route-editor-back-button"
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
  errorText: {
    color: colors.errorText,
  },
  actionsStack: {
    gap: spacing.sm,
  },
});
