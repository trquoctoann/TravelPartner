import { withDraftAction } from "@/shared/ui/draftCheckpoint";
import React, { useEffect, useRef, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import type { SyncTripCommandPayloadDto } from "@/platform/api/errors";
import type { VisibleTripView } from "@/platform/sync/syncStore";
import {
  clearAccountDraft,
  readAccountDraft,
  writeAccountDraft,
} from "@/shared/ui/accountDraftStore";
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
import { SyncStatusLine } from "@/shared/ui/SyncStatusLine";
import { colors, spacing, typography } from "@/shared/ui/tokens";
import { isSupportedCurrency, mapSyncBadgeToStatus, parseExpectedTravelers } from "../tripHelpers";

type TripFormFieldKey = "title" | "destination" | "baseCurrency" | "travelersText" | "notes";

const FORM_FIELD_KEYS: readonly TripFormFieldKey[] = [
  "title",
  "destination",
  "baseCurrency",
  "travelersText",
  "notes",
];

interface TripFormSnapshot {
  readonly title: string;
  readonly destination: string;
  readonly baseCurrency: string;
  readonly travelersText: string;
  readonly notes: string;
}

type DirtyFieldMap = Readonly<Record<TripFormFieldKey, boolean>>;
type FieldRevisionMap = Readonly<Record<TripFormFieldKey, number>>;

const EMPTY_DIRTY_FIELDS: DirtyFieldMap = {
  title: false,
  destination: false,
  baseCurrency: false,
  travelersText: false,
  notes: false,
};

const ZERO_FIELD_REVISIONS: FieldRevisionMap = {
  title: 0,
  destination: 0,
  baseCurrency: 0,
  travelersText: 0,
  notes: 0,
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
  readonly onOpenSyncDetails?: () => void;
  readonly onOpenExplore?: () => void;
  readonly onOpenPlan?: () => void;
  readonly onOpenWishlist?: () => void;
}

import { useAccountDraftScope } from "@/shared/ui/useAccountDraftScope";

interface TripDetailDraft {
  readonly form: TripFormSnapshot;
  readonly dirtyFields: DirtyFieldMap;
}

function tripDetailDraftKey(tripId: string): string {
  return `trip-detail:${tripId}`;
}

export function TripDetailScreen({
  tripId,
  onBack,
  onDeleted,
  onOpenConflict,
  onOpenSyncDetails,
  onOpenExplore,
  onOpenPlan,
  onOpenWishlist,
}: TripDetailScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    accountProfile,
    isOffline,
    authSyncState,
    protocolState,
    lastSyncedAt,
    isSyncing,
    trips,
    conflicts,
    updateTripLocalFirst,
    deleteTripLocalFirst,
  } = useAppRuntime();

  const accountId = accountProfile?.accountId ?? null;
  const draftKey = tripDetailDraftKey(tripId);
  const trip = trips.find((item) => item.id === tripId) ?? null;
  const draftOwnership=useAccountDraftScope(accountId,draftKey,Boolean(trip));
  const openConflict =
    conflicts.find((c) => c.entityId === tripId || (trip && c.scopeId === trip.scopeId)) ?? null;

  const tripSnapshot = tripToFormSnapshot(trip);
  const restoredDraft = readAccountDraft<TripDetailDraft>(accountId, draftKey);
  const initialForm: TripFormSnapshot = restoredDraft
    ? {
        title: restoredDraft.dirtyFields.title ? restoredDraft.form.title : tripSnapshot.title,
        destination: restoredDraft.dirtyFields.destination
          ? restoredDraft.form.destination
          : tripSnapshot.destination,
        baseCurrency: restoredDraft.dirtyFields.baseCurrency
          ? restoredDraft.form.baseCurrency
          : tripSnapshot.baseCurrency,
        travelersText: restoredDraft.dirtyFields.travelersText
          ? restoredDraft.form.travelersText
          : tripSnapshot.travelersText,
        notes: restoredDraft.dirtyFields.notes ? restoredDraft.form.notes : tripSnapshot.notes,
      }
    : tripSnapshot;
  const initialDirty: DirtyFieldMap = restoredDraft?.dirtyFields ?? EMPTY_DIRTY_FIELDS;

  const [form, setForm] = useState<TripFormSnapshot>(initialForm);
  const formRef = useRef<TripFormSnapshot>(initialForm);
  formRef.current = form;

  const [dirtyFields, setDirtyFields] = useState<DirtyFieldMap>(initialDirty);
  const dirtyFieldsRef = useRef<DirtyFieldMap>(initialDirty);
  dirtyFieldsRef.current = dirtyFields;

  // Strictly monotonic per-field edit revisions + form generation epoch so neither Reload
  // nor switching trips can reuse a submitted revision or allow a stale Save to overwrite edits.
  const nextRevisionSeqRef = useRef(0);
  const editRevRef = useRef<FieldRevisionMap>(ZERO_FIELD_REVISIONS);
  const formEpochRef = useRef(0);
  const latestTripVersionRef = useRef<number | null>(trip?.version ?? null);
  latestTripVersionRef.current = trip?.version ?? null;
  const remoteArrivedDuringSaveRef = useRef(false);

  const nextRevision = (): number => {
    nextRevisionSeqRef.current += 1;
    return nextRevisionSeqRef.current;
  };

  const bumpAllFieldRevisions = (): void => {
    const rev = nextRevision();
    editRevRef.current = {
      title: rev,
      destination: rev,
      baseCurrency: rev,
      travelersText: rev,
      notes: rev,
    };
  };

  const baselineRef = useRef<{
    tripId: string | null;
    version: number | null;
    snapshot: TripFormSnapshot;
  }>({
    tripId: trip?.id ?? null,
    version: trip?.version ?? null,
    snapshot: tripSnapshot,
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

  const persistDraftState = (nextForm: TripFormSnapshot, nextDirty: DirtyFieldMap): void => {
    if (!accountId) {
      return;
    }
    const anyDirty = FORM_FIELD_KEYS.some((key) => nextDirty[key]);
    if (anyDirty) {
      writeAccountDraft<TripDetailDraft>(accountId, draftKey, {
        form: nextForm,
        dirtyFields: nextDirty,
      },draftOwnership.lease());
    } else {
      clearAccountDraft(accountId, draftKey,draftOwnership.lease());
    }
  };

  const updateField = (key: TripFormFieldKey, value: string): void => {
    editRevRef.current = {
      ...editRevRef.current,
      [key]: nextRevision(),
    };
    const nextForm: TripFormSnapshot = { ...formRef.current, [key]: value };
    formRef.current = nextForm;
    setForm(nextForm);
    const nextDirty: DirtyFieldMap = dirtyFieldsRef.current[key]
      ? dirtyFieldsRef.current
      : { ...dirtyFieldsRef.current, [key]: true };
    if (nextDirty !== dirtyFieldsRef.current) {
      dirtyFieldsRef.current = nextDirty;
      setDirtyFields(nextDirty);
    }
    persistDraftState(nextForm, nextDirty);
  };

  useEffect(() => {
    if (!trip) {
      return;
    }

    const incoming = tripToFormSnapshot(trip);
    const baseline = baselineRef.current;

    // Different trip selected (or initial hydration from null): load cleanly & invalidate in-flight saves.
    if (baseline.tripId !== trip.id) {
      formEpochRef.current += 1;
      bumpAllFieldRevisions();
      baselineRef.current = { tripId: trip.id, version: trip.version, snapshot: incoming };
      const savedDraft = readAccountDraft<TripDetailDraft>(accountId, tripDetailDraftKey(trip.id));
      if (savedDraft && FORM_FIELD_KEYS.some((key) => savedDraft.dirtyFields[key])) {
        const mergedDraft: TripFormSnapshot = {
          title: savedDraft.dirtyFields.title ? savedDraft.form.title : incoming.title,
          destination: savedDraft.dirtyFields.destination
            ? savedDraft.form.destination
            : incoming.destination,
          baseCurrency: savedDraft.dirtyFields.baseCurrency
            ? savedDraft.form.baseCurrency
            : incoming.baseCurrency,
          travelersText: savedDraft.dirtyFields.travelersText
            ? savedDraft.form.travelersText
            : incoming.travelersText,
          notes: savedDraft.dirtyFields.notes ? savedDraft.form.notes : incoming.notes,
        };
        formRef.current = mergedDraft;
        setForm(mergedDraft);
        dirtyFieldsRef.current = savedDraft.dirtyFields;
        setDirtyFields(savedDraft.dirtyFields);
      } else {
        formRef.current = incoming;
        setForm(incoming);
        dirtyFieldsRef.current = EMPTY_DIRTY_FIELDS;
        setDirtyFields(EMPTY_DIRTY_FIELDS);
      }
      setRemoteUpdateVersion(null);
      return;
    }

    const versionChanged = baseline.version !== trip.version;
    const fieldsChanged = !snapshotsEqual(baseline.snapshot, incoming);
    if (!versionChanged && !fieldsChanged) {
      return;
    }

    const dirty = dirtyFieldsRef.current;
    const hasDirty = FORM_FIELD_KEYS.some((key) => dirty[key]);

    // If no unsaved edits exist, adopt incoming synced values cleanly.
    if (!hasDirty) {
      baselineRef.current = { tripId: trip.id, version: trip.version, snapshot: incoming };
      formRef.current = incoming;
      setForm(incoming);
      setRemoteUpdateVersion(null);
      return;
    }

    // Ignore local refresh triggered by the user's own pending Save (same server version),
    // or server ACK whose content matches baseline/form verbatim.
    if (
      (savingRef.current && !versionChanged) ||
      !fieldsChanged ||
      snapshotsEqual(incoming, formRef.current)
    ) {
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
    if (savingRef.current) {
      remoteArrivedDuringSaveRef.current = true;
    }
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
    formEpochRef.current += 1;
    bumpAllFieldRevisions();
    const latest = tripToFormSnapshot(trip);
    baselineRef.current = { tripId: trip.id, version: trip.version, snapshot: latest };
    formRef.current = latest;
    setForm(latest);
    dirtyFieldsRef.current = EMPTY_DIRTY_FIELDS;
    setDirtyFields(EMPTY_DIRTY_FIELDS);
    clearAccountDraft(accountId, draftKey,draftOwnership.lease());
    setRemoteUpdateVersion(null);
    setTitleError(null);
    setDestError(null);
    setCurrencyError(null);
    setTravelersError(null);
    setSubmitError(null);
  };

  const handleSave = withDraftAction(async (): Promise<void> => {
    if (savingRef.current) {
      return;
    }
    setSubmitError(null);
    const snapshotAtSubmit = formRef.current;
    const trimmedTitle = snapshotAtSubmit.title.trim();
    const trimmedDest = snapshotAtSubmit.destination.trim();
    const normalizedCurrency = snapshotAtSubmit.baseCurrency.trim().toUpperCase();
    const parsedTravelers = parseExpectedTravelers(snapshotAtSubmit.travelersText);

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

    const submittedEpoch = formEpochRef.current;
    const submittedTripId = trip.id;
    const submittedRevs: FieldRevisionMap = { ...editRevRef.current };
    const dirtyAtSubmit = dirtyFieldsRef.current;
    const hasDirty = FORM_FIELD_KEYS.some((key) => dirtyAtSubmit[key]);
    const patch: SyncTripCommandPayloadDto = hasDirty
      ? {
          ...(dirtyAtSubmit.title ? { title: trimmedTitle } : {}),
          ...(dirtyAtSubmit.destination ? { destination_summary: trimmedDest } : {}),
          ...(dirtyAtSubmit.baseCurrency ? { base_currency: normalizedCurrency } : {}),
          ...(dirtyAtSubmit.travelersText ? { expected_travelers: parsedTravelers } : {}),
          ...(dirtyAtSubmit.notes ? { notes: snapshotAtSubmit.notes } : {}),
        }
      : {
          title: trimmedTitle,
          destination_summary: trimmedDest,
          base_currency: normalizedCurrency,
          expected_travelers: parsedTravelers,
          notes: snapshotAtSubmit.notes,
        };

    const submittedSnapshot: TripFormSnapshot = {
      title: trimmedTitle,
      destination: trimmedDest,
      baseCurrency: normalizedCurrency,
      travelersText: String(parsedTravelers),
      notes: snapshotAtSubmit.notes,
    };

    const submittedField: DirtyFieldMap = hasDirty
      ? dirtyAtSubmit
      : {
          title: true,
          destination: true,
          baseCurrency: true,
          travelersText: true,
          notes: true,
        };

    remoteArrivedDuringSaveRef.current = false;
    savingRef.current = true;
    setSaving(true);
    try {
      await updateTripLocalFirst(submittedTripId, patch);

      // If Reload latest or a trip change occurred while Save was pending, invalidate this
      // completion so newer typing can never be overwritten or marked clean.
      if (formEpochRef.current !== submittedEpoch) {
        return;
      }

      // Preserve any field edited AFTER submission (keep dirty) AND any untouched field
      // updated by background sync during save; clear only fields at the saved revision.
      const currentForm = formRef.current;
      const currentRevs = editRevRef.current;
      const prevBaseline = baselineRef.current;
      const resolvePostSaveField = (key: TripFormFieldKey): string => {
        if (currentRevs[key] !== submittedRevs[key]) {
          return currentForm[key];
        }
        return submittedField[key] ? submittedSnapshot[key] : currentForm[key];
      };
      const preservedForm: TripFormSnapshot = {
        title: resolvePostSaveField("title"),
        destination: resolvePostSaveField("destination"),
        baseCurrency: resolvePostSaveField("baseCurrency"),
        travelersText: resolvePostSaveField("travelersText"),
        notes: resolvePostSaveField("notes"),
      };
      const preservedDirty: DirtyFieldMap = {
        title: currentRevs.title !== submittedRevs.title,
        destination: currentRevs.destination !== submittedRevs.destination,
        baseCurrency: currentRevs.baseCurrency !== submittedRevs.baseCurrency,
        travelersText: currentRevs.travelersText !== submittedRevs.travelersText,
        notes: currentRevs.notes !== submittedRevs.notes,
      };
      const nextBaselineSnapshot: TripFormSnapshot = {
        title: submittedField.title ? submittedSnapshot.title : prevBaseline.snapshot.title,
        destination: submittedField.destination
          ? submittedSnapshot.destination
          : prevBaseline.snapshot.destination,
        baseCurrency: submittedField.baseCurrency
          ? submittedSnapshot.baseCurrency
          : prevBaseline.snapshot.baseCurrency,
        travelersText: submittedField.travelersText
          ? submittedSnapshot.travelersText
          : prevBaseline.snapshot.travelersText,
        notes: submittedField.notes ? submittedSnapshot.notes : prevBaseline.snapshot.notes,
      };

      baselineRef.current = {
        tripId: trip.id,
        version: latestTripVersionRef.current ?? trip.version,
        snapshot: nextBaselineSnapshot,
      };
      formRef.current = preservedForm;
      setForm(preservedForm);
      dirtyFieldsRef.current = preservedDirty;
      setDirtyFields(preservedDirty);
      persistDraftState(preservedForm, preservedDirty);
      if (!remoteArrivedDuringSaveRef.current) {
        setRemoteUpdateVersion(null);
      }
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  });

  const handleDelete = withDraftAction(async (): Promise<void> => {
    setSubmitError(null);
    setDeleting(true);
    const submittedLease=draftOwnership.lease();
    try {
      await deleteTripLocalFirst(trip.id);
      clearAccountDraft(accountId, draftKey,submittedLease);
      onDeleted?.();
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : t("shell.errorTitle"));
    } finally {
      setDeleting(false);
    }
  });

  const handleBack = (): void => {
    clearAccountDraft(accountId, draftKey,draftOwnership.lease());
    onBack?.();
  };

  const deleteBlockedByActiveStatus = trip.status === "ACTIVE";
  const tripConflictsCount = conflicts.filter(
    (c) => c.entityId === trip.id || c.scopeId === trip.scopeId
  ).length;
  const failedCount = trip.syncBadge === "Sync failed" ? 1 : 0;

  return (
    <AdaptiveScreenContainer testID="trip-detail-screen" draftScope={draftOwnership.scope}>
      <View style={styles.headerBlock}>
        <ScalableText
          accessibilityRole="header"
          style={[
            styles.heading,
            { fontSize: metrics.isLargeFont ? metrics.headingFontSize : typography.title },
          ]}
        >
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

      {onOpenExplore || onOpenPlan || onOpenWishlist ? (
        <SectionCard
          title={t("tripEntry.workspaceSectionTitle")}
          testID="trip-detail-workspace-card"
        >
          <View style={styles.actionsBlock}>
            {onOpenExplore ? (
              <ActionButton
                testID="trip-detail-open-explore"
                label={t("tripEntry.openExploreButton")}
                onPress={onOpenExplore}
              />
            ) : null}
            {onOpenPlan ? (
              <ActionButton
                testID="trip-detail-open-plan"
                variant="secondary"
                label={t("tripEntry.openPlanButton")}
                onPress={onOpenPlan}
              />
            ) : null}
            {onOpenWishlist ? (
              <ActionButton
                testID="trip-detail-open-wishlist"
                variant="secondary"
                label={t("tripEntry.openWishlistButton")}
                onPress={onOpenWishlist}
              />
            ) : null}
          </View>
        </SectionCard>
      ) : null}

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
              onPress={handleBack}
            />
          ) : null}
        </View>
      </SectionCard>

      {onOpenSyncDetails ? (
        <SyncStatusLine
          testID="trip-detail-sync-status-line"
          protocolState={protocolState}
          authSyncState={authSyncState}
          conflictCount={tripConflictsCount}
          failedCount={failedCount}
          pendingCount={trip.pendingCount}
          isSyncing={isSyncing}
          isOffline={isOffline}
          lastSyncedAt={lastSyncedAt}
          onPress={onOpenSyncDetails}
        />
      ) : null}
    </AdaptiveScreenContainer>
  );
}

const styles = StyleSheet.create({
  headerBlock: {
    gap: spacing.sm,
  },
  heading: {
    fontWeight: "600",
    color: colors.textPrimary,
  },
  metaLine: {
    color: colors.textSecondary,
  },
  actionsBlock: {
    gap: spacing.sm,
    marginTop: spacing.xs,
  },
});
