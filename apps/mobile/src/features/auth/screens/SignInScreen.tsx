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

export interface SignInScreenProps {
  readonly onNavigateSignUp?: () => void;
  readonly onNavigateRecover?: () => void;
  readonly onNavigateDiagnostics?: () => void;
  readonly onSignedIn?: () => void;
}

export function SignInScreen({
  onNavigateSignUp,
  onNavigateRecover,
  onNavigateDiagnostics,
  onSignedIn,
}: SignInScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const { isOffline, refreshConnectivity, authNotice, clearAuthNotice, signInWithPassword } =
    useAppRuntime();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [emailError, setEmailError] = useState<string | null>(null);
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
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
      await signInWithPassword({ email: email.trim(), password });
      setPassword("");
      onSignedIn?.();
    } catch (error) {
      setSubmitError(mapAuthErrorToMessage(error, t));
    } finally {
      setSubmitting(false);
    }
  });

  return (
    <AdaptiveScreenContainer testID="sign-in-screen">
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("authScreens.signInHeading")}
        </ScalableText>
        <ScalableText style={[styles.subtitle, { fontSize: metrics.subheadingFontSize }]}>
          {t("authScreens.signInSubtitle")}
        </ScalableText>
      </View>

      {isOffline ? (
        <StateBanner
          testID="sign-in-offline-banner"
          tone="warning"
          title={t("connectivity.offlineTitle")}
          message={t("authScreens.errorOffline")}
        />
      ) : null}

      {authNotice === "REVOKED_SESSION" ? (
        <StateBanner
          testID="sign-in-revoked-banner"
          tone="warning"
          title={t("authScreens.revokedSessionBannerTitle")}
          message={t("authScreens.revokedSessionBannerBody")}
          actionLabel={t("common.dismiss")}
          onAction={clearAuthNotice}
        />
      ) : null}

      {authNotice === "PASSWORD_UPDATED" ? (
        <StateBanner
          testID="sign-in-password-updated-banner"
          tone="success"
          title={t("navigation.signInTitle")}
          message={t("authScreens.resetSuccessNotice")}
          actionLabel={t("common.dismiss")}
          onAction={clearAuthNotice}
        />
      ) : null}

      {submitError ? (
        <StateBanner
          testID="sign-in-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={submitError}
        />
      ) : null}

      <SectionCard testID="sign-in-form-card">
        <FormField
          testID="sign-in-email-input"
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
          testID="sign-in-password-input"
          label={t("authScreens.passwordLabel")}
          placeholder={t("authScreens.passwordPlaceholder")}
          value={password}
          onChangeText={setPassword}
          secureTextEntry
          autoCapitalize="none"
          autoCorrect={false}
          textContentType="password"
          errorText={passwordError}
        />
        <ActionButton
          testID="sign-in-submit-button"
          label={submitting ? t("authScreens.signingIn") : t("authScreens.signInSubmit")}
          loading={submitting}
          onPress={() => {
            void handleSubmit();
          }}
        />
      </SectionCard>

      <View style={styles.linksBlock}>
        {onNavigateSignUp ? (
          <ActionButton
            testID="sign-in-goto-signup"
            variant="secondary"
            label={t("authScreens.goToSignUp")}
            onPress={onNavigateSignUp}
          />
        ) : null}
        {onNavigateRecover ? (
          <ActionButton
            testID="sign-in-goto-recover"
            variant="secondary"
            label={t("authScreens.goToRecover")}
            onPress={onNavigateRecover}
          />
        ) : null}
        {onNavigateDiagnostics ? (
          <ActionButton
            testID="sign-in-goto-diagnostics"
            variant="secondary"
            label={t("common.openDiagnostics")}
            onPress={onNavigateDiagnostics}
          />
        ) : null}
      </View>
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
  linksBlock: {
    gap: 10,
  },
});
