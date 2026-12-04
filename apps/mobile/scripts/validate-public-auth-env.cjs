/**
 * Build-time guard rejecting privileged Supabase API keys (`sb_secret_*`, legacy `service_role`
 * or non-`anon` JWTs, or unrecognized key formats in `EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY`) BEFORE
 * Expo/Babel/Metro inlines `EXPO_PUBLIC_*` environment variables into a mobile bundle or native
 * prebuild.
 *
 * Mirror of `validateAuthPublishableKey()` in `apps/mobile/src/bootstrap/config.ts`.
 */

"use strict";

const DEFAULT_LOCAL_AUTH_PUBLISHABLE_KEY = "local-dev-publishable-key";
const PUBLISHABLE_KEY_RE = /^sb_publishable_[A-Za-z0-9._-]{8,}$/;
const SECRET_KEY_PREFIX_RE = /^sb_secret_/i;
const JWT_SHAPE_RE = /^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/;
const PRIVILEGED_JWT_ROLES = new Set([
  "service_role",
  "supabase_admin",
  "supabase_auth_admin",
  "supabase_storage_admin",
  "postgres",
]);

function decodeBase64UrlJsonObject(segment) {
  try {
    const normalized = segment.replace(/-/g, "+").replace(/_/g, "/");
    const padLen = (4 - (normalized.length % 4)) % 4;
    const padded = normalized + "=".repeat(padLen);
    const decoded = Buffer.from(padded, "base64").toString("utf8");
    const parsed = JSON.parse(decoded);
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      return parsed;
    }
    return null;
  } catch {
    return null;
  }
}

function inspectJwtRole(candidate) {
  if (!JWT_SHAPE_RE.test(candidate)) {
    return { isJwt: false, role: null, validStructure: false };
  }
  const parts = candidate.split(".");
  const header = decodeBase64UrlJsonObject(parts[0]);
  const payload = decodeBase64UrlJsonObject(parts[1]);
  if (!header || typeof header.alg !== "string" || !payload) {
    return { isJwt: true, role: null, validStructure: false };
  }
  const role = typeof payload.role === "string" ? payload.role.trim().toLowerCase() : null;
  return { isJwt: true, role, validStructure: true };
}

function validatePublicAuthKeyForEnv(rawKey, environment) {
  const trimmed = String(rawKey ?? "").trim();
  if (!trimmed) {
    throw new Error(
      `EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY must not be empty in ${environment} environment.`
    );
  }
  if (SECRET_KEY_PREFIX_RE.test(trimmed) || trimmed.toLowerCase().includes("service_role")) {
    throw new Error(
      "EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY must never contain a privileged Supabase secret or service_role key."
    );
  }
  if (PUBLISHABLE_KEY_RE.test(trimmed)) {
    return trimmed;
  }
  if (environment === "local" && trimmed === DEFAULT_LOCAL_AUTH_PUBLISHABLE_KEY) {
    return trimmed;
  }

  const jwtInfo = inspectJwtRole(trimmed);
  if (jwtInfo.isJwt) {
    if (jwtInfo.validStructure && jwtInfo.role === "anon") {
      return trimmed;
    }
    throw new Error(
      "EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY rejected a non-anon or malformed JWT; only public sb_publishable_* or legacy anon keys are permitted in mobile bundles."
    );
  }

  throw new Error(
    `EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY must be a public Supabase publishable (sb_publishable_*) or legacy anon JWT key${
      environment === "local" ? ` (or '${DEFAULT_LOCAL_AUTH_PUBLISHABLE_KEY}' in local)` : ""
    }.`
  );
}

/**
 * Scans `EXPO_PUBLIC_*` build environment variables before Expo/Babel inlines them into JS bundles.
 * - Rejects `sb_secret_*` or privileged Supabase JWTs in ANY `EXPO_PUBLIC_*` variable.
 * - When `EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY` is provided (or when `requireInNonLocal` is set outside
 *   `local`), enforces the strict public publishable / legacy `anon` allowlist.
 */
function assertSafePublicAuthEnv(env = process.env, options = {}) {
  const rawEnv = String(env.EXPO_PUBLIC_ENVIRONMENT ?? "local")
    .trim()
    .toLowerCase();
  const environment =
    rawEnv === "staging" || rawEnv === "production" || rawEnv === "local" ? rawEnv : "local";

  for (const [key, rawVal] of Object.entries(env)) {
    if (!key.startsWith("EXPO_PUBLIC_") || typeof rawVal !== "string") {
      continue;
    }
    const trimmed = rawVal.trim();
    if (!trimmed) {
      continue;
    }
    if (SECRET_KEY_PREFIX_RE.test(trimmed) || trimmed.toLowerCase().includes("service_role")) {
      throw new Error(
        `Refusing to bundle privileged Supabase secret in ${key}. Remove server credentials from EXPO_PUBLIC_* variables.`
      );
    }
    const jwtInfo = inspectJwtRole(trimmed);
    if (jwtInfo.isJwt && jwtInfo.role && PRIVILEGED_JWT_ROLES.has(jwtInfo.role)) {
      throw new Error(
        `Refusing to bundle privileged Supabase JWT (role=${jwtInfo.role}) in ${key}.`
      );
    }
  }

  const publishableKey = env.EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY;
  if (publishableKey !== undefined && publishableKey.trim() !== "") {
    validatePublicAuthKeyForEnv(publishableKey, environment);
  } else if (options.requireInNonLocal && environment !== "local") {
    validatePublicAuthKeyForEnv(publishableKey ?? "", environment);
  }
}

module.exports = {
  DEFAULT_LOCAL_AUTH_PUBLISHABLE_KEY,
  assertSafePublicAuthEnv,
  inspectJwtRole,
  validatePublicAuthKeyForEnv,
};
