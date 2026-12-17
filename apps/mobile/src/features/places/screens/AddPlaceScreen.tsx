import { withDraftAction } from "@/shared/ui/draftCheckpoint";
import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { readAccountDraft, writeAccountDraft, clearAccountDraft, type DraftLease } from "@/shared/ui/accountDraftStore";
import { useAppRuntime } from "@/bootstrap/providers";
import { StatusChip } from "@/features/r1_1/shared";
import {
  findLocalDuplicateCandidates,
  foldVietnameseText,
} from "@/features/r1_1/wireNormalizers";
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

function sanitizeOpeningHoursForWire(
  raw: Record<string, unknown> | null | undefined
): Record<string, unknown> | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return null;
  }
  const out: Record<string, unknown> = {};
  if (typeof raw.is_24_7 === "boolean") {
    out.is_24_7 = raw.is_24_7;
  }
  if (typeof raw.note === "string" && raw.note.trim().length > 0) {
    out.note = raw.note.trim();
  }
  if (Array.isArray(raw.weekday_text) && raw.weekday_text.length > 0) {
    out.weekday_text = raw.weekday_text.map(String);
  }
  if (raw.weekly && typeof raw.weekly === "object" && !Array.isArray(raw.weekly)) {
    out.weekly = raw.weekly;
  }
  return Object.keys(out).length > 0 ? out : null;
}

import { useAccountDraftScope } from "@/shared/ui/useAccountDraftScope";

export interface AddPlaceScreenProps {
  readonly tripId: string;
  readonly draftScope?: string;
  readonly dayLabel?: string;
  readonly onSaved?: (placeId?: string) => void;
  readonly onBack?: () => void;
}

export function AddPlaceScreen({
  tripId,
  draftScope = "discover",
  dayLabel,
  onSaved,
  onBack,
}: AddPlaceScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    sessionPhase,
    accountProfile,
    trips,
    isOffline,
    localDataRevision,
    mintUuidV4,
    loadLocalPlaces,
    searchPlacesOnline,
    queueR11CommandLocalFirst,
  } = useAppRuntime();

  const accountId=accountProfile?.accountId;
  const draftKey=`private-place:${tripId}:${draftScope}`;
  const draftOwnership=useAccountDraftScope(accountId,draftKey,sessionPhase==="AUTHENTICATED");
  const restored=readAccountDraft<Record<string,string>>(accountId,draftKey);
  const savingRef=React.useRef(false);
  const aliveRef=React.useRef(true);
  useEffect(()=>{aliveRef.current=true;return ()=>{aliveRef.current=false;};},[]);
  const [cachedPlaces, setCachedPlaces] = useState<readonly VisibleEntityOverlay[]>([]);
  const [queryText, setQueryText] = useState(restored?.queryText ?? "");
  const [searching, setSearching] = useState(false);
  const [searchResponse, setSearchResponse] = useState<PlaceSearchResponseDto | null>(null);
  const [providerUnavailable, setProviderUnavailable] = useState(false);

  // 100m soft-duplicate prompt state
  const [duplicatePrompt, setDuplicatePrompt] = useState<PendingDuplicatePrompt | null>(null);

  // Manual place fallback form state
  const [manualName, setManualName] = useState(restored?.manualName ?? "");
  const [manualCity, setManualCity] = useState(restored?.manualCity ?? "");
  const [manualCountry, setManualCountry] = useState(restored?.manualCountry ?? "JP");
  const [manualCategory, setManualCategory] = useState(restored?.manualCategory ?? "SIGHTSEEING");
  const [manualNotes, setManualNotes] = useState(restored?.manualNotes ?? "");
  const [manualLat, setManualLat] = useState(restored?.manualLat ?? "");
  const [manualLon, setManualLon] = useState(restored?.manualLon ?? "");

  const [saving, setSaving] = useState(false);
  const [checkingIdentity, setCheckingIdentity] = useState(false);
  const identityCheckRef = React.useRef(false);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(()=>{writeAccountDraft(accountId,draftKey,{queryText,manualName,manualCity,manualCountry,manualCategory,manualNotes,manualLat,manualLon},draftOwnership.renderLease);},[accountId,draftKey,queryText,manualName,manualCity,manualCountry,manualCategory,manualNotes,manualLat,manualLon,draftOwnership.renderLease]);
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
  }, [loadLocalPlaces, localDataRevision, sessionPhase, accountId]);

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
  }, [isOffline, queryText, searchPlacesOnline, sessionPhase, accountId]);

  const addExistingPlaceToWishlist = withDraftAction(async (
    placeId: string,
    displayName: string
  ): Promise<void> => {
    if(savingRef.current)return;
    const submittedLease=draftOwnership.lease();
    savingRef.current=true;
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
          priority: "MUST_GO",
          notes: "",
        },
      });
      setDuplicatePrompt(null);
      setSavedNotice(displayName);
      clearAccountDraft(accountId,draftKey,submittedLease);
      if(aliveRef.current) onSaved?.(placeId);
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      savingRef.current=false;
      if(aliveRef.current)setSaving(false);
    }
  });

  const saveProviderCandidateToWishlistCore = async (params: {
    readonly candidate: PlaceCandidateResponseDto;
    readonly confirmDuplicateOverride: boolean;
  }, submittedLease:DraftLease=draftOwnership.lease()): Promise<void> => {
    if(savingRef.current)return;
    savingRef.current=true;
    setSaving(true);
    setErrorMessage(null);
    try {
      const placeId = await mintUuidV4();
      const c = params.candidate;
      await queueR11CommandLocalFirst({
        commandType: "wishlist.upsert",
        entityType: "wishlist_item",
        tripId,
        baseVersion: 0,
        payload: {
          trip_id: tripId,
          place_id: placeId,
          place_snapshot: {
            display_name: c.display_name,
            native_name: c.native_name ?? null,
            city: c.city,
            country_code: c.country_code,
            iana_timezone: c.iana_timezone ?? null,
            address: c.address ?? "",
            category: c.category || "general",
            latitude: String(c.latitude),
            longitude: String(c.longitude),
            source_type: c.source_type,
            source_ref: c.source_ref,
            attribution_text: c.attribution_text,
            observed_at_utc: c.observed_at_utc || new Date().toISOString(),
            expires_at_utc: c.expires_at_utc ?? null,
            opening_hours: sanitizeOpeningHoursForWire(c.opening_hours),
            notes: "",
          },
          priority: "MUST_GO",
          notes: "",
          confirm_duplicate_override: params.confirmDuplicateOverride,
        },
      });
      setDuplicatePrompt(null);
      setSavedNotice(c.display_name);
      clearAccountDraft(accountId,draftKey,submittedLease);
      if(aliveRef.current) onSaved?.(placeId);
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      savingRef.current=false;
      if(aliveRef.current)setSaving(false);
    }
  };
  const saveProviderCandidateToWishlist = withDraftAction(saveProviderCandidateToWishlistCore);

  const createManualPlaceAndAddWishlistCore = async (params: {
    readonly displayName: string;
    readonly city: string;
    readonly countryCode: string;
    readonly category: string;
    readonly notes: string;
    readonly latitude: number | null;
    readonly longitude: number | null;
    readonly confirmDuplicateOverride: boolean;
  }, submittedLease:DraftLease=draftOwnership.lease()): Promise<void> => {
    if(savingRef.current)return;
    savingRef.current=true;
    setSaving(true);
    setErrorMessage(null);
    try {
      const { entityId: newPlaceId } = await queueR11CommandLocalFirst({
        commandType: "place.create_manual",
        entityType: "place",
        tripId,
        baseVersion: 0,
        skipAutoSync: true,
        payload: {
          trip_id: tripId,
          display_name: params.displayName,
          city: params.city,
          country_code: params.countryCode,
          category: params.category || "general",
          latitude: params.latitude !== null ? String(params.latitude) : null,
          longitude: params.longitude !== null ? String(params.longitude) : null,
          notes: params.notes,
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
          priority: "MUST_GO",
          notes: params.notes,
        },
      });
      setDuplicatePrompt(null);
      setManualName("");
      setManualNotes("");
      setSavedNotice(params.displayName);
      clearAccountDraft(accountId,draftKey,submittedLease);
      if(aliveRef.current) onSaved?.(newPlaceId);
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      savingRef.current=false;
      if(aliveRef.current)setSaving(false);
    }
  };
  const createManualPlaceAndAddWishlist = withDraftAction(createManualPlaceAndAddWishlistCore);

  const handleSelectSearchItem = withDraftAction(async (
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
    await saveProviderCandidateToWishlistCore({
      candidate,
      confirmDuplicateOverride: false,
    });
  });

  const handleManualSubmit = withDraftAction(async (): Promise<void> => {
    if(identityCheckRef.current || savingRef.current)return;
    const submittedLease=draftOwnership.lease();
    setErrorMessage(null);
    const trimmedName = manualName.trim();
    const trimmedCity = manualCity.trim();
    const countryCode = manualCountry.trim().toUpperCase() || "XX";
    if (!trimmedName || !trimmedCity || countryCode.length !== 2) {
      setErrorMessage(t("places.manualValidationRequired"));
      return;
    }
    const latText = manualLat.trim();
    const lonText = manualLon.trim();
    const parsedLat =
      latText.length > 0 && Number.isFinite(Number(latText)) ? Number(latText) : null;
    const parsedLon =
      lonText.length > 0 && Number.isFinite(Number(lonText)) ? Number(lonText) : null;
    if ((latText.length > 0 && parsedLat === null) || (lonText.length > 0 && parsedLon === null)) {
      setErrorMessage(t("explore.validationRequired"));
      return;
    }
    if ((parsedLat === null) !== (parsedLon === null)) {
      setErrorMessage(t("explore.validationRequired"));
      return;
    }

    // Backend-equivalent 3-step 100m soft-duplicate detection against local SQLCipher places
    // (parses canonical decimal-string coordinates & scopes coordinate-free matches to same locality)
    identityCheckRef.current=true;
    setCheckingIdentity(true);
    let identities: readonly VisibleEntityOverlay[];
    try {
      identities=await loadLocalPlaces();
    } catch {
      if(aliveRef.current)setErrorMessage("Place identity validation is unavailable. Your private-place draft is kept.");
      identityCheckRef.current=false;
      if(aliveRef.current)setCheckingIdentity(false);
      return;
    }
    identityCheckRef.current=false;
    if(!aliveRef.current)return;
    setCheckingIdentity(false);
    const localDuplicates = findLocalDuplicateCandidates({
      displayName: trimmedName,
      city: trimmedCity,
      countryCode,
      latitude: parsedLat,
      longitude: parsedLon,
      cachedPlaces: identities,
    });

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

    await createManualPlaceAndAddWishlistCore({
      displayName: trimmedName,
      city: trimmedCity,
      countryCode,
      category: manualCategory.trim() || "SIGHTSEEING",
      notes: manualNotes.trim(),
      latitude: parsedLat,
      longitude: parsedLon,
      confirmDuplicateOverride: false,
    },submittedLease);
  });

  const normalizedQuery = foldVietnameseText(queryText);
  const matchingCachedPlaces =
    normalizedQuery.length >= 2
      ? cachedPlaces.filter((p) =>
          foldVietnameseText(
            `${String(p.data.display_name ?? "")} ${String(p.data.city ?? "")}`
          ).includes(normalizedQuery)
        )
      : [];

  if(!trips.some(trip=>trip.id===tripId)) return <AdaptiveScreenContainer testID="private-trip-unavailable"><ScalableText>This trip is unavailable or access was removed.</ScalableText>{onBack && <ActionButton label="Back" onPress={onBack}/>}</AdaptiveScreenContainer>;

  return (
    <AdaptiveScreenContainer testID="add-place-screen" draftScope={draftOwnership.scope}>
      {dayLabel && <ScalableText testID="private-day-context">{dayLabel}</ScalableText>}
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
                  void addExistingPlaceToWishlist(match.place_id, match.display_name);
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
                if (duplicatePrompt.kind === "provider_candidate" && duplicatePrompt.candidate) {
                  void saveProviderCandidateToWishlist({
                    candidate: duplicatePrompt.candidate,
                    confirmDuplicateOverride: true,
                  });
                } else {
                  void createManualPlaceAndAddWishlist({
                    displayName: duplicatePrompt.displayName,
                    city: duplicatePrompt.city,
                    countryCode: duplicatePrompt.countryCode,
                    category: duplicatePrompt.category,
                    notes: duplicatePrompt.notes,
                    latitude: duplicatePrompt.latitude,
                    longitude: duplicatePrompt.longitude,
                    confirmDuplicateOverride: true,
                  });
                }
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
          label={checkingIdentity ? "Checking place identity…" : saving ? t("places.manualSaving") : t("places.manualSaveButton")}
          loading={saving || checkingIdentity}
          disabled={saving || checkingIdentity}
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
          onPress={()=>{clearAccountDraft(accountId,draftKey,draftOwnership.lease());onBack?.();}}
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
