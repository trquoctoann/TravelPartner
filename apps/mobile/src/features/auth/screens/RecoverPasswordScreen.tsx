import { withDraftAction } from "@/shared/ui/draftCheckpoint";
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
import { isValidEmailInput, mapAuthErrorToMessage } from "../errorCopy";

export interface RecoverPasswordScreenProps {
  readonly onNavigateSignIn?: () => void;
}

export function RecoverPasswordScreen({
  onNavigateSignIn,
}: RecoverPasswordScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const { isOffline, requestPasswordRecovery } = useAppRuntime();

  const [email, setEmail] = useState("");
  const [emailError, setEmailError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [sentToEmail, setSentToEmail] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = withDraftAction(async (): Promise<void> => {
    setSubmitError(null);
    const valid = isValidEmailInput(email);
    setEmailError(valid ? null : t("authScreens.validationEmailRequired"));
    if (!valid) {
      return;
    }
    if (isOffline) {
      setSubmitError(t("authScreens.errorOffline"));
      return;
    }

    setSubmitting(true);
    try {
      const normalized = email.trim();
      await requestPasswordRecovery(normalized);
      setSentToEmail(normalized);
    } catch (error) {
      setSubmitError(mapAuthErrorToMessage(error, t));
    } finally {
      setSubmitting(false);
    }
  });

  return (
    <AdaptiveScreenContainer testID="recover-password-screen">
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("authScreens.recoverHeading")}
        </ScalableText>
        <ScalableText style={[styles.subtitle, { fontSize: metrics.subheadingFontSize }]}>
          {t("authScreens.recoverSubtitle")}
        </ScalableText>
      </View>

      {submitError ? (
        <StateBanner
          testID="recover-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={submitError}
        />
      ) : null}

      {sentToEmail ? (
        <StateBanner
          testID="recover-sent-banner"
          tone="success"
          title={t("authScreens.recoverSentTitle")}
          message={t("authScreens.recoverSentBody", { email: sentToEmail })}
          actionLabel={onNavigateSignIn ? t("authScreens.goToSignIn") : undefined}
          onAction={onNavigateSignIn}
        />
      ) : (
        <SectionCard testID="recover-form-card">
          <FormField
            testID="recover-email-input"
            label={t("authScreens.emailLabel")}
            placeholder={t("authScreens.emailPlaceholder")}
            value={email}
            onChangeText={setEmail}
            autoCapitalize="none"
            autoCorrect={false}
            keyboardType="email-address"
            textContentType="emailAddress"
            errorText={emailError}
          />
          <ActionButton
            testID="recover-submit-button"
            label={submitting ? t("authScreens.recoverSending") : t("authScreens.recoverSubmit")}
            loading={submitting}
            onPress={() => {
              void handleSubmit();
            }}
          />
        </SectionCard>
      )}

      {onNavigateSignIn ? (
        <ActionButton
          testID="recover-goto-signin"
          variant="secondary"
          label={t("authScreens.goToSignIn")}
          onPress={onNavigateSignIn}
        />
      ) : null}
    </AdaptiveScreenContainer>
  );
}

const styles = StyleSheet.create({
  headerBlock: {
    gap: 6,
  },
  heading: {
    fontWeight: "700",
    color: colors.textPrimary,
  },
  subtitle: {
    color: colors.textSecondary,
  },
});
