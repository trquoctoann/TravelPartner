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

const SUPABASE_PUBLISHABLE_KEY_RE = /^sb_publishable_[A-Za-z0-9._-]{8,}$/;
const SUPABASE_SECRET_KEY_PREFIX_RE = /^sb_secret_/i;
const JWT_SHAPE_RE = /^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/;
const BASE64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

function decodeBase64UrlJsonObject(segment: string): Record<string, unknown> | null {
  const normalized = segment.replace(/-/g, "+").replace(/_/g, "/");
  const padLen = (4 - (normalized.length % 4)) % 4;
  const padded = normalized + "=".repeat(padLen);

  const bytes: number[] = [];
  for (let i = 0; i < padded.length; i += 4) {
    const c0 = BASE64_CHARS.indexOf(padded[i] ?? "");
    const c1 = BASE64_CHARS.indexOf(padded[i + 1] ?? "");
    const ch2 = padded[i + 2] ?? "";
    const ch3 = padded[i + 3] ?? "";
    const c2 = ch2 === "=" ? 0 : BASE64_CHARS.indexOf(ch2);
    const c3 = ch3 === "=" ? 0 : BASE64_CHARS.indexOf(ch3);
    if (c0 < 0 || c1 < 0 || c2 < 0 || c3 < 0) {
      return null;
    }
    const triple = (c0 << 18) | (c1 << 12) | (c2 << 6) | c3;
    bytes.push((triple >> 16) & 0xff);
    if (ch2 !== "=") {
      bytes.push((triple >> 8) & 0xff);
    }
    if (ch3 !== "=") {
      bytes.push(triple & 0xff);
    }
  }

  // Decode UTF-8 JSON payload purely without Buffer/TextDecoder so Hermes and vm sandboxes match.
  let utf8 = "";
  let idx = 0;
  while (idx < bytes.length) {
    const b0 = bytes[idx] ?? 0;
    if (b0 < 0x80) {
      utf8 += String.fromCharCode(b0);
      idx += 1;
    } else if ((b0 & 0xe0) === 0xc0 && idx + 1 < bytes.length) {
      utf8 += String.fromCharCode(((b0 & 0x1f) << 6) | ((bytes[idx + 1] ?? 0) & 0x3f));
      idx += 2;
    } else if ((b0 & 0xf0) === 0xe0 && idx + 2 < bytes.length) {
      utf8 += String.fromCharCode(
        ((b0 & 0x0f) << 12) | (((bytes[idx + 1] ?? 0) & 0x3f) << 6) | ((bytes[idx + 2] ?? 0) & 0x3f)
      );
      idx += 3;
    } else if ((b0 & 0xf8) === 0xf0 && idx + 3 < bytes.length) {
      const cp =
        (((b0 & 0x07) << 18) |
          (((bytes[idx + 1] ?? 0) & 0x3f) << 12) |
          (((bytes[idx + 2] ?? 0) & 0x3f) << 6) |
          ((bytes[idx + 3] ?? 0) & 0x3f)) -
        0x10000;
      utf8 += String.fromCharCode(0xd800 + (cp >> 10), 0xdc00 + (cp & 0x3ff));
      idx += 4;
    } else {
      return null;
    }
  }

  try {
    const parsed: unknown = JSON.parse(utf8);
    if (typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
    return null;
  } catch {
    return null;
  }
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
  if (
    SUPABASE_SECRET_KEY_PREFIX_RE.test(trimmed) ||
    trimmed.toLowerCase().includes("service_role")
  ) {
    throw new Error(
      "EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY must be a public Supabase publishable/anon key, never a sb_secret_* or service_role key."
    );
  }
  if (SUPABASE_PUBLISHABLE_KEY_RE.test(trimmed)) {
    return trimmed;
  }
  if (environment === "local" && trimmed === DEFAULT_LOCAL_AUTH_PUBLISHABLE_KEY) {
    return trimmed;
  }
  if (JWT_SHAPE_RE.test(trimmed)) {
    const parts = trimmed.split(".");
    const header = decodeBase64UrlJsonObject(parts[0] ?? "");
    const payload = decodeBase64UrlJsonObject(parts[1] ?? "");
    const role = typeof payload?.role === "string" ? payload.role.trim().toLowerCase() : null;
    if (header && typeof header.alg === "string" && role === "anon") {
      return trimmed;
    }
    throw new Error(
      "EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY rejected a privileged, non-anon, or malformed JWT; only public sb_publishable_* or legacy anon keys are permitted."
    );
  }
  throw new Error(
    `EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY must be a public Supabase publishable (sb_publishable_*) or legacy anon JWT key${
      environment === "local" ? ` (or '${DEFAULT_LOCAL_AUTH_PUBLISHABLE_KEY}' in local)` : ""
    }.`
  );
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
