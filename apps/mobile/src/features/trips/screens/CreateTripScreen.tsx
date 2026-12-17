import { withDraftAction } from "@/shared/ui/draftCheckpoint";
import React, { useEffect, useRef, useState } from "react";
import { StyleSheet, View } from "react-native";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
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
import { SyncStatusLine } from "@/shared/ui/SyncStatusLine";
import { colors, spacing, typography } from "@/shared/ui/tokens";
import { isSupportedCurrency, parseExpectedTravelers } from "../tripHelpers";

import { useAccountDraftScope } from "@/shared/ui/useAccountDraftScope";

const CREATE_TRIP_DRAFT_KEY = "create-trip-form";

interface CreateTripDraft {
  readonly title: string;
  readonly destination: string;
  readonly baseCurrency: string;
  readonly travelersText: string;
  readonly startTimezone: string;
  readonly notes: string;
}

export interface CreateTripScreenProps {
  readonly onCreated?: (tripId: string) => void;
  readonly onCancel?: () => void;
  readonly onOpenSyncDetails?: () => void;
}

export function CreateTripScreen({
  onCreated,
  onCancel,
  onOpenSyncDetails,
}: CreateTripScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    isOffline,
    authSyncState,
    protocolState,
    accountProfile,
    trips,
    conflicts,
    lastSyncedAt,
    isSyncing,
    createTripLocalFirst,
  } = useAppRuntime();

  const accountId = accountProfile?.accountId ?? null;
  const draftOwnership=useAccountDraftScope(accountId,CREATE_TRIP_DRAFT_KEY);
  const restoredDraft = readAccountDraft<CreateTripDraft>(accountId, CREATE_TRIP_DRAFT_KEY);

  const [title, setTitle] = useState(restoredDraft?.title ?? "");
  const [destination, setDestination] = useState(restoredDraft?.destination ?? "");
  const [baseCurrency, setBaseCurrency] = useState(
    restoredDraft?.baseCurrency ?? accountProfile?.preferredCurrency ?? "USD"
  );
  const [travelersText, setTravelersText] = useState(restoredDraft?.travelersText ?? "1");
  const [startTimezone, setStartTimezone] = useState(
    restoredDraft?.startTimezone ?? accountProfile?.homeTimezone ?? ""
  );
  const [notes, setNotes] = useState(restoredDraft?.notes ?? "");

  const [titleError, setTitleError] = useState<string | null>(null);
  const [destError, setDestError] = useState<string | null>(null);
  const [currencyError, setCurrencyError] = useState<string | null>(null);
  const [travelersError, setTravelersError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const submittingRef = useRef(false);
  const mountedRef = useRef(true);
  const draftHydratedAccountRef = useRef<string | null>(accountId);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Re-hydrate if accountProfile loads asynchronously after initial mount.
  useEffect(() => {
    if (!accountId || draftHydratedAccountRef.current === accountId) {
      return;
    }
    draftHydratedAccountRef.current = accountId;
    const saved = readAccountDraft<CreateTripDraft>(accountId, CREATE_TRIP_DRAFT_KEY);
    if (saved) {
      setTitle(saved.title);
      setDestination(saved.destination);
      setBaseCurrency(saved.baseCurrency);
      setTravelersText(saved.travelersText);
      setStartTimezone(saved.startTimezone);
      setNotes(saved.notes);
    }
  }, [accountId]);

  // Persist transient RAM draft keyed strictly by accountId so temporary security lock ->
  // same-account re-auth restores unsaved entries without leaking across accounts or to disk.
  useEffect(() => {
    if (!accountId) {
      return;
    }
    const defaultCurrency = accountProfile?.preferredCurrency ?? "USD";
    const defaultTimezone = accountProfile?.homeTimezone ?? "";
    const hasCustomInput =
      title.length > 0 ||
      destination.length > 0 ||
      notes.length > 0 ||
      travelersText !== "1" ||
      baseCurrency !== defaultCurrency ||
      startTimezone !== defaultTimezone;
    if (hasCustomInput) {
      writeAccountDraft<CreateTripDraft>(accountId, CREATE_TRIP_DRAFT_KEY, {
        title,
        destination,
        baseCurrency,
        travelersText,
        startTimezone,
        notes,
      },draftOwnership.renderLease);
    } else {
      clearAccountDraft(accountId, CREATE_TRIP_DRAFT_KEY,draftOwnership.renderLease);
    }
  }, [
    accountId,
    accountProfile?.homeTimezone,
    accountProfile?.preferredCurrency,
    baseCurrency,
    destination,
    notes,
    startTimezone,
    title,
    travelersText,
  ]);

  const handleCancel = (): void => {
    if (submittingRef.current) {
      return;
    }
    clearAccountDraft(accountId, CREATE_TRIP_DRAFT_KEY,draftOwnership.lease());
    onCancel?.();
  };

  const handleCreate = withDraftAction(async (): Promise<void> => {
    if (submittingRef.current) {
      return;
    }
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

    submittingRef.current = true;
    const submittedLease=draftOwnership.lease();
    setSaving(true);
    try {
      const { tripId } = await createTripLocalFirst({
        title: trimmedTitle,
        destinationSummary: trimmedDest,
        baseCurrency: normalizedCurrency,
        expectedTravelers: parsedTravelers,
        startTimezone: startTimezone.trim() || null,
        notes,
      });
      clearAccountDraft(accountId, CREATE_TRIP_DRAFT_KEY,submittedLease);
      if (mountedRef.current) {
        onCreated?.(tripId);
      }
    } catch (error) {
      if (mountedRef.current) {
        setSubmitError(error instanceof Error ? error.message : t("shell.errorTitle"));
      }
    } finally {
      submittingRef.current = false;
      if (mountedRef.current) {
        setSaving(false);
      }
    }
  });

  const totalPendingCount = trips.reduce((acc, item) => acc + item.pendingCount, 0);
  const failedCount = trips.filter((item) => item.syncBadge === "Sync failed").length;

  return (
    <AdaptiveScreenContainer testID="create-trip-screen" draftScope={draftOwnership.scope}>
      <View style={styles.headerBlock}>
        <ScalableText
          accessibilityRole="header"
          style={[
            styles.heading,
            { fontSize: metrics.isLargeFont ? metrics.headingFontSize : typography.display },
          ]}
        >
          {t("navigation.createTripTitle")}
        </ScalableText>
        <ScalableText style={[styles.subtitle, { fontSize: metrics.captionFontSize }]}>
          {t("b51.createSubtitle")}
        </ScalableText>
      </View>

      {isOffline ? (
        <StateBanner
          testID="create-trip-offline-banner"
          tone="info"
          title={t("trips.offlineBannerTitle")}
          message={t("trips.offlineBannerBody")}
        />
      ) : null}

      {submitError ? (
        <StateBanner
          testID="create-trip-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={submitError}
        />
      ) : null}

      <SectionCard testID="create-trip-form-card">
        <FormField
          testID="create-trip-title-input"
          label={t("trips.titleLabel")}
          placeholder={t("trips.titlePlaceholder")}
          value={title}
          editable={!saving}
          onChangeText={(value) => {
            setTitle(value);
            if (titleError) {
              setTitleError(null);
            }
          }}
          errorText={titleError}
        />
        <FormField
          testID="create-trip-destination-input"
          label={t("trips.destinationLabel")}
          placeholder={t("trips.destinationPlaceholder")}
          value={destination}
          editable={!saving}
          onChangeText={(value) => {
            setDestination(value);
            if (destError) {
              setDestError(null);
            }
          }}
          errorText={destError}
        />
        <FormField
          testID="create-trip-currency-input"
          label={t("trips.currencyLabel")}
          placeholder={t("trips.currencyPlaceholder")}
          value={baseCurrency}
          editable={!saving}
          onChangeText={(value) => {
            setBaseCurrency(value);
            if (currencyError) {
              setCurrencyError(null);
            }
          }}
          autoCapitalize="characters"
          autoCorrect={false}
          errorText={currencyError}
        />
        <FormField
          testID="create-trip-travelers-input"
          label={t("trips.travelersLabel")}
          value={travelersText}
          editable={!saving}
          onChangeText={(value) => {
            setTravelersText(value);
            if (travelersError) {
              setTravelersError(null);
            }
          }}
          keyboardType="number-pad"
          errorText={travelersError}
        />
        <FormField
          testID="create-trip-timezone-input"
          label={t("trips.startTimezoneLabel")}
          placeholder="Asia/Tokyo"
          value={startTimezone}
          editable={!saving}
          onChangeText={setStartTimezone}
          autoCapitalize="none"
          autoCorrect={false}
        />
        <FormField
          testID="create-trip-notes-input"
          label={t("trips.notesLabel")}
          placeholder={t("trips.notesPlaceholder")}
          value={notes}
          editable={!saving}
          onChangeText={setNotes}
          multiline
        />
        <View style={styles.actionsBlock}>
          <ActionButton
            testID="create-trip-submit-button"
            label={saving ? t("trips.creating") : t("trips.createSubmit")}
            busyLabel={t("trips.creating")}
            loading={saving}
            onPress={() => {
              void handleCreate();
            }}
          />
          {onCancel ? (
            <ActionButton
              testID="create-trip-cancel-button"
              variant="secondary"
              label={t("common.cancel")}
              disabled={saving}
              onPress={handleCancel}
            />
          ) : null}
        </View>
      </SectionCard>

      {onOpenSyncDetails ? (
        <SyncStatusLine
          testID="create-trip-sync-status-line"
          protocolState={protocolState}
          authSyncState={authSyncState}
          conflictCount={conflicts.length}
          failedCount={failedCount}
          pendingCount={totalPendingCount}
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
    gap: spacing.xs,
  },
  heading: {
    fontWeight: "600",
    color: colors.textPrimary,
    letterSpacing: -0.3,
  },
  subtitle: {
    color: colors.textSecondary,
  },
  actionsBlock: {
    gap: spacing.sm,
    marginTop: spacing.xs,
  },
});
