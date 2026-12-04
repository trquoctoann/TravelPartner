export type MobileEnvironment = "local" | "staging" | "production";

export interface MobileConfig {
  readonly environment: MobileEnvironment;
  readonly apiBaseUrl: string;
  readonly authBaseUrl: string;
  readonly authPublishableKey: string;
  readonly authRedirectUrl: string;
  readonly requestTimeoutMs: number;
}

export interface MobileEnvInput {
  readonly EXPO_PUBLIC_ENVIRONMENT?: string;
  readonly EXPO_PUBLIC_API_BASE_URL?: string;
  readonly EXPO_PUBLIC_AUTH_BASE_URL?: string;
  readonly EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY?: string;
  readonly EXPO_PUBLIC_AUTH_REDIRECT_URL?: string;
  readonly EXPO_PUBLIC_HTTP_TIMEOUT_MS?: string;
}

const LOCAL_HTTP_HOSTS = new Set(["localhost", "127.0.0.1", "::1", "10.0.2.2"]);
export const DEFAULT_LOCAL_API_BASE_URL = "http://127.0.0.1:8000";
export const DEFAULT_LOCAL_AUTH_BASE_URL = "http://127.0.0.1:8001/auth/v1";
export const DEFAULT_LOCAL_AUTH_PUBLISHABLE_KEY = "local-dev-publishable-key";
export const DEFAULT_AUTH_REDIRECT_URL = "travelpartner://auth/callback";

export function readExpoPublicEnv(): MobileEnvInput {
  // Expo's Babel transform only inlines static dot-notation process.env.EXPO_PUBLIC_* reads.
  return {
    EXPO_PUBLIC_ENVIRONMENT: process.env.EXPO_PUBLIC_ENVIRONMENT,
    EXPO_PUBLIC_API_BASE_URL: process.env.EXPO_PUBLIC_API_BASE_URL,
    EXPO_PUBLIC_AUTH_BASE_URL: process.env.EXPO_PUBLIC_AUTH_BASE_URL,
    EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY: process.env.EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY,
    EXPO_PUBLIC_AUTH_REDIRECT_URL: process.env.EXPO_PUBLIC_AUTH_REDIRECT_URL,
    EXPO_PUBLIC_HTTP_TIMEOUT_MS: process.env.EXPO_PUBLIC_HTTP_TIMEOUT_MS,
  };
}

function validateHttpBaseUrl(
  rawUrl: string,
  environment: MobileEnvironment,
  envVarName: string
): string {
  const trimmed = rawUrl.trim();
  if (!trimmed) {
    throw new Error(`${envVarName} must not be empty.`);
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new Error(`${envVarName} must be a valid HTTP(S) URL.`);
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error(`${envVarName} must use http or https.`);
  }
  if (parsed.username || parsed.password) {
    throw new Error(`${envVarName} must not embed credentials.`);
  }

  const host = parsed.hostname.toLowerCase();
  if (parsed.protocol === "http:") {
    const isLocalLoopback = environment === "local" && LOCAL_HTTP_HOSTS.has(host);
    if (!isLocalLoopback) {
      throw new Error(`${envVarName} must use HTTPS outside local loopback.`);
    }
  }

  return trimmed.replace(/\/+$/, "");
}

export function validateApiBaseUrl(rawUrl: string, environment: MobileEnvironment): string {
  return validateHttpBaseUrl(rawUrl, environment, "EXPO_PUBLIC_API_BASE_URL");
}

export function validateAuthBaseUrl(rawUrl: string, environment: MobileEnvironment): string {
  return validateHttpBaseUrl(rawUrl, environment, "EXPO_PUBLIC_AUTH_BASE_URL");
}

export function validateAuthPublishableKey(
  rawKey: string,
  environment: MobileEnvironment
): string {
  const trimmed = rawKey.trim();
  if (!trimmed) {
    throw new Error(
      `EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY must not be empty in ${environment} environment.`
    );
  }
  if (trimmed.toLowerCase().includes("service_role")) {
    throw new Error(
      "EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY must be a public publishable/anon key, never a service_role key."
    );
  }
  return trimmed;
}

export function validateAuthRedirectUrl(rawUrl: string): string {
  const trimmed = rawUrl.trim();
  if (!trimmed) {
    throw new Error("EXPO_PUBLIC_AUTH_REDIRECT_URL must not be empty.");
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new Error("EXPO_PUBLIC_AUTH_REDIRECT_URL must be a valid URL.");
  }

  if (parsed.username || parsed.password) {
    throw new Error("EXPO_PUBLIC_AUTH_REDIRECT_URL must not embed credentials.");
  }
  if (parsed.protocol !== "travelpartner:" && parsed.protocol !== "https:") {
    throw new Error(
      "EXPO_PUBLIC_AUTH_REDIRECT_URL must use the travelpartner:// app scheme or https://."
    );
  }
  return trimmed.replace(/\/+$/, "");
}

export function loadMobileConfig(env?: MobileEnvInput): MobileConfig {
  const resolvedEnv = env ?? readExpoPublicEnv();
  const rawEnv = (resolvedEnv.EXPO_PUBLIC_ENVIRONMENT ?? "local").trim().toLowerCase();
  if (rawEnv !== "local" && rawEnv !== "staging" && rawEnv !== "production") {
    throw new Error("EXPO_PUBLIC_ENVIRONMENT must be local, staging, or production.");
  }
  const environment: MobileEnvironment = rawEnv;

  const defaultApiUrl = environment === "local" ? DEFAULT_LOCAL_API_BASE_URL : "";
  const apiBaseUrl = validateApiBaseUrl(
    resolvedEnv.EXPO_PUBLIC_API_BASE_URL ?? defaultApiUrl,
    environment
  );

  const defaultAuthUrl = environment === "local" ? DEFAULT_LOCAL_AUTH_BASE_URL : "";
  const authBaseUrl = validateAuthBaseUrl(
    resolvedEnv.EXPO_PUBLIC_AUTH_BASE_URL ?? defaultAuthUrl,
    environment
  );

  const defaultPublishableKey =
    environment === "local" ? DEFAULT_LOCAL_AUTH_PUBLISHABLE_KEY : "";
  const authPublishableKey = validateAuthPublishableKey(
    resolvedEnv.EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY ?? defaultPublishableKey,
    environment
  );

  const authRedirectUrl = validateAuthRedirectUrl(
    resolvedEnv.EXPO_PUBLIC_AUTH_REDIRECT_URL ?? DEFAULT_AUTH_REDIRECT_URL
  );

  const rawTimeout = resolvedEnv.EXPO_PUBLIC_HTTP_TIMEOUT_MS;
  const requestTimeoutMs = rawTimeout ? Number.parseInt(rawTimeout, 10) : 5000;
  if (!Number.isFinite(requestTimeoutMs) || requestTimeoutMs <= 0) {
    throw new Error("EXPO_PUBLIC_HTTP_TIMEOUT_MS must be a positive integer.");
  }

  return {
    environment,
    apiBaseUrl,
    authBaseUrl,
    authPublishableKey,
    authRedirectUrl,
    requestTimeoutMs,
  };
}
