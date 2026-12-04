import { DEFAULT_AUTH_REDIRECT_URL, loadMobileConfig } from "@/bootstrap/config";
import { handleAuthCallbackIntentUrl } from "@/features/auth/recoveryBridge";

function resolveConfiguredRedirectUrl(): string {
  try {
    return loadMobileConfig().authRedirectUrl;
  } catch {
    return DEFAULT_AUTH_REDIRECT_URL;
  }
}

/**
 * Expo Router native deep-link interceptor: rewrites `travelpartner://auth/callback`
 * links to `/reset-password` (capturing any recovery token strictly in transient RAM and
 * stripping `#access_token=...` before route matching).
 */
export function redirectSystemPath(options: {
  readonly path: string;
  readonly initial: boolean;
}): string {
  const { targetPath } = handleAuthCallbackIntentUrl(
    options.path,
    resolveConfiguredRedirectUrl()
  );
  return targetPath;
}
