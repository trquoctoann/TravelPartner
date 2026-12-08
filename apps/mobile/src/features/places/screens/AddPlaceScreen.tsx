import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import { haversineMeters, normalizeCityKey, StatusChip } from "@/features/r1_1/shared";
import type {
  DuplicateCandidateResponseDto,
  PlaceCandidateResponseDto,
  PlaceSearchResponseDto,
} from "@/platform/api/errors";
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
import { colors, spacing } from "@/shared/ui/tokens";

export const PLACE_SEARCH_DEBOUNCE_MS = 400;
export const PLACE_SEARCH_MIN_CHARS = 3;

interface PendingDuplicatePrompt {
  readonly kind: "provider_candidate" | "manual_entry";
  readonly displayName: string;
  readonly city: string;
  readonly countryCode: string;
  readonly category: string;
  readonly notes: string;
  readonly latitude: number | null;
  readonly longitude: number | null;
  readonly candidate?: PlaceCandidateResponseDto;
  readonly matches: readonly DuplicateCandidateResponseDto[];
}

export interface AddPlaceScreenProps {
  readonly tripId: string;
  readonly onSaved?: () => void;
  readonly onBack?: () => void;
}

export function AddPlaceScreen({
  tripId,
  onSaved,
  onBack,
}: AddPlaceScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    sessionPhase,
    isOffline,
    localDataRevision,
    loadLocalPlaces,
    searchPlacesOnline,
    queueR11CommandLocalFirst,
  } = useAppRuntime();

  const [cachedPlaces, setCachedPlaces] = useState<readonly VisibleEntityOverlay[]>([]);
  const [queryText, setQueryText] = useState("");
  const [searching, setSearching] = useState(false);
  const [searchResponse, setSearchResponse] = useState<PlaceSearchResponseDto | null>(null);
  const [providerUnavailable, setProviderUnavailable] = useState(false);

  // 100m soft-duplicate prompt state
  const [duplicatePrompt, setDuplicatePrompt] = useState<PendingDuplicatePrompt | null>(null);

  // Manual place fallback form state
  const [manualName, setManualName] = useState("");
  const [manualCity, setManualCity] = useState("");
  const [manualCountry, setManualCountry] = useState("JP");
  const [manualCategory, setManualCategory] = useState("SIGHTSEEING");
  const [manualNotes, setManualNotes] = useState("");
  const [manualLat, setManualLat] = useState("");
  const [manualLon, setManualLon] = useState("");

  const [saving, setSaving] = useState(false);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    if (sessionPhase === "CHECKING") {
      return;
    }
    let cancelled = false;
    void loadLocalPlaces()
      .then((loaded) => {
        if (!cancelled) {
          setCachedPlaces(loaded);
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [loadLocalPlaces, localDataRevision, sessionPhase]);

  // Strict >= 400ms debounced place search with >= 3 character minimum
  useEffect(() => {
    const trimmed = queryText.trim();
    if (trimmed.length < PLACE_SEARCH_MIN_CHARS) {
      setSearchResponse(null);
      setSearching(false);
      setProviderUnavailable(false);
      return;
    }
    if (isOffline) {
      setSearchResponse(null);
      setSearching(false);
      setProviderUnavailable(false);
      return;
    }

    let cancelled = false;
    const timer = setTimeout(() => {
      setSearching(true);
      setProviderUnavailable(false);
      void searchPlacesOnline({ q: trimmed, limit: 8 })
        .then((outcome) => {
          if (cancelled) {
            return;
          }
          if (outcome.ok) {
            setSearchResponse(outcome.data);
            const degraded =
              outcome.data.provider_status === "DISABLED" ||
              outcome.data.provider_status === "CIRCUIT_OPEN" ||
              outcome.data.provider_status === "QUOTA_EXHAUSTED" ||
              outcome.data.provider_status === "UPSTREAM_RATE_LIMITED" ||
              outcome.data.provider_status === "UPSTREAM_UNAVAILABLE";
            setProviderUnavailable(degraded);
          } else {
            setSearchResponse(null);
            setProviderUnavailable(true);
          }
          setSearching(false);
        })
        .catch(() => {
          if (!cancelled) {
            setSearchResponse(null);
            setProviderUnavailable(true);
            setSearching(false);
          }
        });
    }, PLACE_SEARCH_DEBOUNCE_MS);

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [isOffline, queryText, searchPlacesOnline]);

  const addExistingPlaceToWishlist = async (
    placeId: string,
    cityKey: string,
    displayName: string
  ): Promise<void> => {
    setSaving(true);
    setErrorMessage(null);
    try {
      await queueR11CommandLocalFirst({
        commandType: "wishlist.upsert",
        entityType: "wishlist_item",
        tripId,
        baseVersion: 0,
        payload: {
          trip_id: tripId,
          place_id: placeId,
          city_key: cityKey,
          priority: "MUST_GO",
          notes: "",
        },
      });
      setDuplicatePrompt(null);
      setSavedNotice(displayName);
      onSaved?.();
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setSaving(false);
    }
  };

  const createNewPlaceAndAddWishlist = async (params: {
    readonly displayName: string;
    readonly city: string;
    readonly countryCode: string;
    readonly category: string;
    readonly notes: string;
    readonly latitude: number | null;
    readonly longitude: number | null;
    readonly confirmDuplicateOverride: boolean;
    readonly candidate?: PlaceCandidateResponseDto;
  }): Promise<void> => {
    setSaving(true);
    setErrorMessage(null);
    try {
      const cityKey = normalizeCityKey(params.city);
      const { entityId: newPlaceId } = await queueR11CommandLocalFirst({
        commandType: "place.create_manual",
        entityType: "place",
        tripId,
        baseVersion: 0,
        skipAutoSync: true,
        payload: {
          display_name: params.displayName,
          normalized_name: normalizeCityKey(params.displayName),
          city: params.city,
          city_key: cityKey,
          country_code: params.countryCode,
          category: params.category,
          notes: params.notes,
          latitude: params.latitude,
          longitude: params.longitude,
          source_type: params.candidate ? params.candidate.source_type : "MANUAL_USER",
          source_ref: params.candidate ? params.candidate.source_ref : null,
          attribution_text: params.candidate ? params.candidate.attribution_text : "User manual entry",
          is_verified: Boolean(params.candidate),
          confirm_duplicate_override: params.confirmDuplicateOverride,
        },
      });
      await queueR11CommandLocalFirst({
        commandType: "wishlist.upsert",
        entityType: "wishlist_item",
        tripId,
        baseVersion: 0,
        payload: {
          trip_id: tripId,
          place_id: newPlaceId,
          city_key: cityKey,
          priority: "MUST_GO",
          notes: params.notes,
        },
      });
      setDuplicatePrompt(null);
      setManualName("");
      setManualNotes("");
      setSavedNotice(params.displayName);
      onSaved?.();
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setSaving(false);
    }
  };

  const handleSelectSearchItem = async (
    candidate: PlaceCandidateResponseDto,
    duplicateMatches: readonly DuplicateCandidateResponseDto[]
  ): Promise<void> => {
    if (duplicateMatches.length > 0) {
      setDuplicatePrompt({
        kind: "provider_candidate",
        displayName: candidate.display_name,
        city: candidate.city,
        countryCode: candidate.country_code,
        category: candidate.category,
        notes: "",
        latitude: candidate.latitude,
        longitude: candidate.longitude,
        candidate,
        matches: duplicateMatches,
      });
      return;
    }
    await createNewPlaceAndAddWishlist({
      displayName: candidate.display_name,
      city: candidate.city,
      countryCode: candidate.country_code,
      category: candidate.category,
      notes: "",
      latitude: candidate.latitude,
      longitude: candidate.longitude,
      confirmDuplicateOverride: false,
      candidate,
    });
  };

  const handleManualSubmit = async (): Promise<void> => {
    setErrorMessage(null);
    const trimmedName = manualName.trim();
    const trimmedCity = manualCity.trim();
    const countryCode = manualCountry.trim().toUpperCase() || "XX";
    if (!trimmedName || !trimmedCity) {
      setErrorMessage(t("places.manualValidationRequired"));
      return;
    }
    const parsedLat =
      manualLat.trim().length > 0 && Number.isFinite(Number(manualLat.trim()))
        ? Number(manualLat.trim())
        : null;
    const parsedLon =
      manualLon.trim().length > 0 && Number.isFinite(Number(manualLon.trim()))
        ? Number(manualLon.trim())
        : null;

    // Local 100m soft-duplicate detection against cached SQLCipher places
    const normalizedInputName = normalizeCityKey(trimmedName);
    const localDuplicates: DuplicateCandidateResponseDto[] = [];
    for (const cached of cachedPlaces) {
      const cName = normalizeCityKey(String(cached.data.display_name ?? ""));
      const cLat = typeof cached.data.latitude === "number" ? cached.data.latitude : null;
      const cLon = typeof cached.data.longitude === "number" ? cached.data.longitude : null;
      const dist =
        parsedLat !== null && parsedLon !== null && cLat !== null && cLon !== null
          ? haversineMeters(parsedLat, parsedLon, cLat, cLon)
          : null;
      const nameMatches =
        cName.length > 0 &&
        (cName === normalizedInputName ||
          cName.includes(normalizedInputName) ||
          normalizedInputName.includes(cName));
      if (nameMatches && (dist === null || dist <= 100)) {
        const rawSource = String(cached.data.source_type ?? "MANUAL_USER");
        const sourceType: DuplicateCandidateResponseDto["source_type"] =
          rawSource === "PROVIDER_GEOAPIFY" ||
          rawSource === "PROVIDER_PHOTON" ||
          rawSource === "PROVIDER_NOMINATIM" ||
          rawSource === "MANUAL_OVERRIDE"
            ? rawSource
            : "MANUAL_USER";
        localDuplicates.push({
          place_id: cached.id,
          display_name: String(cached.data.display_name ?? ""),
          city: String(cached.data.city ?? ""),
          country_code: String(cached.data.country_code ?? ""),
          distance_meters: dist,
          match_reason: dist !== null ? "PROXIMITY_AND_NAME" : "SAME_CITY_AND_NAME",
          name_similarity: 1.0,
          is_verified: Boolean(cached.data.is_verified),
          source_type: sourceType,
          latitude: cLat,
          longitude: cLon,
        });
      }
    }

    if (localDuplicates.length > 0) {
      setDuplicatePrompt({
        kind: "manual_entry",
        displayName: trimmedName,
        city: trimmedCity,
        countryCode,
        category: manualCategory.trim() || "SIGHTSEEING",
        notes: manualNotes.trim(),
        latitude: parsedLat,
        longitude: parsedLon,
        matches: localDuplicates,
      });
      return;
    }

    await createNewPlaceAndAddWishlist({
      displayName: trimmedName,
      city: trimmedCity,
      countryCode,
      category: manualCategory.trim() || "SIGHTSEEING",
      notes: manualNotes.trim(),
      latitude: parsedLat,
      longitude: parsedLon,
      confirmDuplicateOverride: false,
    });
  };

  const normalizedQuery = normalizeCityKey(queryText);
  const matchingCachedPlaces =
    normalizedQuery.length >= 2
      ? cachedPlaces.filter((p) =>
          normalizeCityKey(
            `${String(p.data.display_name ?? "")} ${String(p.data.city ?? "")}`
          ).includes(normalizedQuery)
        )
      : [];

  return (
    <AdaptiveScreenContainer testID="add-place-screen">
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("places.addPlaceHeading")}
        </ScalableText>
        <ScalableText style={[styles.subtitle, { fontSize: metrics.subheadingFontSize }]}>
          {t("places.addPlaceSubtitle")}
        </ScalableText>
      </View>

      {isOffline ? (
        <StateBanner
          testID="add-place-offline-banner"
          tone="warning"
          title={t("places.offlineSearchTitle")}
          message={t("places.offlineSearchBody")}
        />
      ) : null}

      {providerUnavailable ? (
        <StateBanner
          testID="add-place-provider-unavailable-banner"
          tone="warning"
          title={t("places.providerUnavailableTitle")}
          message={t("places.providerUnavailableBody")}
        />
      ) : null}

      {savedNotice ? (
        <StateBanner
          testID="add-place-saved-banner"
          tone="success"
          title={t("places.savedConfirmationTitle")}
          message={`${savedNotice} — ${t("places.savedConfirmationBody")}`}
        />
      ) : null}

      {errorMessage ? (
        <StateBanner
          testID="add-place-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={errorMessage}
        />
      ) : null}

      {duplicatePrompt ? (
        <SectionCard
          title={t("places.duplicateModalTitle")}
          testID="add-place-duplicate-modal"
        >
          <ScalableText style={[styles.warningText, { fontSize: metrics.bodyFontSize }]}>
            {t("places.duplicateModalBody")}
          </ScalableText>
          {duplicatePrompt.matches.map((match) => (
            <View
              key={match.place_id}
              style={styles.subItem}
              testID={`duplicate-match-${match.place_id}`}
            >
              <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                {`${match.display_name} (${match.city})`}
              </ScalableText>
              {match.distance_meters !== null && match.distance_meters !== undefined ? (
                <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                  {`${Math.round(match.distance_meters)} m away`}
                </ScalableText>
              ) : null}
              <ActionButton
                testID={`duplicate-use-existing-${match.place_id}`}
                label={t("places.useExistingButton")}
                disabled={saving}
                onPress={() => {
                  void addExistingPlaceToWishlist(
                    match.place_id,
                    normalizeCityKey(match.city),
                    match.display_name
                  );
                }}
              />
            </View>
          ))}
          <View style={styles.actionsStack}>
            <ActionButton
              testID="duplicate-create-new-anyway"
              variant="secondary"
              label={t("places.createNewAnywayButton")}
              disabled={saving}
              onPress={() => {
                void createNewPlaceAndAddWishlist({
                  displayName: duplicatePrompt.displayName,
                  city: duplicatePrompt.city,
                  countryCode: duplicatePrompt.countryCode,
                  category: duplicatePrompt.category,
                  notes: duplicatePrompt.notes,
                  latitude: duplicatePrompt.latitude,
                  longitude: duplicatePrompt.longitude,
                  confirmDuplicateOverride: true,
                  candidate: duplicatePrompt.candidate,
                });
              }}
            />
            <ActionButton
              testID="duplicate-cancel-button"
              variant="secondary"
              label={t("common.cancel")}
              disabled={saving}
              onPress={() => setDuplicatePrompt(null)}
            />
          </View>
        </SectionCard>
      ) : null}

      <SectionCard testID="add-place-search-card">
        <FormField
          testID="add-place-search-input"
          label={t("places.searchLabel")}
          placeholder={t("places.searchPlaceholder")}
          value={queryText}
          onChangeText={setQueryText}
        />
        {queryText.trim().length > 0 && queryText.trim().length < PLACE_SEARCH_MIN_CHARS ? (
          <ScalableText style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
            {t("places.searchMinCharsHint")}
          </ScalableText>
        ) : null}
        {searching ? (
          <ScalableText style={[styles.metaText, { fontSize: metrics.bodyFontSize }]}>
            {t("places.searchingLabel")}
          </ScalableText>
        ) : null}

        {searchResponse ? (
          <View style={styles.resultsBlock} testID="add-place-search-results">
            <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
              {`${t("places.attributionPrefix")}: ${searchResponse.attribution_text}`}
            </ScalableText>
            {searchResponse.items.map((item, idx) => (
              <View
                key={`${item.candidate.source_ref}-${idx}`}
                style={styles.subItem}
                testID={`search-result-item-${idx}`}
              >
                <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                  {item.candidate.display_name}
                </ScalableText>
                <ScalableText softBreak style={[styles.metaText, { fontSize: metrics.captionFontSize }]}>
                  {`${item.candidate.city}, ${item.candidate.country_code} · ${item.candidate.address}`}
                </ScalableText>
                <View style={styles.chipRow}>
                  <StatusChip tone="success" label={t("places.verifiedBadge")} />
                  {item.duplicate_matches.length > 0 ? (
                    <StatusChip
                      testID={`search-duplicate-hint-${idx}`}
                      tone="warning"
                      label="[!] Nearby saved place (<= 100m)"
                    />
                  ) : null}
                </View>
                <ActionButton
                  testID={`search-select-item-${idx}`}
                  label={t("places.addCandidateButton")}
                  disabled={saving}
                  onPress={() => {
                    void handleSelectSearchItem(item.candidate, item.duplicate_matches);
                  }}
                />
              </View>
            ))}
          </View>
        ) : null}

        {matchingCachedPlaces.length > 0 ? (
          <View style={styles.resultsBlock} testID="add-place-cached-results">
            {matchingCachedPlaces.map((cached) => (
              <View key={cached.id} style={styles.subItem}>
                <ScalableText softBreak style={[styles.itemTitle, { fontSize: metrics.bodyFontSize }]}>
                  {`${String(cached.data.display_name ?? "")} (${String(cached.data.city ?? "")})`}
                </ScalableText>
                <ActionButton
                  testID={`cached-select-${cached.id}`}
                  variant="secondary"
                  label={t("places.useExistingButton")}
                  disabled={saving}
                  onPress={() => {
                    void addExistingPlaceToWishlist(
                      cached.id,
                      normalizeCityKey(String(cached.data.city_key ?? cached.data.city ?? "")),
                      String(cached.data.display_name ?? "")
                    );
                  }}
                />
              </View>
            ))}
          </View>
        ) : null}
      </SectionCard>

      <SectionCard title={t("places.manualSectionTitle")} testID="add-place-manual-card">
        <FormField
          testID="manual-place-name-input"
          label={t("places.manualNameLabel")}
          value={manualName}
          onChangeText={setManualName}
        />
        <FormField
          testID="manual-place-city-input"
          label={t("places.manualCityLabel")}
          value={manualCity}
          onChangeText={setManualCity}
        />
        <FormField
          testID="manual-place-country-input"
          label={t("places.manualCountryLabel")}
          autoCapitalize="characters"
          value={manualCountry}
          onChangeText={setManualCountry}
        />
        <FormField
          testID="manual-place-category-input"
          label={t("places.manualCategoryLabel")}
          value={manualCategory}
          onChangeText={setManualCategory}
        />
        <FormField
          testID="manual-place-notes-input"
          label={t("places.manualNotesLabel")}
          multiline
          value={manualNotes}
          onChangeText={setManualNotes}
        />
        <FormField
          testID="manual-place-lat-input"
          label={t("places.manualLatLabel")}
          value={manualLat}
          onChangeText={setManualLat}
        />
        <FormField
          testID="manual-place-lon-input"
          label={t("places.manualLonLabel")}
          value={manualLon}
          onChangeText={setManualLon}
        />
        <ActionButton
          testID="manual-place-save-button"
          label={saving ? t("places.manualSaving") : t("places.manualSaveButton")}
          loading={saving}
          onPress={() => {
            void handleManualSubmit();
          }}
        />
      </SectionCard>

      {onBack ? (
        <ActionButton
          testID="add-place-back-button"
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
  resultsBlock: {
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
