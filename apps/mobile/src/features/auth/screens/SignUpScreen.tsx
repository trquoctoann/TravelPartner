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

export interface SignUpScreenProps {
  readonly onNavigateSignIn?: () => void;
  readonly onSignedUp?: () => void;
}

export function SignUpScreen({
  onNavigateSignIn,
  onSignedUp,
}: SignUpScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const { isOffline, refreshConnectivity, signUpWithPassword } = useAppRuntime();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [emailError, setEmailError] = useState<string | null>(null);
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [confirmationEmail, setConfirmationEmail] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = withDraftAction(async (): Promise<void> => {
    setSubmitError(null);
    const validEmail = isValidEmailInput(email);
    const validPassword = password.length >= 8;
    setEmailError(validEmail ? null : t("authScreens.validationEmailRequired"));
    setPasswordError(validPassword ? null : t("authScreens.validationPasswordRequired"));
    if (!validEmail || !validPassword) {
      return;
    }
    if (await refreshConnectivity()) {
      setSubmitError(t("authScreens.errorOffline"));
      return;
    }

    setSubmitting(true);
    try {
      const result = await signUpWithPassword({ email: email.trim(), password });
      setPassword("");
      if (result.status === "EMAIL_CONFIRMATION_REQUIRED") {
        setConfirmationEmail(result.email);
        return;
      }
      onSignedUp?.();
    } catch (error) {
      setSubmitError(mapAuthErrorToMessage(error, t));
    } finally {
      setSubmitting(false);
    }
  });

  return (
    <AdaptiveScreenContainer testID="sign-up-screen">
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("authScreens.signUpHeading")}
        </ScalableText>
        <ScalableText style={[styles.subtitle, { fontSize: metrics.subheadingFontSize }]}>
          {t("authScreens.signUpSubtitle")}
        </ScalableText>
      </View>

      {isOffline ? (
        <StateBanner
          testID="sign-up-offline-banner"
          tone="warning"
          title={t("connectivity.offlineTitle")}
          message={t("authScreens.errorOffline")}
        />
      ) : null}

      {submitError ? (
        <StateBanner
          testID="sign-up-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={submitError}
        />
      ) : null}

      {confirmationEmail ? (
        <StateBanner
          testID="sign-up-confirmation-banner"
          tone="info"
          title={t("authScreens.emailConfirmationTitle")}
          message={t("authScreens.emailConfirmationBody", { email: confirmationEmail })}
          actionLabel={onNavigateSignIn ? t("authScreens.goToSignIn") : undefined}
          onAction={onNavigateSignIn}
        />
      ) : (
        <SectionCard testID="sign-up-form-card">
          <FormField
            testID="sign-up-email-input"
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
          <FormField
            testID="sign-up-password-input"
            label={t("authScreens.passwordLabel")}
            placeholder={t("authScreens.passwordPlaceholder")}
            value={password}
            onChangeText={setPassword}
            secureTextEntry
            autoCapitalize="none"
            autoCorrect={false}
            textContentType="newPassword"
            errorText={passwordError}
          />
          <ActionButton
            testID="sign-up-submit-button"
            label={submitting ? t("authScreens.signingUp") : t("authScreens.signUpSubmit")}
            loading={submitting}
            onPress={() => {
              void handleSubmit();
            }}
          />
        </SectionCard>
      )}

      {onNavigateSignIn ? (
        <ActionButton
          testID="sign-up-goto-signin"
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
