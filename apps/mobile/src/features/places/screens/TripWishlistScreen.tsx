import { useAccountDraftScope, useDraftField } from "@/shared/ui/useAccountDraftScope";
import { withDraftAction } from "@/shared/ui/draftCheckpoint";
import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import { StatusChip } from "@/features/r1_1/shared";
import {
  formatOpeningHoursWire,
  hasScheduledLegAssignment,
  localitiesMatch,
  normalizeTripPlanWire,
  resolveCanonicalCityKey,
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

export interface TripWishlistScreenProps {
  readonly tripId: string;
  readonly onOpenAddPlace?: () => void;
  readonly onBack?: () => void;
}

export function TripWishlistScreen({
  tripId,
  onOpenAddPlace,
  onBack,
}: TripWishlistScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    sessionPhase,
    trips,
    isOffline,
    localDataRevision,
    loadTripWishlist,
    loadLocalPlaces,
    loadTripPlan,
    queueR11CommandLocalFirst,
  } = useAppRuntime();

  const trip = trips.find((item) => item.id === tripId) ?? null;
  const draftOwnership=useAccountDraftScope(useAppRuntime().accountProfile?.accountId,`form:${tripId}:wishlist`,sessionPhase==="AUTHENTICATED"&&Boolean(trip));

  const [wishlistItems, setWishlistItems] = useState<readonly VisibleEntityOverlay[]>([]);
  const [places, setPlaces] = useState<readonly VisibleEntityOverlay[]>([]);
  const [plan, setPlan] = useState<VisibleEntityOverlay | null>(null);
  const [loading, setLoading] = useState(true);
  const [actionError, setActionError] = useState<string | null>(null);

  const [selectedLegKey, setSelectedLegKey] = useDraftField<string | null>(draftOwnership,"selectedLegKey",null);
  const [expandDayTrip, setExpandDayTrip] = useDraftField(draftOwnership,"expandDayTrip",false);
  const [hoursDraftById, setHoursDraftById] = useDraftField<Record<string, string>>(draftOwnership,"hoursDraftById",{});

  const hasLoadedRef = React.useRef(false);

  useEffect(() => {
    if (sessionPhase === "CHECKING") {
      return;
    }
    let cancelled = false;
    if (!hasLoadedRef.current) {
      setLoading(true);
    }
    void Promise.all([loadTripWishlist(tripId), loadLocalPlaces(), loadTripPlan(tripId)])
      .then(([items, loadedPlaces, loadedPlan]) => {
        if (!cancelled) {
          hasLoadedRef.current = true;
          setWishlistItems(items);
          setPlaces(loadedPlaces);
          setPlan(loadedPlan);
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
  }, [loadLocalPlaces, loadTripPlan, loadTripWishlist, localDataRevision, sessionPhase, t, tripId]);

  const placeById = new Map<string, VisibleEntityOverlay>();
  for (const p of places) {
    placeById.set(p.id, p);
  }

  const normalizedPlan = plan ? normalizeTripPlanWire(plan.data) : null;
  const legs = normalizedPlan?.legs ?? [];
  const dayTrips = normalizedPlan?.dayTrips ?? [];

  const selectedLeg = selectedLegKey
    ? (legs.find((l) => l.legKey === selectedLegKey) ?? null)
    : null;
  const attachedDayTrips = selectedLeg
    ? dayTrips.filter((dt) => dt.baseLegKey === selectedLeg.legKey)
    : [];

  const filteredItems = wishlistItems.filter((item) => {
    if (!selectedLeg) {
      return true;
    }
    const placeId = typeof item.data.place_id === "string" ? item.data.place_id : "";
    const resolvedPlace = placeById.get(placeId);
    const embeddedPlace =
      item.data.place && typeof item.data.place === "object"
        ? (item.data.place as Record<string, unknown>)
        : null;
    const itemCityRaw = String(
      item.data.city_key ??
        resolvedPlace?.data.city_key ??
        resolvedPlace?.data.city ??
        embeddedPlace?.city_key ??
        embeddedPlace?.city ??
        ""
    );
    const itemCountry =
      typeof resolvedPlace?.data.country_code === "string"
        ? resolvedPlace.data.country_code
        : typeof embeddedPlace?.country_code === "string"
          ? embeddedPlace.country_code
          : null;

    if (localitiesMatch(selectedLeg.cityCode, selectedLeg.countryCode, itemCityRaw, itemCountry)) {
      return true;
    }
    if (expandDayTrip) {
      if (
        attachedDayTrips.some((dt) =>
          localitiesMatch(dt.cityCode, dt.countryCode, itemCityRaw, itemCountry)
        )
      ) {
        return true;
      }
      // Also surface outside-city day-trip candidates when Day-Trip expansion is enabled
      return true;
    }
    return false;
  });

  const handleTogglePriority = withDraftAction(async (item: VisibleEntityOverlay): Promise<void> => {
    setActionError(null);
    const nextPriority = item.data.priority === "MUST_GO" ? "BACKUP" : "MUST_GO";
    const isCreate = item.version < 1;
    try {
      await queueR11CommandLocalFirst({
        commandType: "wishlist.upsert",
        entityType: "wishlist_item",
        entityId: item.id,
        tripId,
        ...(isCreate ? { baseVersion: 0 } : {}),
        payload: {
          trip_id: tripId,
          place_id: item.data.place_id,
          priority: nextPriority,
          notes: typeof item.data.notes === "string" ? item.data.notes : "",
        },
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  });

  const handleSaveHoursOverride = withDraftAction(async (item: VisibleEntityOverlay): Promise<void> => {
    setActionError(null);
    const draftText = (hoursDraftById[item.id] ?? "").trim();
    if (!draftText) {
      return;
    }
    try {
      await queueR11CommandLocalFirst({
        commandType: "wishlist.override_hours",
        entityType: "wishlist_item",
        entityId: item.id,
        tripId,
        payload: {
          opening_hours_override: { note: draftText },
        },
      });
      setHoursDraftById((prev) => ({ ...prev, [item.id]: "" }));
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  });

  const handleRemoveItem = withDraftAction(async (item: VisibleEntityOverlay): Promise<void> => {
    setActionError(null);
    try {
      await queueR11CommandLocalFirst({
        commandType: "wishlist.remove",
        entityType: "wishlist_item",
        entityId: item.id,
        tripId,
        payload: {},
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  });

  return (
    <AdaptiveScreenContainer testID="trip-wishlist-screen" draftScope={draftOwnership.scope}>
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("places.wishlistHeading")}
        </ScalableText>
        <ScalableText style={[styles.subtitle, { fontSize: metrics.subheadingFontSize }]}>
          {trip ? `${trip.title} — ${t("places.wishlistSubtitle")}` : t("places.wishlistSubtitle")}
        </ScalableText>
        {isOffline ? (
          <View style={styles.chipRow}>
            <StatusChip tone="warning" label={t("explore.offlineBadge")} />
          </View>
        ) : null}
      </View>

      {actionError ? (
        <StateBanner
          testID="wishlist-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={actionError}
        />
      ) : null}

      <View style={styles.actionsStack}>
        {onOpenAddPlace ? (
          <ActionButton
            testID="wishlist-add-place-button"
            label={t("places.searchPlacesButton")}
            onPress={onOpenAddPlace}
          />
        ) : null}
      </View>

      {legs.length > 0 ? (
        <SectionCard testID="wishlist-filter-card">
          <View style={styles.actionsStack}>
            <ActionButton
              testID="wishlist-filter-all"
              variant={selectedLegKey === null ? "primary" : "secondary"}
              label={t("places.filterAllCities")}
              onPress={() => setSelectedLegKey(null)}
            />
            {legs.map((leg) => (
              <ActionButton
                key={leg.legKey}
                testID={`wishlist-filter-leg-${leg.legKey}`}
                variant={selectedLegKey === leg.legKey ? "primary" : "secondary"}
                label={`${leg.cityCode} (Day ${leg.startDay}–${leg.endDay})`}
                onPress={() => setSelectedLegKey(leg.legKey)}
              />
            ))}
            <ActionButton
              testID="wishlist-expand-daytrip-toggle"
              variant={expandDayTrip ? "primary" : "secondary"}
              label={
                expandDayTrip ? t("places.expandDayTripActive") : t("places.expandDayTripOff")
              }
              onPress={() => setExpandDayTrip((prev) => !prev)}
            />
          </View>
        </SectionCard>
      ) : null}

      {loading ? (
        <SectionCard testID="wishlist-loading-card">
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("common.loading")}
          </ScalableText>
        </SectionCard>
      ) : filteredItems.length === 0 ? (
        <SectionCard title={t("places.emptyWishlistTitle")} testID="wishlist-empty-card">
          <ScalableText style={[styles.bodyText, { fontSize: metrics.bodyFontSize }]}>
            {t("places.emptyWishlistBody")}
          </ScalableText>
          <View style={styles.actionsStack}>
            {selectedLegKey !== null && !expandDayTrip ? (
              <ActionButton
                testID="wishlist-empty-expand-daytrip"
                variant="secondary"
                label={t("places.expandDayTripToggle")}
                onPress={() => setExpandDayTrip(true)}
              />
            ) : null}
            {onOpenAddPlace ? (
              <ActionButton
                testID="wishlist-empty-add-manual"
                label={t("places.addManualButton")}
                onPress={onOpenAddPlace}
              />
            ) : null}
          </View>
        </SectionCard>
      ) : (
        filteredItems.map((item) => {
          const placeId = typeof item.data.place_id === "string" ? item.data.place_id : "";
          const resolvedPlace = placeById.get(placeId);
          const embeddedPlace =
            item.data.place && typeof item.data.place === "object"
              ? (item.data.place as Record<string, unknown>)
              : null;
          const displayName = String(
            resolvedPlace?.data.display_name ??
              embeddedPlace?.display_name ??
              item.data.display_name ??
              "Saved place"
          );
          const city = String(
            resolvedPlace?.data.city ?? embeddedPlace?.city ?? item.data.city_key ?? ""
          );
          const country = String(
            resolvedPlace?.data.country_code ?? embeddedPlace?.country_code ?? ""
          );
          const isVerified =
            resolvedPlace?.data.is_verified === true || embeddedPlace?.is_verified === true;
          const isMustGo = item.data.priority === "MUST_GO";
          const effectiveHours =
            formatOpeningHoursWire(item.data.opening_hours_override) ??
            formatOpeningHoursWire(resolvedPlace?.data.opening_hours) ??
            formatOpeningHoursWire(embeddedPlace?.opening_hours);
          const hasScheduled = hasScheduledLegAssignment(item.data.leg_assignments);
          const itemCityKey = resolveCanonicalCityKey(
            String(item.data.city_key ?? resolvedPlace?.data.city_key ?? city),
            country || null
          );
          const matchingLegKeys = legs
            .filter(
              (l) =>
                resolveCanonicalCityKey(l.cityCode, l.countryCode) === itemCityKey &&
                itemCityKey.length > 0
            )
            .map((l) => l.legKey);

          return (
            <SectionCard
              key={item.id}
              title={displayName}
              testID={`wishlist-item-card-${item.id}`}
            >
              <View style={styles.chipRow}>
                <StatusChip
                  testID={`wishlist-priority-badge-${item.id}`}
                  tone={isMustGo ? "info" : "neutral"}
                  label={isMustGo ? t("places.mustGoBadge") : t("places.backupBadge")}
                />
                <StatusChip
                  testID={`wishlist-provenance-badge-${item.id}`}
                  tone={isVerified ? "success" : "warning"}
                  label={isVerified ? t("places.verifiedBadge") : t("places.unverifiedBadge")}
                />
                {hasScheduled ? (
                  <StatusChip
                    testID={`wishlist-scheduled-badge-${item.id}`}
                    tone="success"
                    label={t("places.scheduledBadge")}
                  />
                ) : null}
                <SyncStatusBadge status={mapSyncBadgeToStatus(item.syncBadge)} />
              </View>

              <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
                {`${city}${country ? `, ${country}` : ""}`}
              </ScalableText>

              {matchingLegKeys.length > 0 ? (
                <ScalableText
                  testID={`wishlist-shared-legs-${item.id}`}
                  softBreak
                  style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
                >
                  {`Shared across legs: ${matchingLegKeys.join(", ")}`}
                </ScalableText>
              ) : null}

              {effectiveHours ? (
                <ScalableText
                  testID={`wishlist-hours-${item.id}`}
                  softBreak
                  style={[styles.bodyText, { fontSize: metrics.captionFontSize }]}
                >
                  {`Hours: ${effectiveHours}`}
                </ScalableText>
              ) : null}

              <FormField
                testID={`wishlist-hours-input-${item.id}`}
                label={t("places.overrideHoursLabel")}
                placeholder={t("places.overrideHoursPlaceholder")}
                value={hoursDraftById[item.id] ?? ""}
                onChangeText={(value) => {
                  setHoursDraftById((prev) => ({ ...prev, [item.id]: value }));
                }}
              />

              <View style={styles.actionsStack}>
                <ActionButton
                  testID={`wishlist-save-hours-${item.id}`}
                  variant="secondary"
                  label={t("places.saveHoursButton")}
                  onPress={() => {
                    void handleSaveHoursOverride(item);
                  }}
                />
                <ActionButton
                  testID={`wishlist-toggle-priority-${item.id}`}
                  variant="secondary"
                  label={t("places.togglePriorityButton")}
                  onPress={() => {
                    void handleTogglePriority(item);
                  }}
                />
                <ActionButton
                  testID={`wishlist-remove-${item.id}`}
                  variant="danger"
                  label={t("places.removeWishlistButton")}
                  onPress={() => {
                    void handleRemoveItem(item);
                  }}
                />
              </View>
            </SectionCard>
          );
        })
      )}

      {onBack ? (
        <ActionButton
          testID="wishlist-back-button"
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
