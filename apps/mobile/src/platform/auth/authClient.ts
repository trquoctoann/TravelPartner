/**
 * Ordinary first-party Supabase Auth (GoTrue REST) client for native R1.0 mobile flows.
 *
 * Explicitly does NOT use Supabase OAuth 2.1 Server or `@supabase/supabase-js` DB clients.
 * Strictly sends the publishable `apikey` header ONLY to `authBaseUrl` (never to FastAPI)
 * and never embeds user passwords, tokens, or `apikey` values in thrown errors.
 */

import {
  type MobileEnvironment,
  validateAuthBaseUrl,
  validateAuthPublishableKey,
  validateAuthRedirectUrl,
} from "../../bootstrap/config";

export interface AuthUserSummary {
  readonly id: string;
  readonly email: string | null;
}

export interface AuthSessionTokens {
  readonly accessToken: string;
  readonly refreshToken: string;
  readonly tokenType: string;
  readonly expiresIn: number;
  readonly expiresAtEpochSec: number;
  readonly user?: AuthUserSummary;
}

export type SignUpResult =
  | {
      readonly status: "AUTHENTICATED";
      readonly session: AuthSessionTokens;
    }
  | {
      readonly status: "EMAIL_CONFIRMATION_REQUIRED";
      readonly userId: string | null;
      readonly email: string;
    };

export type AuthLogoutScope = "local" | "global";

export type AuthErrorKind =
  | "TERMINAL_REFRESH_REJECTED"
  | "INVALID_CREDENTIALS"
  | "EMAIL_NOT_CONFIRMED"
  | "USER_ALREADY_EXISTS"
  | "WEAK_PASSWORD"
  | "INVALID_REQUEST"
  | "RATE_LIMITED"
  | "NETWORK_OFFLINE"
  | "REQUEST_TIMEOUT"
  | "PROVIDER_UNAVAILABLE"
  | "UNEXPECTED_RESPONSE";

export class AuthProviderError extends Error {
  readonly kind: AuthErrorKind;
  readonly status?: number;
  readonly providerCode?: string;
  readonly isTerminalRefreshRejection: boolean;
  readonly isTransient: boolean;

  constructor(
    kind: AuthErrorKind,
    message: string,
    opts?: {
      readonly status?: number;
      readonly providerCode?: string;
      readonly isTerminalRefreshRejection?: boolean;
    }
  ) {
    super(message);
    this.name = "AuthProviderError";
    this.kind = kind;
    this.status = opts?.status;
    this.providerCode = opts?.providerCode;
    this.isTerminalRefreshRejection =
      opts?.isTerminalRefreshRejection ?? kind === "TERMINAL_REFRESH_REJECTED";
    this.isTransient =
      kind === "NETWORK_OFFLINE" ||
      kind === "REQUEST_TIMEOUT" ||
      kind === "PROVIDER_UNAVAILABLE";
  }
}

export interface AuthProviderClient {
  signUp(input: {
    readonly email: string;
    readonly password: string;
    readonly redirectTo?: string;
  }): Promise<SignUpResult>;
  signInWithPassword(input: {
    readonly email: string;
    readonly password: string;
  }): Promise<AuthSessionTokens>;
  refreshSession(refreshToken: string): Promise<AuthSessionTokens>;
  recoverPassword(input: {
    readonly email: string;
    readonly redirectTo?: string;
  }): Promise<void>;
  updatePassword(input: {
    readonly accessToken: string;
    readonly newPassword: string;
  }): Promise<AuthUserSummary>;
  signOut(input: {
    readonly accessToken: string;
    readonly scope: AuthLogoutScope;
  }): Promise<void>;
}

export interface SupabaseAuthClientOptions {
  readonly authBaseUrl: string;
  readonly publishableKey: string;
  readonly redirectUrl: string;
  readonly environment?: MobileEnvironment;
  readonly timeoutMs?: number;
  readonly fetchImpl?: typeof fetch;
  readonly nowEpochSec?: () => number;
}

export type AuthCallbackParseResult =
  | {
      readonly kind: "SESSION";
      readonly type: string | null;
      readonly accessToken: string;
      readonly refreshToken: string | null;
      readonly expiresIn: number | null;
      readonly expiresAtEpochSec: number | null;
    }
  | {
      readonly kind: "ERROR";
      readonly errorCode: string;
      readonly description: string;
    }
  | {
      readonly kind: "IGNORED";
    };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function readOptionalString(record: Record<string, unknown>, key: string): string | null {
  const value = record[key];
  return typeof value === "string" && value.trim().length > 0 ? value.trim() : null;
}

function parseUserSummary(raw: unknown): AuthUserSummary | undefined {
  if (!isRecord(raw)) {
    return undefined;
  }
  const id = readOptionalString(raw, "id");
  if (!id) {
    return undefined;
  }
  const email = readOptionalString(raw, "email");
  return { id, email };
}

function parseSessionTokens(
  raw: unknown,
  nowEpochSec: () => number
): AuthSessionTokens | null {
  if (!isRecord(raw)) {
    return null;
  }
  const sessionObj = isRecord(raw.session) ? raw.session : raw;
  const accessToken = readOptionalString(sessionObj, "access_token");
  const refreshToken = readOptionalString(sessionObj, "refresh_token");
  if (!accessToken || !refreshToken) {
    return null;
  }

  const rawExpiresIn = sessionObj.expires_in;
  const expiresIn =
    typeof rawExpiresIn === "number" && Number.isFinite(rawExpiresIn) && rawExpiresIn > 0
      ? Math.floor(rawExpiresIn)
      : 3600;

  const rawExpiresAt = sessionObj.expires_at;
  const expiresAtEpochSec =
    typeof rawExpiresAt === "number" && Number.isFinite(rawExpiresAt) && rawExpiresAt > 0
      ? Math.floor(rawExpiresAt)
      : Math.floor(nowEpochSec()) + expiresIn;

  const tokenType = readOptionalString(sessionObj, "token_type") ?? "bearer";
  const user = parseUserSummary(raw.user ?? sessionObj.user);

  return {
    accessToken,
    refreshToken,
    tokenType,
    expiresIn,
    expiresAtEpochSec,
    ...(user ? { user } : {}),
  };
}

function extractGoTrueErrorCode(body: unknown): string | undefined {
  if (!isRecord(body)) {
    return undefined;
  }
  const candidates = [body.error_code, body.error, body.code];
  for (const candidate of candidates) {
    if (typeof candidate === "string" && candidate.trim().length > 0) {
      return candidate.trim().toLowerCase();
    }
  }
  return undefined;
}

function extractGoTrueSafeText(body: unknown): string {
  if (!isRecord(body)) {
    return "";
  }
  const candidates = [body.msg, body.error_description, body.message];
  for (const candidate of candidates) {
    if (typeof candidate === "string" && candidate.trim().length > 0) {
      return candidate.trim().toLowerCase();
    }
  }
  return "";
}

function classifyProviderError(params: {
  readonly status: number;
  readonly body: unknown;
  readonly operation:
    | "signup"
    | "signin"
    | "refresh"
    | "recover"
    | "update_password"
    | "logout";
}): AuthProviderError {
  const { status, body, operation } = params;
  const providerCode = extractGoTrueErrorCode(body);
  const hint = extractGoTrueSafeText(body);

  if (status >= 500) {
    return new AuthProviderError(
      "PROVIDER_UNAVAILABLE",
      `Authentication provider returned HTTP ${status}.`,
      { status, providerCode }
    );
  }

  if (status === 429 || providerCode === "over_request_rate_limit" || providerCode === "over_email_send_rate_limit") {
    return new AuthProviderError(
      "RATE_LIMITED",
      "Too many authentication attempts. Please try again shortly.",
      { status, providerCode }
    );
  }

  // On token refresh, ANY 400/401/403 rejection (e.g. invalid_grant, refresh_token_not_found,
  // refresh_token_already_used, session_not_found) MUST fail closed as a terminal refresh
  // rejection so the mobile client engages the protected-data lock and checks session-status.
  if (operation === "refresh" && (status === 400 || status === 401 || status === 403)) {
    return new AuthProviderError(
      "TERMINAL_REFRESH_REJECTED",
      "Session refresh was rejected by the authentication provider.",
      {
        status,
        providerCode,
        isTerminalRefreshRejection: true,
      }
    );
  }

  if (
    providerCode === "email_not_confirmed" ||
    hint.includes("email not confirmed")
  ) {
    return new AuthProviderError(
      "EMAIL_NOT_CONFIRMED",
      "Email address must be confirmed before signing in.",
      { status, providerCode }
    );
  }

  if (
    providerCode === "user_already_exists" ||
    providerCode === "email_exists" ||
    hint.includes("already registered") ||
    hint.includes("already exists")
  ) {
    return new AuthProviderError(
      "USER_ALREADY_EXISTS",
      "An account with this email address already exists.",
      { status, providerCode }
    );
  }

  if (
    providerCode === "weak_password" ||
    hint.includes("weak password") ||
    hint.includes("password should be at least")
  ) {
    return new AuthProviderError(
      "WEAK_PASSWORD",
      "Password does not meet security requirements.",
      { status, providerCode }
    );
  }

  if (
    operation === "signin" &&
    (status === 400 ||
      status === 401 ||
      providerCode === "invalid_credentials" ||
      providerCode === "invalid_grant")
  ) {
    return new AuthProviderError(
      "INVALID_CREDENTIALS",
      "Invalid email or password.",
      { status, providerCode }
    );
  }

  if (status === 400 || status === 401 || status === 403 || status === 422) {
    return new AuthProviderError(
      "INVALID_REQUEST",
      `Authentication request was rejected (HTTP ${status}).`,
      { status, providerCode }
    );
  }

  return new AuthProviderError(
    "UNEXPECTED_RESPONSE",
    `Authentication provider returned unexpected HTTP ${status}.`,
    { status, providerCode }
  );
}

/**
 * Safely parses a `travelpartner://auth/callback` recovery/confirmation deep link without
 * logging tokens or accepting mismatched origins/schemes.
 */
export function parseAuthCallbackUrl(
  rawUrl: string,
  expectedRedirectUrl: string
): AuthCallbackParseResult {
  let incoming: URL;
  let expected: URL;
  try {
    incoming = new URL(rawUrl.trim());
    expected = new URL(expectedRedirectUrl.trim());
  } catch {
    return { kind: "IGNORED" };
  }

  const normPath = (p: string): string => p.replace(/\/+$/, "");
  if (
    incoming.protocol.toLowerCase() !== expected.protocol.toLowerCase() ||
    incoming.host.toLowerCase() !== expected.host.toLowerCase() ||
    normPath(incoming.pathname) !== normPath(expected.pathname)
  ) {
    return { kind: "IGNORED" };
  }

  const rawFragment = incoming.hash.startsWith("#") ? incoming.hash.slice(1) : incoming.hash;
  const fragmentParams = new URLSearchParams(rawFragment);
  const queryParams = incoming.searchParams;

  const errorCode =
    fragmentParams.get("error_code") ??
    fragmentParams.get("error") ??
    queryParams.get("error_code") ??
    queryParams.get("error");
  if (errorCode) {
    const description =
      fragmentParams.get("error_description") ??
      queryParams.get("error_description") ??
      "Authentication callback returned an error.";
    return {
      kind: "ERROR",
      errorCode: errorCode.trim(),
      description: description.trim(),
    };
  }

  const accessToken = fragmentParams.get("access_token")?.trim() ?? "";
  if (!accessToken) {
    return { kind: "IGNORED" };
  }
  const refreshToken = fragmentParams.get("refresh_token")?.trim() || null;
  const type = fragmentParams.get("type")?.trim() || queryParams.get("type")?.trim() || null;
  const rawExpiresIn = fragmentParams.get("expires_in");
  const rawExpiresAt = fragmentParams.get("expires_at");
  const parsedExpiresIn = rawExpiresIn ? Number.parseInt(rawExpiresIn, 10) : Number.NaN;
  const parsedExpiresAt = rawExpiresAt ? Number.parseInt(rawExpiresAt, 10) : Number.NaN;

  return {
    kind: "SESSION",
    type,
    accessToken,
    refreshToken,
    expiresIn: Number.isFinite(parsedExpiresIn) && parsedExpiresIn > 0 ? parsedExpiresIn : null,
    expiresAtEpochSec:
      Number.isFinite(parsedExpiresAt) && parsedExpiresAt > 0 ? parsedExpiresAt : null,
  };
}

export class SupabaseAuthClient implements AuthProviderClient {
  readonly authBaseUrl: string;
  readonly redirectUrl: string;
  private readonly publishableKey: string;
  private readonly timeoutMs: number;
  private readonly fetchImpl: typeof fetch;
  private readonly nowEpochSec: () => number;

  constructor(options: SupabaseAuthClientOptions) {
    const env = options.environment ?? "local";
    this.authBaseUrl = validateAuthBaseUrl(options.authBaseUrl, env);
    this.publishableKey = validateAuthPublishableKey(options.publishableKey, env);
    this.redirectUrl = validateAuthRedirectUrl(options.redirectUrl);
    this.timeoutMs = options.timeoutMs ?? 8000;
    this.fetchImpl = options.fetchImpl ?? globalThis.fetch;
    this.nowEpochSec = options.nowEpochSec ?? (() => Math.floor(Date.now() / 1000));
  }

  private async requestJson(params: {
    readonly path: string;
    readonly method: "POST" | "PUT";
    readonly operation:
      | "signup"
      | "signin"
      | "refresh"
      | "recover"
      | "update_password"
      | "logout";
    readonly body?: Record<string, unknown>;
    readonly bearerToken?: string;
    readonly allowEmptySuccessBody?: boolean;
  }): Promise<unknown> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);
    const headers: Record<string, string> = {
      Accept: "application/json",
      apikey: this.publishableKey,
      "Cache-Control": "no-store",
    };
    if (params.body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    if (params.bearerToken) {
      headers.Authorization = `Bearer ${params.bearerToken}`;
    }

    let response: Response;
    try {
      response = await this.fetchImpl(`${this.authBaseUrl}${params.path}`, {
        method: params.method,
        cache: "no-store",
        headers,
        ...(params.body !== undefined ? { body: JSON.stringify(params.body) } : {}),
        signal: controller.signal,
      });
    } catch (error) {
      if (error instanceof Error && error.name === "AbortError") {
        throw new AuthProviderError(
          "REQUEST_TIMEOUT",
          "Request to authentication provider timed out."
        );
      }
      throw new AuthProviderError(
        "NETWORK_OFFLINE",
        "Unable to reach authentication provider. Check your network connection."
      );
    } finally {
      clearTimeout(timer);
    }

    const rawText = await response.text();
    let parsedBody: unknown = null;
    if (rawText.trim().length > 0) {
      try {
        parsedBody = JSON.parse(rawText) as unknown;
      } catch {
        if (!response.ok) {
          throw classifyProviderError({
            status: response.status,
            body: null,
            operation: params.operation,
          });
        }
        throw new AuthProviderError(
          "UNEXPECTED_RESPONSE",
          "Authentication provider returned a malformed non-JSON response.",
          { status: response.status }
        );
      }
    }

    if (!response.ok) {
      throw classifyProviderError({
        status: response.status,
        body: parsedBody,
        operation: params.operation,
      });
    }

    if (!params.allowEmptySuccessBody && parsedBody === null) {
      throw new AuthProviderError(
        "UNEXPECTED_RESPONSE",
        "Authentication provider returned an empty response body.",
        { status: response.status }
      );
    }

    return parsedBody;
  }

  async signUp(input: {
    readonly email: string;
    readonly password: string;
    readonly redirectTo?: string;
  }): Promise<SignUpResult> {
    const email = input.email.trim();
    if (!email || !input.password) {
      throw new AuthProviderError("INVALID_REQUEST", "Email and password are required.");
    }
    const redirect = validateAuthRedirectUrl(input.redirectTo ?? this.redirectUrl);
    const query = `?redirect_to=${encodeURIComponent(redirect)}`;
    const body = await this.requestJson({
      path: `/signup${query}`,
      method: "POST",
      operation: "signup",
      body: { email, password: input.password },
    });

    const session = parseSessionTokens(body, this.nowEpochSec);
    if (session) {
      return { status: "AUTHENTICATED", session };
    }

    if (isRecord(body)) {
      const userObj = isRecord(body.user) ? body.user : body;
      const userId = readOptionalString(userObj, "id");
      const confirmedEmail = readOptionalString(userObj, "email") ?? email;
      if (userId || readOptionalString(userObj, "confirmation_sent_at")) {
        return {
          status: "EMAIL_CONFIRMATION_REQUIRED",
          userId,
          email: confirmedEmail,
        };
      }
    }

    throw new AuthProviderError(
      "UNEXPECTED_RESPONSE",
      "Authentication provider returned an unrecognized sign-up payload."
    );
  }

  async signInWithPassword(input: {
    readonly email: string;
    readonly password: string;
  }): Promise<AuthSessionTokens> {
    const email = input.email.trim();
    if (!email || !input.password) {
      throw new AuthProviderError("INVALID_REQUEST", "Email and password are required.");
    }
    const body = await this.requestJson({
      path: "/token?grant_type=password",
      method: "POST",
      operation: "signin",
      body: { email, password: input.password },
    });
    const session = parseSessionTokens(body, this.nowEpochSec);
    if (!session) {
      throw new AuthProviderError(
        "UNEXPECTED_RESPONSE",
        "Authentication provider did not return valid session tokens."
      );
    }
    return session;
  }

  async refreshSession(refreshToken: string): Promise<AuthSessionTokens> {
    const trimmed = refreshToken.trim();
    if (!trimmed) {
      throw new AuthProviderError(
        "INVALID_REQUEST",
        "A non-empty refresh token is required."
      );
    }
    const body = await this.requestJson({
      path: "/token?grant_type=refresh_token",
      method: "POST",
      operation: "refresh",
      body: { refresh_token: trimmed },
    });
    const session = parseSessionTokens(body, this.nowEpochSec);
    if (!session) {
      throw new AuthProviderError(
        "UNEXPECTED_RESPONSE",
        "Authentication provider did not return valid rotated session tokens."
      );
    }
    return session;
  }

  async recoverPassword(input: {
    readonly email: string;
    readonly redirectTo?: string;
  }): Promise<void> {
    const email = input.email.trim();
    if (!email) {
      throw new AuthProviderError("INVALID_REQUEST", "Email address is required.");
    }
    const redirect = validateAuthRedirectUrl(input.redirectTo ?? this.redirectUrl);
    await this.requestJson({
      path: `/recover?redirect_to=${encodeURIComponent(redirect)}`,
      method: "POST",
      operation: "recover",
      body: { email },
      allowEmptySuccessBody: true,
    });
  }

  async updatePassword(input: {
    readonly accessToken: string;
    readonly newPassword: string;
  }): Promise<AuthUserSummary> {
    const token = input.accessToken.trim();
    if (!token || !input.newPassword) {
      throw new AuthProviderError(
        "INVALID_REQUEST",
        "Recovery access token and new password are required."
      );
    }
    const body = await this.requestJson({
      path: "/user",
      method: "PUT",
      operation: "update_password",
      bearerToken: token,
      body: { password: input.newPassword },
    });
    const user = parseUserSummary(body);
    if (!user) {
      throw new AuthProviderError(
        "UNEXPECTED_RESPONSE",
        "Authentication provider returned an unrecognized user update payload."
      );
    }
    return user;
  }

  async signOut(input: {
    readonly accessToken: string;
    readonly scope: AuthLogoutScope;
  }): Promise<void> {
    const token = input.accessToken.trim();
    if (!token) {
      throw new AuthProviderError(
        "INVALID_REQUEST",
        "Access token is required to revoke the provider session."
      );
    }
    await this.requestJson({
      path: `/logout?scope=${encodeURIComponent(input.scope)}`,
      method: "POST",
      operation: "logout",
      bearerToken: token,
      allowEmptySuccessBody: true,
    });
  }
}
