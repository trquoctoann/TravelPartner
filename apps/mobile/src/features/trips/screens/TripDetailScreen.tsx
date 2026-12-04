import React, { useEffect, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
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
import { colors } from "@/shared/ui/tokens";
import { isSupportedCurrency, mapSyncBadgeToStatus, parseExpectedTravelers } from "../tripHelpers";

export interface TripDetailScreenProps {
  readonly tripId: string;
  readonly onBack?: () => void;
  readonly onDeleted?: () => void;
  readonly onOpenConflict?: (operationId: string) => void;
}

export function TripDetailScreen({
  tripId,
  onBack,
  onDeleted,
  onOpenConflict,
}: TripDetailScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const { trips, conflicts, updateTripLocalFirst, deleteTripLocalFirst } = useAppRuntime();

  const trip = trips.find((item) => item.id === tripId) ?? null;
  const openConflict = conflicts.find((c) => c.entityId === tripId) ?? null;

  const [title, setTitle] = useState(trip?.title ?? "");
  const [destination, setDestination] = useState(trip?.destinationSummary ?? "");
  const [baseCurrency, setBaseCurrency] = useState(trip?.baseCurrency ?? "USD");
  const [travelersText, setTravelersText] = useState(String(trip?.expectedTravelers ?? 1));
  const [notes, setNotes] = useState(trip?.notes ?? "");

  const [titleError, setTitleError] = useState<string | null>(null);
  const [destError, setDestError] = useState<string | null>(null);
  const [currencyError, setCurrencyError] = useState<string | null>(null);
  const [travelersError, setTravelersError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);

  useEffect(() => {
    if (!trip) {
      return;
    }
    setTitle(trip.title);
    setDestination(trip.destinationSummary);
    setBaseCurrency(trip.baseCurrency);
    setTravelersText(String(trip.expectedTravelers));
    setNotes(trip.notes);
  }, [
    trip?.id,
    trip?.version,
    trip?.title,
    trip?.destinationSummary,
    trip?.baseCurrency,
    trip?.expectedTravelers,
    trip?.notes,
  ]);

  if (!trip) {
    return (
      <AdaptiveScreenContainer testID="trip-detail-not-found-screen">
        <StateBanner
          testID="trip-not-found-banner"
          tone="warning"
          title={t("trips.notFoundTitle")}
          message={t("trips.notFoundBody")}
          actionLabel={onBack ? t("common.back") : undefined}
          onAction={onBack}
        />
      </AdaptiveScreenContainer>
    );
  }

  const handleSave = async (): Promise<void> => {
    setSubmitError(null);
    const trimmedTitle = title.trim();
    const trimmedDest = destination.trim();
    const normalizedCurrency = baseCurrency.trim().toUpperCase();
    const parsedTravelers = parseExpectedTravelers(travelersText);

    setTitleError(trimmedTitle.length > 0 ? null : t("trips.validationTitleRequired"));
    setDestError(trimmedDest.length > 0 ? null : t("trips.validationDestinationRequired"));
    setCurrencyError(
      isSupportedCurrency(normalizedCurrency) ? null : t("trips.validationCurrencyInvalid")
    );
    setTravelersError(parsedTravelers !== null ? null : t("trips.validationTravelersInvalid"));

    if (
      !trimmedTitle ||
      !trimmedDest ||
      !isSupportedCurrency(normalizedCurrency) ||
      parsedTravelers === null
    ) {
      return;
    }

    setSaving(true);
    try {
      await updateTripLocalFirst(trip.id, {
        title: trimmedTitle,
        destination_summary: trimmedDest,
        base_currency: normalizedCurrency,
        expected_travelers: parsedTravelers,
        notes,
      });
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (): Promise<void> => {
    setSubmitError(null);
    setDeleting(true);
    try {
      await deleteTripLocalFirst(trip.id);
      onDeleted?.();
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setDeleting(false);
    }
  };

  const deleteBlockedByActiveStatus = trip.status === "ACTIVE";

  return (
    <AdaptiveScreenContainer testID="trip-detail-screen">
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {trip.title}
        </ScalableText>
        <SyncStatusBadge
          testID="trip-detail-sync-badge"
          status={mapSyncBadgeToStatus(trip.syncBadge)}
        />
      </View>

      {openConflict ? (
        <StateBanner
          testID="trip-detail-conflict-banner"
          tone="warning"
          title={t("trips.conflictSummaryTitle")}
          message={t("conflicts.subtitle")}
          actionLabel={onOpenConflict ? t("trips.reviewConflictButton") : undefined}
          onAction={
            onOpenConflict
              ? () => {
                  onOpenConflict(openConflict.operationId);
                }
              : undefined
          }
        />
      ) : null}

      {submitError ? (
        <StateBanner
          testID="trip-detail-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={submitError}
        />
      ) : null}

      <SectionCard testID="trip-detail-meta-card">
        <ScalableText style={[styles.metaLine, { fontSize: metrics.captionFontSize }]}>
          {`${t("trips.statusMetaLabel")}: ${trip.status} • ${t("trips.versionLabel")}: ${trip.version} • ${t("trips.pendingOpsMetaLabel")}: ${trip.pendingCount}`}
        </ScalableText>
        <ScalableText
          softBreak
          style={[styles.metaLine, { fontSize: metrics.captionFontSize }]}
        >
          {`${t("trips.updatedMetaLabel")}: ${trip.updatedAt}`}
        </ScalableText>
      </SectionCard>

      <SectionCard testID="trip-detail-form-card">
        <FormField
          testID="trip-detail-title-input"
          label={t("trips.titleLabel")}
          value={title}
          onChangeText={setTitle}
          errorText={titleError}
        />
        <FormField
          testID="trip-detail-destination-input"
          label={t("trips.destinationLabel")}
          value={destination}
          onChangeText={setDestination}
          errorText={destError}
        />
        <FormField
          testID="trip-detail-currency-input"
          label={t("trips.currencyLabel")}
          value={baseCurrency}
          onChangeText={setBaseCurrency}
          autoCapitalize="characters"
          autoCorrect={false}
          errorText={currencyError}
        />
        <FormField
          testID="trip-detail-travelers-input"
          label={t("trips.travelersLabel")}
          value={travelersText}
          onChangeText={setTravelersText}
          keyboardType="number-pad"
          errorText={travelersError}
        />
        <FormField
          testID="trip-detail-notes-input"
          label={t("trips.notesLabel")}
          value={notes}
          onChangeText={setNotes}
          multiline
        />
        <View style={styles.actionsBlock}>
          <ActionButton
            testID="trip-detail-save-button"
            label={saving ? t("trips.savingChanges") : t("trips.saveChanges")}
            loading={saving}
            disabled={deleting}
            onPress={() => {
              void handleSave();
            }}
          />
          {deleteBlockedByActiveStatus ? (
            <ScalableText
              testID="trip-detail-active-delete-note"
              style={[styles.metaLine, { fontSize: metrics.captionFontSize }]}
            >
              {t("trips.activeDeleteBlockedNote")}
            </ScalableText>
          ) : (
            <ActionButton
              testID="trip-detail-delete-button"
              variant="danger"
              label={deleting ? t("trips.deletingTrip") : t("trips.deleteTrip")}
              loading={deleting}
              disabled={saving}
              onPress={() => {
                void handleDelete();
              }}
            />
          )}
          {onBack ? (
            <ActionButton
              testID="trip-detail-back-button"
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

const styles = StyleSheet.create({
  headerBlock: {
    gap: 8,
  },
  heading: {
    fontWeight: "700",
    color: colors.textPrimary,
  },
  metaLine: {
    color: colors.textSecondary,
  },
  actionsBlock: {
    gap: 10,
    marginTop: 6,
  },
});
