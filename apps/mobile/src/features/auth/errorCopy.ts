import type { TFunction } from "i18next";

import { ApiProblemError, ApiTransportError } from "@/platform/api/errors";
import { AuthProviderError } from "@/platform/auth/authClient";

export function isValidEmailInput(email: string): boolean {
  const trimmed = email.trim();
  return trimmed.length >= 3 && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmed);
}

export function mapAuthErrorToMessage(error: unknown, t: TFunction): string {
  if (error instanceof AuthProviderError) {
    switch (error.kind) {
      case "INVALID_CREDENTIALS":
        return t("authScreens.errorInvalidCredentials");
      case "EMAIL_NOT_CONFIRMED":
        return t("authScreens.errorEmailNotConfirmed");
      case "USER_ALREADY_EXISTS":
        return t("authScreens.errorUserExists");
      case "WEAK_PASSWORD":
        return t("authScreens.errorWeakPassword");
      case "RATE_LIMITED":
        return t("authScreens.errorRateLimited");
      case "NETWORK_OFFLINE":
      case "REQUEST_TIMEOUT":
        return t("authScreens.errorOffline");
      default:
        return t("authScreens.errorGeneric");
    }
  }
  if (error instanceof ApiTransportError) {
    return error.kind === "NETWORK_OFFLINE" || error.kind === "REQUEST_TIMEOUT"
      ? t("authScreens.errorOffline")
      : t("authScreens.errorGeneric");
  }
  if (error instanceof ApiProblemError) {
    return error.detail;
  }
  return t("authScreens.errorGeneric");
}
