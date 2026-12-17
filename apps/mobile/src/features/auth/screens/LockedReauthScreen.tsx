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

export interface LockedReauthScreenProps {
  readonly onUnlocked?: () => void;
  readonly onWiped?: () => void;
  readonly onNavigateDiagnostics?: () => void;
}

/**
 * Fail-closed Locked Re-Authentication screen (plan v1.5 §2.5 & §5.5).
 *
 * Strictly renders ZERO cached Trip titles, notes, or Account PII while SQLCipher remains
 * closed (`VAULT_LOCKED`). Offers fresh sign-in (3-way `(account_id, session_epoch)` resolution),
 * online `session-status` re-check, and an unconditional "Wipe Local Data & Sign Out" escape hatch.
 */
export function LockedReauthScreen({
  onUnlocked,
  onWiped,
  onNavigateDiagnostics,
}: LockedReauthScreenProps): React.JSX.Element {
  const { t } = useTranslation();
  const metrics = useAdaptiveFontLayout();
  const {
    isOffline,
    refreshConnectivity,
    securityBootstrap,
    authNotice,
    clearAuthNotice,
    signInWithPassword,
    retryLockedSessionStatus,
    logoutCurrentDevice,
  } = useAppRuntime();

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [emailError, setEmailError] = useState<string | null>(null);
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [checkingStatus, setCheckingStatus] = useState(false);
  const [wiping, setWiping] = useState(false);

  const handleReauthSubmit = withDraftAction(async (): Promise<void> => {
    setErrorMessage(null);
    const validEmail = isValidEmailInput(email);
    const validPassword = password.length >= 8;
    setEmailError(validEmail ? null : t("authScreens.validationEmailRequired"));
    setPasswordError(validPassword ? null : t("authScreens.validationPasswordRequired"));
    if (!validEmail || !validPassword) {
      return;
    }
    if (await refreshConnectivity()) {
      setErrorMessage(t("authScreens.errorOffline"));
      return;
    }

    setSubmitting(true);
    try {
      await signInWithPassword({ email: email.trim(), password });
      setPassword("");
      onUnlocked?.();
    } catch (error) {
      setErrorMessage(mapAuthErrorToMessage(error, t));
    } finally {
      setSubmitting(false);
    }
  });

  const handleRecheckStatus = withDraftAction(async (): Promise<void> => {
    setErrorMessage(null);
    if (await refreshConnectivity()) {
      setErrorMessage(t("authScreens.errorOffline"));
      return;
    }
    setCheckingStatus(true);
    try {
      const resolution = await retryLockedSessionStatus();
      if (resolution.status === "WIPED_SESSION_REVOKED") {
        onWiped?.();
      }
    } catch (error) {
      setErrorMessage(mapAuthErrorToMessage(error, t));
    } finally {
      setCheckingStatus(false);
    }
  });

  const handleWipeAndSignOut = withDraftAction(async (): Promise<void> => {
    setErrorMessage(null);
    setWiping(true);
    try {
      await logoutCurrentDevice();
      onWiped?.();
    } catch (error) {
      setErrorMessage(mapAuthErrorToMessage(error, t));
    } finally {
      setWiping(false);
    }
  });

  return (
    <AdaptiveScreenContainer testID="locked-reauth-screen">
      <View style={styles.headerBlock}>
        <ScalableText style={[styles.heading, { fontSize: metrics.headingFontSize }]}>
          {t("authScreens.lockedHeading")}
        </ScalableText>
        <ScalableText style={[styles.subtitle, { fontSize: metrics.subheadingFontSize }]}>
          {t("authScreens.lockedSubtitle")}
        </ScalableText>
      </View>

      <StateBanner
        testID="locked-reauth-status-banner"
        tone="warning"
        title={t("navigation.lockedReauthTitle")}
        message={
          securityBootstrap?.lockMarkerCorrupt
            ? t("authScreens.lockedCorruptNotice")
            : t("authScreens.lockedStatusNotice")
        }
      />

      {authNotice === "PASSWORD_UPDATED" ? (
        <StateBanner
          testID="locked-reauth-password-updated-banner"
          tone="success"
          title={t("navigation.lockedReauthTitle")}
          message={t("authScreens.resetSuccessNotice")}
          actionLabel={t("common.dismiss")}
          onAction={clearAuthNotice}
        />
      ) : null}

      {isOffline ? (
        <StateBanner
          testID="locked-reauth-offline-banner"
          tone="info"
          title={t("connectivity.offlineTitle")}
          message={t("authScreens.errorOffline")}
        />
      ) : null}

      {errorMessage ? (
        <StateBanner
          testID="locked-reauth-error-banner"
          tone="error"
          title={t("shell.errorTitle")}
          message={errorMessage}
        />
      ) : null}

      <SectionCard testID="locked-reauth-form-card">
        <FormField
          testID="locked-reauth-email-input"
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
          testID="locked-reauth-password-input"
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
          testID="locked-reauth-submit-button"
          label={submitting ? t("authScreens.signingIn") : t("authScreens.lockedReauthSubmit")}
          loading={submitting}
          disabled={wiping}
          onPress={() => {
            void handleReauthSubmit();
          }}
        />
      </SectionCard>

      <View style={styles.actionsBlock}>
        <ActionButton
          testID="locked-reauth-check-status-button"
          variant="secondary"
          label={
            checkingStatus ? t("common.loading") : t("authScreens.lockedRecheckStatus")
          }
          loading={checkingStatus}
          disabled={submitting || wiping}
          onPress={() => {
            void handleRecheckStatus();
          }}
        />
        <ActionButton
          testID="locked-reauth-wipe-button"
          variant="danger"
          label={wiping ? t("authScreens.lockedWiping") : t("authScreens.lockedWipeButton")}
          loading={wiping}
          disabled={submitting}
          onPress={() => {
            void handleWipeAndSignOut();
          }}
        />
        {onNavigateDiagnostics ? (
          <ActionButton
            testID="locked-reauth-diagnostics-button"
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
  actionsBlock: {
    gap: 10,
  },
});
