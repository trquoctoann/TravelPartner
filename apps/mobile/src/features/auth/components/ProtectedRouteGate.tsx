import React from "react";
import { StyleSheet, View } from "react-native";
import { useRouter } from "expo-router";
import { useTranslation } from "react-i18next";

import { useAppRuntime } from "@/bootstrap/providers";
import { LockedReauthScreen } from "@/features/auth/screens/LockedReauthScreen";
import { ResetPasswordScreen } from "@/features/auth/screens/ResetPasswordScreen";
import { SignInScreen } from "@/features/auth/screens/SignInScreen";
import {
  AdaptiveScreenContainer,
  ScalableText,
  SectionCard,
  useAdaptiveFontLayout,
} from "@/shared/ui/fontLayout";
import { StateBanner } from "@/shared/ui/StateBanner";
import { colors } from "@/shared/ui/tokens";

export interface ProtectedRouteGateProps {
  readonly children: React.ReactNode;
}

/**
 * Enforces fail-closed rendering across all protected R1.0 routes:
 * - Never mounts Trip/Account UI while `CHECKING`, `LOCKED_REAUTH_REQUIRED`, `BOOTSTRAP_ERROR`,
 *   or `SIGNED_OUT`.
 * - Immediately routes `recoveryAccessToken` callbacks from `travelpartner://auth/callback`
 *   into `ResetPasswordScreen`.
 */
export function ProtectedRouteGate({ children }: ProtectedRouteGateProps): React.JSX.Element {
  const { t } = useTranslation();
  const router = useRouter();
  const metrics = useAdaptiveFontLayout();
  const { sessionPhase, securityBootstrapError, recoveryAccessToken, clearRecoveryAccessToken } =
    useAppRuntime();

  if (recoveryAccessToken) {
    return (
      <ResetPasswordScreen
        onNavigateSignIn={() => {
          clearRecoveryAccessToken();
          router.replace("/");
        }}
        onNavigateRecover={() => {
          clearRecoveryAccessToken();
          router.push("/recover-password");
        }}
      />
    );
  }

  if (sessionPhase === "CHECKING") {
    return (
      <AdaptiveScreenContainer testID="app-checking-screen">
        <SectionCard testID="app-checking-card">
          <View style={styles.checkingBlock}>
            <ScalableText style={[styles.heading, { fontSize: metrics.cardTitleFontSize }]}>
              {t("common.appName")}
            </ScalableText>
            <ScalableText style={{ fontSize: metrics.bodyFontSize }}>
              {t("authScreens.checkingSecurity")}
            </ScalableText>
          </View>
        </SectionCard>
      </AdaptiveScreenContainer>
    );
  }

  if (sessionPhase === "LOCKED_REAUTH_REQUIRED") {
    return (
      <LockedReauthScreen
        onUnlocked={() => router.replace("/")}
        onWiped={() => router.replace("/")}
        onNavigateDiagnostics={() => router.push("/diagnostics")}
      />
    );
  }

  if (sessionPhase === "BOOTSTRAP_ERROR") {
    return (
      <AdaptiveScreenContainer testID="app-bootstrap-error-screen">
        <StateBanner
          testID="app-bootstrap-error-banner"
          tone="error"
          title={t("authScreens.bootstrapErrorTitle")}
          message={securityBootstrapError ?? t("authScreens.bootstrapErrorBody")}
          actionLabel={t("common.openDiagnostics")}
          onAction={() => router.push("/diagnostics")}
        />
      </AdaptiveScreenContainer>
    );
  }

  if (sessionPhase === "SIGNED_OUT") {
    return (
      <SignInScreen
        onNavigateSignUp={() => router.push("/sign-up")}
        onNavigateRecover={() => router.push("/recover-password")}
        onNavigateDiagnostics={() => router.push("/diagnostics")}
        onSignedIn={() => router.replace("/")}
      />
    );
  }

  return <>{children}</>;
}

const styles = StyleSheet.create({
  checkingBlock: {
    gap: 8,
  },
  heading: {
    fontWeight: "700",
    color: colors.textPrimary,
  },
});
