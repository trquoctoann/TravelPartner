export type MobileEnvironment = "local" | "staging" | "production";

export interface MobileConfig {
  readonly environment: MobileEnvironment;
  readonly apiBaseUrl: string;
  readonly requestTimeoutMs: number;
}

export interface MobileEnvInput {
  readonly EXPO_PUBLIC_ENVIRONMENT?: string;
  readonly EXPO_PUBLIC_API_BASE_URL?: string;
  readonly EXPO_PUBLIC_HTTP_TIMEOUT_MS?: string;
}

const LOCAL_HTTP_HOSTS = new Set(["localhost", "127.0.0.1", "::1", "10.0.2.2"]);

export function readExpoPublicEnv(): MobileEnvInput {
  // Expo's Babel transform only inlines static dot-notation process.env.EXPO_PUBLIC_* reads.
  return {
    EXPO_PUBLIC_ENVIRONMENT: process.env.EXPO_PUBLIC_ENVIRONMENT,
    EXPO_PUBLIC_API_BASE_URL: process.env.EXPO_PUBLIC_API_BASE_URL,
    EXPO_PUBLIC_HTTP_TIMEOUT_MS: process.env.EXPO_PUBLIC_HTTP_TIMEOUT_MS,
  };
}

export function validateApiBaseUrl(rawUrl: string, environment: MobileEnvironment): string {
  const trimmed = rawUrl.trim();
  if (!trimmed) {
    throw new Error("EXPO_PUBLIC_API_BASE_URL must not be empty.");
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new Error("EXPO_PUBLIC_API_BASE_URL must be a valid HTTP(S) URL.");
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error("EXPO_PUBLIC_API_BASE_URL must use http or https.");
  }
  if (parsed.username || parsed.password) {
    throw new Error("EXPO_PUBLIC_API_BASE_URL must not embed credentials.");
  }

  const host = parsed.hostname.toLowerCase();
  if (parsed.protocol === "http:") {
    const isLocalLoopback = environment === "local" && LOCAL_HTTP_HOSTS.has(host);
    if (!isLocalLoopback) {
      throw new Error("EXPO_PUBLIC_API_BASE_URL must use HTTPS outside local loopback.");
    }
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

  const defaultUrl = environment === "local" ? "http://127.0.0.1:8000" : "";
  const apiBaseUrl = validateApiBaseUrl(
    resolvedEnv.EXPO_PUBLIC_API_BASE_URL ?? defaultUrl,
    environment
  );

  const rawTimeout = resolvedEnv.EXPO_PUBLIC_HTTP_TIMEOUT_MS;
  const requestTimeoutMs = rawTimeout ? Number.parseInt(rawTimeout, 10) : 5000;
  if (!Number.isFinite(requestTimeoutMs) || requestTimeoutMs <= 0) {
    throw new Error("EXPO_PUBLIC_HTTP_TIMEOUT_MS must be a positive integer.");
  }

  return {
    environment,
    apiBaseUrl,
    requestTimeoutMs,
  };
}
