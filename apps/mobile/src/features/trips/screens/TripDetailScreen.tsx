import React, { useEffect, useRef, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import type { SyncTripCommandPayloadDto } from "@/platform/api/errors";
import type { VisibleTripView } from "@/platform/sync/syncStore";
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

type TripFormFieldKey = "title" | "destination" | "baseCurrency" | "travelersText" | "notes";

interface TripFormSnapshot {
  readonly title: string;
  readonly destination: string;
  readonly baseCurrency: string;
  readonly travelersText: string;
  readonly notes: string;
}

type DirtyFieldMap = Readonly<Record<TripFormFieldKey, boolean>>;

const EMPTY_DIRTY_FIELDS: DirtyFieldMap = {
  title: false,
  destination: false,
  baseCurrency: false,
  travelersText: false,
  notes: false,
};

function tripToFormSnapshot(trip: VisibleTripView | null): TripFormSnapshot {
  return {
    title: trip?.title ?? "",
    destination: trip?.destinationSummary ?? "",
    baseCurrency: trip?.baseCurrency ?? "USD",
    travelersText: String(trip?.expectedTravelers ?? 1),
    notes: trip?.notes ?? "",
  };
}

function snapshotsEqual(a: TripFormSnapshot, b: TripFormSnapshot): boolean {
  return (
    a.title === b.title &&
    a.destination === b.destination &&
    a.baseCurrency === b.baseCurrency &&
    a.travelersText === b.travelersText &&
    a.notes === b.notes
  );
}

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

  const initialSnapshot = tripToFormSnapshot(trip);
  const [form, setForm] = useState<TripFormSnapshot>(initialSnapshot);
  const formRef = useRef<TripFormSnapshot>(initialSnapshot);
  formRef.current = form;

  const [dirtyFields, setDirtyFields] = useState<DirtyFieldMap>(EMPTY_DIRTY_FIELDS);
  const dirtyFieldsRef = useRef<DirtyFieldMap>(EMPTY_DIRTY_FIELDS);
  dirtyFieldsRef.current = dirtyFields;

  const baselineRef = useRef<{
    tripId: string | null;
    version: number | null;
    snapshot: TripFormSnapshot;
  }>({
    tripId: trip?.id ?? null,
    version: trip?.version ?? null,
    snapshot: initialSnapshot,
  });

  const [remoteUpdateVersion, setRemoteUpdateVersion] = useState<number | null>(null);
  const [titleError, setTitleError] = useState<string | null>(null);
  const [destError, setDestError] = useState<string | null>(null);
  const [currencyError, setCurrencyError] = useState<string | null>(null);
  const [travelersError, setTravelersError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);
  const [deleting, setDeleting] = useState(false);

  const updateField = (key: TripFormFieldKey, value: string): void => {
    setForm((prev) => {
      const next = { ...prev, [key]: value };
      formRef.current = next;
      return next;
    });
    setDirtyFields((prev) => {
      if (prev[key]) {
        return prev;
      }
      const next = { ...prev, [key]: true };
      dirtyFieldsRef.current = next;
      return next;
    });
  };

  useEffect(() => {
    if (!trip) {
      return;
    }

    const incoming = tripToFormSnapshot(trip);
    const baseline = baselineRef.current;

    // Different trip selected (or initial hydration from null): load cleanly.
    if (baseline.tripId !== trip.id) {
      baselineRef.current = { tripId: trip.id, version: trip.version, snapshot: incoming };
      formRef.current = incoming;
      setForm(incoming);
      dirtyFieldsRef.current = EMPTY_DIRTY_FIELDS;
      setDirtyFields(EMPTY_DIRTY_FIELDS);
      setRemoteUpdateVersion(null);
      return;
    }

    const versionChanged = baseline.version !== trip.version;
    const fieldsChanged = !snapshotsEqual(baseline.snapshot, incoming);
    if (!versionChanged && !fieldsChanged) {
      return;
    }

    const dirty = dirtyFieldsRef.current;
    const hasDirty = Object.values(dirty).some(Boolean);

    // If no unsaved edits exist, adopt incoming synced values cleanly.
    if (!hasDirty) {
      baselineRef.current = { tripId: trip.id, version: trip.version, snapshot: incoming };
      formRef.current = incoming;
      setForm(incoming);
      setRemoteUpdateVersion(null);
      return;
    }

    // Ignore updates triggered by the user's own save/ACK whose content matches baseline or form.
    if (savingRef.current || !fieldsChanged || snapshotsEqual(incoming, formRef.current)) {
      baselineRef.current = { tripId: trip.id, version: trip.version, snapshot: incoming };
      return;
    }

    // Preserve every dirty field verbatim while syncing untouched fields & alerting the user.
    const merged: TripFormSnapshot = {
      title: dirty.title ? formRef.current.title : incoming.title,
      destination: dirty.destination ? formRef.current.destination : incoming.destination,
      baseCurrency: dirty.baseCurrency ? formRef.current.baseCurrency : incoming.baseCurrency,
      travelersText: dirty.travelersText ? formRef.current.travelersText : incoming.travelersText,
      notes: dirty.notes ? formRef.current.notes : incoming.notes,
    };
    baselineRef.current = { tripId: trip.id, version: trip.version, snapshot: incoming };
    formRef.current = merged;
    setForm(merged);
    setRemoteUpdateVersion(trip.version);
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

  const handleReloadLatest = (): void => {
    const latest = tripToFormSnapshot(trip);
    baselineRef.current = { tripId: trip.id, version: trip.version, snapshot: latest };
    formRef.current = latest;
    setForm(latest);
    dirtyFieldsRef.current = EMPTY_DIRTY_FIELDS;
    setDirtyFields(EMPTY_DIRTY_FIELDS);
    setRemoteUpdateVersion(null);
    setTitleError(null);
    setDestError(null);
    setCurrencyError(null);
    setTravelersError(null);
    setSubmitError(null);
  };

  const handleSave = async (): Promise<void> => {
    setSubmitError(null);
    const trimmedTitle = form.title.trim();
    const trimmedDest = form.destination.trim();
    const normalizedCurrency = form.baseCurrency.trim().toUpperCase();
    const parsedTravelers = parseExpectedTravelers(form.travelersText);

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

    const dirty = dirtyFieldsRef.current;
    const hasDirty = Object.values(dirty).some(Boolean);
    const patch: SyncTripCommandPayloadDto = hasDirty
      ? {
          ...(dirty.title ? { title: trimmedTitle } : {}),
          ...(dirty.destination ? { destination_summary: trimmedDest } : {}),
          ...(dirty.baseCurrency ? { base_currency: normalizedCurrency } : {}),
          ...(dirty.travelersText ? { expected_travelers: parsedTravelers } : {}),
          ...(dirty.notes ? { notes: form.notes } : {}),
        }
      : {
          title: trimmedTitle,
          destination_summary: trimmedDest,
          base_currency: normalizedCurrency,
          expected_travelers: parsedTravelers,
          notes: form.notes,
        };

    const nextSnapshot: TripFormSnapshot = {
      title: trimmedTitle,
      destination: trimmedDest,
      baseCurrency: normalizedCurrency,
      travelersText: String(parsedTravelers),
      notes: form.notes,
    };

    savingRef.current = true;
    setSaving(true);
    try {
      await updateTripLocalFirst(trip.id, patch);
      baselineRef.current = { tripId: trip.id, version: trip.version, snapshot: nextSnapshot };
      formRef.current = nextSnapshot;
      setForm(nextSnapshot);
      dirtyFieldsRef.current = EMPTY_DIRTY_FIELDS;
      setDirtyFields(EMPTY_DIRTY_FIELDS);
      setRemoteUpdateVersion(null);
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      savingRef.current = false;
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

      {remoteUpdateVersion !== null ? (
        <StateBanner
          testID="trip-detail-remote-update-banner"
          tone="info"
          title={t("trips.remoteUpdateTitle")}
          message={t("trips.remoteUpdateBody", { version: remoteUpdateVersion })}
          actionLabel={t("trips.remoteUpdateReloadAction")}
          onAction={handleReloadLatest}
        />
      ) : null}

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
          value={form.title}
          onChangeText={(value) => updateField("title", value)}
          errorText={titleError}
        />
        <FormField
          testID="trip-detail-destination-input"
          label={t("trips.destinationLabel")}
          value={form.destination}
          onChangeText={(value) => updateField("destination", value)}
          errorText={destError}
        />
        <FormField
          testID="trip-detail-currency-input"
          label={t("trips.currencyLabel")}
          value={form.baseCurrency}
          onChangeText={(value) => updateField("baseCurrency", value)}
          autoCapitalize="characters"
          autoCorrect={false}
          errorText={currencyError}
        />
        <FormField
          testID="trip-detail-travelers-input"
          label={t("trips.travelersLabel")}
          value={form.travelersText}
          onChangeText={(value) => updateField("travelersText", value)}
          keyboardType="number-pad"
          errorText={travelersError}
        />
        <FormField
          testID="trip-detail-notes-input"
          label={t("trips.notesLabel")}
          value={form.notes}
          onChangeText={(value) => updateField("notes", value)}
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
