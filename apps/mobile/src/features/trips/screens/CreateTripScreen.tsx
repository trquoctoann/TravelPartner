import React, { useState } from "react";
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
import { colors } from "@/shared/ui/tokens";
import { isSupportedCurrency, parseExpectedTravelers } from "../tripHelpers";

export interface CreateTripScreenProps {
  readonly onCreated?: (tripId: string) => void;
  readonly onCancel?: () => void;
}

export function CreateTripScreen({
  onCreated,
  onCancel,
}: CreateTripScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const { isOffline, accountProfile, createTripLocalFirst } = useAppRuntime();

  const [title, setTitle] = useState("");
  const [destination, setDestination] = useState("");
  const [baseCurrency, setBaseCurrency] = useState(accountProfile?.preferredCurrency ?? "USD");
  const [travelersText, setTravelersText] = useState("1");
  const [startTimezone, setStartTimezone] = useState(accountProfile?.homeTimezone ?? "");
  const [notes, setNotes] = useState("");

  const [titleError, setTitleError] = useState<string | null>(null);
  const [destError, setDestError] = useState<string | null>(null);
  const [currencyError, setCurrencyError] = useState<string | null>(null);
  const [travelersError, setTravelersError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const handleCreate = async (): Promise<void> => {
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
      const { tripId } = await createTripLocalFirst({
        title: trimmedTitle,
        destinationSummary: trimmedDest,
        baseCurrency: normalizedCurrency,
        expectedTravelers: parsedTravelers,
        startTimezone: startTimezone.trim() || null,
        notes,
      });
      onCreated?.(tripId);
    } catch (error) {
      setSubmitError(
        error instanceof Error ? error.message : t("shell.errorTitle")
      );
    } finally {
      setSaving(false);
    }
  };

  return (
    <AdaptiveScreenContainer testID="create-trip-screen">
      <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
        {t("navigation.createTripTitle")}
      </ScalableText>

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
          onChangeText={setTitle}
          errorText={titleError}
        />
        <FormField
          testID="create-trip-destination-input"
          label={t("trips.destinationLabel")}
          placeholder={t("trips.destinationPlaceholder")}
          value={destination}
          onChangeText={setDestination}
          errorText={destError}
        />
        <FormField
          testID="create-trip-currency-input"
          label={t("trips.currencyLabel")}
          placeholder={t("trips.currencyPlaceholder")}
          value={baseCurrency}
          onChangeText={setBaseCurrency}
          autoCapitalize="characters"
          autoCorrect={false}
          errorText={currencyError}
        />
        <FormField
          testID="create-trip-travelers-input"
          label={t("trips.travelersLabel")}
          value={travelersText}
          onChangeText={setTravelersText}
          keyboardType="number-pad"
          errorText={travelersError}
        />
        <FormField
          testID="create-trip-timezone-input"
          label={t("trips.startTimezoneLabel")}
          placeholder="Asia/Tokyo"
          value={startTimezone}
          onChangeText={setStartTimezone}
          autoCapitalize="none"
          autoCorrect={false}
        />
        <FormField
          testID="create-trip-notes-input"
          label={t("trips.notesLabel")}
          placeholder={t("trips.notesPlaceholder")}
          value={notes}
          onChangeText={setNotes}
          multiline
        />
        <View style={styles.actionsBlock}>
          <ActionButton
            testID="create-trip-submit-button"
            label={saving ? t("trips.creating") : t("trips.createSubmit")}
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
              onPress={onCancel}
            />
          ) : null}
        </View>
      </SectionCard>
    </AdaptiveScreenContainer>
  );
}

const styles = StyleSheet.create({
  heading: {
    fontWeight: "700",
    color: colors.textPrimary,
  },
  actionsBlock: {
    gap: 10,
    marginTop: 6,
  },
});
