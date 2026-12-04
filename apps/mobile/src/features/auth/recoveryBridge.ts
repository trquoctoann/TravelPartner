import { parseAuthCallbackUrl } from "@/platform/auth/authClient";

type RecoveryListener = (token: string | null) => void;

/**
 * Process-local transient RAM bridge for password-recovery callback tokens.
 *
 * Strictly in-memory (never written to disk, SecureStore, or Expo Router URL params/history)
 * so `+native-intent.ts` can strip `#access_token=...` from `travelpartner://auth/callback`
 * before Expo Router resolves the route, while `AppProviders` consumes and clears the token.
 */
let pendingRecoveryToken: string | null = null;
const listeners = new Set<RecoveryListener>();

function notifyListeners(): void {
  for (const listener of listeners) {
    listener(pendingRecoveryToken);
  }
}

export function getPendingRecoveryToken(): string | null {
  return pendingRecoveryToken;
}

export function setPendingRecoveryToken(token: string | null): void {
  const normalized = token && token.trim().length > 0 ? token.trim() : null;
  if (pendingRecoveryToken === normalized) {
    return;
  }
  pendingRecoveryToken = normalized;
  notifyListeners();
}

export function clearPendingRecoveryToken(): void {
  setPendingRecoveryToken(null);
}

export function subscribePendingRecoveryToken(listener: RecoveryListener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function normalizeCallbackCandidateUrl(rawUrl: string, expectedRedirectUrl: string): string {
  const trimmed = rawUrl.trim();
  if (!trimmed.startsWith("/")) {
    return trimmed;
  }
  try {
    const expected = new URL(expectedRedirectUrl.trim());
    const expectedRelPath = `/${expected.host}${expected.pathname}`.replace(/\/+$/, "").toLowerCase();
    const match = trimmed.match(/^([^?#]*)(.*)$/);
    const incomingPath = (match?.[1] ?? "").replace(/\/+$/, "").toLowerCase();
    if (incomingPath === expectedRelPath) {
      return `${expected.protocol}//${expected.host}${expected.pathname}${match?.[2] ?? ""}`;
    }
  } catch {
    return trimmed;
  }
  return trimmed;
}

function matchesAuthCallbackDestination(candidateUrl: string, expectedRedirectUrl: string): boolean {
  try {
    const incoming = new URL(candidateUrl.trim());
    const expected = new URL(expectedRedirectUrl.trim());
    const normPath = (p: string): string => p.replace(/\/+$/, "");
    return (
      incoming.protocol.toLowerCase() === expected.protocol.toLowerCase() &&
      incoming.host.toLowerCase() === expected.host.toLowerCase() &&
      normPath(incoming.pathname) === normPath(expected.pathname)
    );
  } catch {
    return false;
  }
}

/**
 * Processes an incoming deep-link or Expo Router system path against the configured
 * `authRedirectUrl` (e.g., `travelpartner://auth/callback`).
 *
 * - Captures recovery `#access_token=...&type=recovery` tokens strictly in RAM.
 * - Rewrites any auth callback URL to `/reset-password` with all sensitive fragments/query
 *   parameters stripped so Expo Router never shows an unmatched route or leaks tokens into
 *   navigation state.
 */
export function handleAuthCallbackIntentUrl(
  rawPath: string,
  expectedRedirectUrl: string
): { readonly handled: boolean; readonly targetPath: string } {
  if (!rawPath || !rawPath.trim()) {
    return { handled: false, targetPath: rawPath };
  }

  const normalized = normalizeCallbackCandidateUrl(rawPath, expectedRedirectUrl);
  const parsed = parseAuthCallbackUrl(normalized, expectedRedirectUrl);

  if (parsed.kind === "SESSION" && parsed.type === "recovery" && parsed.accessToken) {
    setPendingRecoveryToken(parsed.accessToken);
    return { handled: true, targetPath: "/reset-password" };
  }

  if (matchesAuthCallbackDestination(normalized, expectedRedirectUrl)) {
    // Callback matched destination without a valid recovery session (e.g., expired/error link
    // or email confirmation callback): clear stale recovery token and land cleanly on a matched route.
    if (parsed.kind === "ERROR" || parsed.kind === "IGNORED") {
      clearPendingRecoveryToken();
      return { handled: true, targetPath: "/reset-password" };
    }
    clearPendingRecoveryToken();
    return { handled: true, targetPath: "/" };
  }

  return { handled: false, targetPath: rawPath };
}
