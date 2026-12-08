import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import { normalizeCityKey, StatusChip } from "@/features/r1_1/shared";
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

const CITY_CODE_ALIAS_TO_KEY: Readonly<Record<string, string>> = {
  TYO: "tokyo",
  NRT: "tokyo",
  HND: "tokyo",
  OSA: "osaka",
  KIX: "osaka",
  KYO: "kyoto",
  HAN: "ha noi",
  SGN: "ho chi minh",
  DAD: "da nang",
  NYC: "new york",
  JFK: "new york",
  BOS: "boston",
  LON: "london",
  PAR: "paris",
  SEL: "seoul",
  SIN: "singapore",
  BKK: "bangkok",
};

function resolveLegCityKey(cityCode: string): string {
  const upper = cityCode.trim().toUpperCase();
  return CITY_CODE_ALIAS_TO_KEY[upper] ?? normalizeCityKey(cityCode);
}

function formatOpeningHours(value: unknown): string | null {
  if (!value) {
    return null;
  }
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "object") {
    const rec = value as Record<string, unknown>;
    if (typeof rec.summary === "string") {
      return rec.summary;
    }
    if (typeof rec.raw === "string") {
      return rec.raw;
    }
    return Object.entries(rec)
      .map(([k, v]) => `${k}: ${String(v)}`)
      .join(", ");
  }
  return null;
}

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

  const [wishlistItems, setWishlistItems] = useState<readonly VisibleEntityOverlay[]>([]);
  const [places, setPlaces] = useState<readonly VisibleEntityOverlay[]>([]);
  const [plan, setPlan] = useState<VisibleEntityOverlay | null>(null);
  const [loading, setLoading] = useState(true);
  const [actionError, setActionError] = useState<string | null>(null);

  const [selectedLegId, setSelectedLegId] = useState<string | null>(null);
  const [expandDayTrip, setExpandDayTrip] = useState(false);
  const [hoursDraftById, setHoursDraftById] = useState<Record<string, string>>({});

  useEffect(() => {
    if (sessionPhase === "CHECKING") {
      return;
    }
    let cancelled = false;
    setLoading(true);
    void Promise.all([loadTripWishlist(tripId), loadLocalPlaces(), loadTripPlan(tripId)])
      .then(([items, loadedPlaces, loadedPlan]) => {
        if (!cancelled) {
          setWishlistItems(items);
          setPlaces(loadedPlaces);
          setPlan(loadedPlan);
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
  }, [loadLocalPlaces, loadTripPlan, loadTripWishlist, localDataRevision, sessionPhase, t, tripId]);

  const placeById = new Map<string, VisibleEntityOverlay>();
  for (const p of places) {
    placeById.set(p.id, p);
  }

  const legs = (
    plan && Array.isArray(plan.data.legs) ? plan.data.legs : []
  ) as Record<string, unknown>[];
  const dayTrips = (
    plan && Array.isArray(plan.data.day_trips) ? plan.data.day_trips : []
  ) as Record<string, unknown>[];

  const selectedLeg = selectedLegId
    ? (legs.find((l) => String(l.leg_id ?? "") === selectedLegId) ?? null)
    : null;
  const activeCityKey = selectedLeg ? resolveLegCityKey(String(selectedLeg.city_code ?? "")) : null;
  const attachedDayTripCityKeys = new Set<string>(
    selectedLeg
      ? dayTrips
          .filter((dt) => String(dt.base_leg_id ?? "") === String(selectedLeg.leg_id ?? ""))
          .map((dt) => resolveLegCityKey(String(dt.city_code ?? "")))
      : []
  );

  const filteredItems = wishlistItems.filter((item) => {
    if (!selectedLeg || !activeCityKey) {
      return true;
    }
    const placeId = typeof item.data.place_id === "string" ? item.data.place_id : "";
    const resolvedPlace = placeById.get(placeId);
    const embeddedPlace =
      item.data.place && typeof item.data.place === "object"
        ? (item.data.place as Record<string, unknown>)
        : null;
    const itemCityKey = normalizeCityKey(
      String(
        item.data.city_key ??
          resolvedPlace?.data.city_key ??
          resolvedPlace?.data.city ??
          embeddedPlace?.city_key ??
          embeddedPlace?.city ??
          ""
      )
    );
    if (itemCityKey === activeCityKey) {
      return true;
    }
    if (expandDayTrip) {
      if (attachedDayTripCityKeys.size === 0 || attachedDayTripCityKeys.has(itemCityKey)) {
        return true;
      }
      // Also surface any outside-city day-trip candidate when Day-Trip expansion is enabled
      return true;
    }
    return false;
  });

  const handleTogglePriority = async (item: VisibleEntityOverlay): Promise<void> => {
    setActionError(null);
    const nextPriority = item.data.priority === "MUST_GO" ? "BACKUP" : "MUST_GO";
    try {
      await queueR11CommandLocalFirst({
        commandType: "wishlist.upsert",
        entityType: "wishlist_item",
        entityId: item.id,
        tripId,
        payload: {
          trip_id: tripId,
          place_id: item.data.place_id,
          city_key: item.data.city_key ?? "",
          priority: nextPriority,
          notes: item.data.notes ?? "",
        },
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  };

  const handleSaveHoursOverride = async (item: VisibleEntityOverlay): Promise<void> => {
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
          wishlist_item_id: item.id,
          opening_hours_override: { summary: draftText },
        },
      });
      setHoursDraftById((prev) => ({ ...prev, [item.id]: "" }));
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  };

  const handleRemoveItem = async (item: VisibleEntityOverlay): Promise<void> => {
    setActionError(null);
    try {
      await queueR11CommandLocalFirst({
        commandType: "wishlist.remove",
        entityType: "wishlist_item",
        entityId: item.id,
        tripId,
        payload: { wishlist_item_id: item.id },
      });
    } catch (error) {
      setActionError(error instanceof Error ? error.message : t("shell.errorTitle"));
    }
  };

  return (
    <AdaptiveScreenContainer testID="trip-wishlist-screen">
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
              variant={selectedLegId === null ? "primary" : "secondary"}
              label={t("places.filterAllCities")}
              onPress={() => setSelectedLegId(null)}
            />
            {legs.map((leg, idx) => {
              const legId = String(leg.leg_id ?? `leg-${idx + 1}`);
              const cityCode = String(leg.city_code ?? "");
              return (
                <ActionButton
                  key={legId}
                  testID={`wishlist-filter-leg-${legId}`}
                  variant={selectedLegId === legId ? "primary" : "secondary"}
                  label={`${cityCode} (Day ${String(leg.start_day ?? idx + 1)}–${String(leg.end_day ?? idx + 1)})`}
                  onPress={() => setSelectedLegId(legId)}
                />
              );
            })}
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
            {selectedLegId !== null && !expandDayTrip ? (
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
            formatOpeningHours(item.data.opening_hours_override) ??
            formatOpeningHours(resolvedPlace?.data.opening_hours) ??
            formatOpeningHours(embeddedPlace?.opening_hours);
          const assignments = Array.isArray(item.data.leg_assignments)
            ? (item.data.leg_assignments as Record<string, unknown>[])
            : [];
          const hasScheduled = assignments.some((a) => a.status === "SCHEDULED");
          const itemCityKey = normalizeCityKey(
            String(item.data.city_key ?? resolvedPlace?.data.city_key ?? city)
          );
          const matchingLegIds = legs
            .filter((l) => resolveLegCityKey(String(l.city_code ?? "")) === itemCityKey)
            .map((l) => String(l.leg_id ?? ""));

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
                  <StatusChip tone="success" label={t("places.scheduledBadge")} />
                ) : null}
                <SyncStatusBadge status={mapSyncBadgeToStatus(item.syncBadge)} />
              </View>

              <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
                {`${city}${country ? `, ${country}` : ""}`}
              </ScalableText>

              {matchingLegIds.length > 0 ? (
                <ScalableText
                  testID={`wishlist-shared-legs-${item.id}`}
                  softBreak
                  style={[styles.metaText, { fontSize: metrics.captionFontSize }]}
                >
                  {`Shared across legs: ${matchingLegIds.join(", ")}`}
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
