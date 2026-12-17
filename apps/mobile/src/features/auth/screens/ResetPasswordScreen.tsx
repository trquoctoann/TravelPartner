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
import { mapAuthErrorToMessage } from "../errorCopy";

export interface ResetPasswordScreenProps {
  readonly accessTokenOverride?: string | null;
  readonly onNavigateSignIn?: () => void;
  readonly onNavigateRecover?: () => void;
}

export function ResetPasswordScreen({
  accessTokenOverride,
  onNavigateSignIn,
  onNavigateRecover,
}: ResetPasswordScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const { isOffline, recoveryAccessToken, clearRecoveryAccessToken, completePasswordReset } =
    useAppRuntime();

  const effectiveToken = accessTokenOverride ?? recoveryAccessToken;

  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [confirmError, setConfirmError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = withDraftAction(async (): Promise<void> => {
    setSubmitError(null);
    const validPassword = newPassword.length >= 8;
    const matches = newPassword === confirmPassword;
    setPasswordError(validPassword ? null : t("authScreens.validationPasswordRequired"));
    setConfirmError(matches ? null : t("authScreens.validationPasswordMismatch"));
    if (!validPassword || !matches || !effectiveToken) {
      return;
    }
    if (isOffline) {
      setSubmitError(t("authScreens.errorOffline"));
      return;
    }

    setSubmitting(true);
    try {
      await completePasswordReset({ accessToken: effectiveToken, newPassword });
      setNewPassword("");
      setConfirmPassword("");
      onNavigateSignIn?.();
    } catch (error) {
      setSubmitError(mapAuthErrorToMessage(error, t));
    } finally {
      setSubmitting(false);
    }
  });

  const handleCancelToSignIn = (): void => {
    clearRecoveryAccessToken();
    onNavigateSignIn?.();
  };

  const handleNavigateToRecover = (): void => {
    clearRecoveryAccessToken();
    onNavigateRecover?.();
  };

  return (
    <AdaptiveScreenContainer testID="reset-password-screen">
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("authScreens.resetHeading")}
        </ScalableText>
        <ScalableText style={[styles.subtitle, { fontSize: metrics.subheadingFontSize }]}>
          {t("authScreens.resetSubtitle")}
        </ScalableText>
      </View>

      {submitError ? (
        <StateBanner
          testID="reset-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={submitError}
        />
      ) : null}

      {!effectiveToken ? (
        <StateBanner
          testID="reset-missing-token-banner"
          tone="warning"
          title={t("authScreens.resetMissingTokenTitle")}
          message={t("authScreens.resetMissingTokenBody")}
          actionLabel={onNavigateRecover ? t("authScreens.goToRecover") : undefined}
          onAction={onNavigateRecover ? handleNavigateToRecover : undefined}
        />
      ) : (
        <SectionCard testID="reset-form-card">
          <FormField
            testID="reset-new-password-input"
            label={t("authScreens.newPasswordLabel")}
            placeholder={t("authScreens.passwordPlaceholder")}
            value={newPassword}
            onChangeText={setNewPassword}
            secureTextEntry
            autoCapitalize="none"
            autoCorrect={false}
            textContentType="newPassword"
            errorText={passwordError}
          />
          <FormField
            testID="reset-confirm-password-input"
            label={t("authScreens.confirmPasswordLabel")}
            placeholder={t("authScreens.passwordPlaceholder")}
            value={confirmPassword}
            onChangeText={setConfirmPassword}
            secureTextEntry
            autoCapitalize="none"
            autoCorrect={false}
            textContentType="newPassword"
            errorText={confirmError}
          />
          <ActionButton
            testID="reset-submit-button"
            label={submitting ? t("authScreens.resetUpdating") : t("authScreens.resetSubmit")}
            loading={submitting}
            onPress={() => {
              void handleSubmit();
            }}
          />
        </SectionCard>
      )}

      {onNavigateSignIn ? (
        <ActionButton
          testID="reset-goto-signin"
          variant="secondary"
          label={t("authScreens.goToSignIn")}
          onPress={handleCancelToSignIn}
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
