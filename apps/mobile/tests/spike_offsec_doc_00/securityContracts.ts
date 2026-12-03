/**
 * Pure TypeScript, Hermes-compatible offline security contracts and allowlist telemetry scrubber.
 *
 * Shared cleanly between the host OFFSEC-01 engine (`offlineSecurityEngine.ts`) and the isolated
 * native Android closure harness (`spike_android_closure/nativeAdapters.ts`) with ZERO `node:*`
 * imports or Node-only globals.
 */

export type OfflineSecurityErrorCode =
  | "VAULT_LOCKED"
  | "KEY_UNAVAILABLE"
  | "KEY_VAULT_PAYLOAD_TOO_LARGE"
  | "WIPE_PENDING_ACCESS_DENIED"
  | "ACCOUNT_ISOLATION_VIOLATION"
  | "DECRYPTION_OR_INTEGRITY_FAILED"
  | "CACHE_ENTRY_NOT_FOUND"
  | "SESSION_REVOKED";

export class OfflineSecurityError extends Error {
  constructor(
    readonly code: OfflineSecurityErrorCode,
    message: string
  ) {
    super(message);
    this.name = "OfflineSecurityError";
  }
}

export type CrashPoint = "AFTER_JOURNAL" | "AFTER_KEY_DESTROY" | "MID_FILE_PURGE";

export class SimulatedCrashError extends Error {
  constructor(
    readonly crashPoint: CrashPoint,
    readonly wipeId: string
  ) {
    super(`Simulated process crash during wipe at phase ${crashPoint} (wipeId=${wipeId}).`);
    this.name = "SimulatedCrashError";
  }
}

/**
 * Port abstracting platform key storage (`expo-secure-store` backed by Android Keystore / iOS
 * Keychain on physical hardware). Only small key material may ever be stored here.
 */
export interface KeyVaultPort {
  readonly runtimeKind: "HOST_SIMULATED_KEY_VAULT" | "HARDWARE_KEYSTORE";
  readonly isHardwareBacked: boolean;
  getItem(key: string): Promise<string | null>;
  setItem(key: string, value: string): Promise<void>;
  /**
   * Atomically persists `value` only when `key` does not yet exist and returns the winning
   * persisted value so concurrent key provisioning never overwrites an existing key.
   */
  setItemIfAbsent(key: string, value: string): Promise<{ created: boolean; value: string }>;
  deleteItem(key: string): Promise<void>;
  listKeys(): Promise<string[]>;
}

export type WipeScopeKind = "ACCOUNT_FULL" | "SCOPE_SELECTIVE";
export type WipeReason = "LOGOUT" | "REMOTE_SESSION_REVOKED" | "SCOPE_REVOKED";
export type WipePhase = "JOURNALED" | "KEYS_DESTROYED";

export interface PendingWipeEntry {
  readonly wipeId: string;
  readonly accountHash: string;
  readonly accountDirName: string;
  readonly kind: WipeScopeKind;
  readonly scopeHash?: string;
  readonly reason: WipeReason;
  readonly createdAtMs: number;
  phase: WipePhase;
  readonly targetKeyNames: string[];
  readonly targetBlobRelPaths: string[];
}

export interface WipeRecoveryReport {
  readonly recoveredWipeIds: string[];
  readonly keysDeleted: number;
  readonly filesRemoved: number;
  readonly remainingPendingWipes: number;
}

const MOBILE_SENSITIVE_VALUE_PATTERNS: readonly RegExp[] = [
  /Bearer\s+[A-Za-z0-9\-._~+/]+=*/gi,
  /\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b/g,
  /https?:\/\/[^\s?]+\?[^\s]*(?:token|sig|signature|x-amz-signature|x-amz-credential|x-amz-security-token|apikey|api_key|secret)=[^\s]*/gi,
  /((?:token|sig|signature|x-amz-signature|x-amz-credential|x-amz-security-token|apikey|api_key|secret|password|grant|auth)=)[^&\s]+/gi,
  /\bSYNTH-(?:PASSPORT|PNR|QR|DOC)-[A-Za-z0-9-]+\b/gi,
  /\b((?:passport|visa|id[\s_-]?card|national[\s_-]?id|policy)(?:[\s_-]*(?:no\.?|num(?:ber)?))?(?:\s*[:=#]\s*|\s+))[A-Z0-9][A-Z0-9-]{4,19}\b/gi,
  /\b((?:pnr(?:[\s_-]*(?:code|num(?:ber)?))?|booking(?:[\s_-]*(?:code|ref(?:erence)?))?|confirmation(?:[\s_-]*(?:code|num(?:ber)?))?|record[\s_-]+locator)(?:\s*[:=#]\s*|\s+))[A-Z0-9]{5,10}\b/gi,
  /\b((?:qr(?:[\s_-]*(?:payload|code|data))?|barcode|mrz)\s*[:=#]\s*)[^\s,;]+/gi,
  /\bP<[A-Z]{3}[A-Z<]{6,}\b/g,
  /(?:[A-Za-z]:\\|\/(?:Users|home|var|data|storage|tmp)\/)[^\s,;]+/g,
  /\b(file(?:name)?(?:\s*[:=#]\s*|\s+))[^,;\n]{1,120}\.(?:pdf|png|jpe?g|webp|heic|enc|db(?:-wal|-shm)?)\b/gi,
  /\b[A-Za-z0-9._-]{1,120}\.(?:pdf|png|jpe?g|webp|heic|enc|db(?:-wal|-shm)?)\b/gi,
];

export const ALLOWED_MOBILE_LOG_FIELDS: ReadonlySet<string> = new Set([
  "event",
  "route",
  "method",
  "statusCode",
  "status_code",
  "errorCode",
  "error_code",
  "requestId",
  "request_id",
  "correlationId",
  "correlation_id",
  "durationMs",
  "duration_ms",
  "retryCount",
  "retry_count",
  "count",
  "platform",
  "appVersion",
  "app_version",
  "environment",
  "wipePhase",
  "wipe_phase",
  "reason",
  "documentCategory",
  "document_category",
  "storageProvider",
  "storage_provider",
]);

export const ALLOWED_MOBILE_DIAGNOSTIC_REASONS: ReadonlySet<string> = new Set([
  "LOGOUT",
  "REMOTE_SESSION_REVOKED",
  "SCOPE_REVOKED",
  "VAULT_LOCKED",
  "KEY_UNAVAILABLE",
  "WIPE_PENDING",
  "OFFLINE_CACHE_MISS",
  "AUTH_EXPIRED",
  "NETWORK_UNAVAILABLE",
  "INTEGRITY_FAILED",
  "PERMISSION_DENIED",
]);

const ALLOWED_HTTP_METHODS: ReadonlySet<string> = new Set([
  "GET",
  "POST",
  "PUT",
  "PATCH",
  "DELETE",
  "HEAD",
  "OPTIONS",
]);

const ALLOWED_PLATFORMS: ReadonlySet<string> = new Set(["android", "ios", "host", "web"]);
const ALLOWED_ENVIRONMENTS: ReadonlySet<string> = new Set([
  "local",
  "development",
  "staging",
  "production",
]);
const ALLOWED_WIPE_PHASES: ReadonlySet<string> = new Set([
  "JOURNALED",
  "KEYS_DESTROYED",
  "FILES_PURGED",
  "RECOVERED",
]);
const ALLOWED_DOCUMENT_CATEGORIES: ReadonlySet<string> = new Set([
  "PASSPORT",
  "VISA",
  "ID_CARD",
  "INSURANCE",
  "BOARDING_PASS",
  "HOTEL_VOUCHER",
  "TICKET",
  "OTHER",
]);
const ALLOWED_STORAGE_PROVIDERS: ReadonlySet<string> = new Set(["local", "supabase", "s3"]);
const NUMERIC_MOBILE_LOG_FIELDS: ReadonlySet<string> = new Set([
  "statusCode",
  "status_code",
  "durationMs",
  "duration_ms",
  "retryCount",
  "retry_count",
  "count",
]);

const SAFE_EVENT_NAME_RE = /^[a-z][a-z0-9._-]{1,79}$/;
const SAFE_ERROR_CODE_RE = /^[A-Z][A-Z0-9_]{1,63}$/;
const SAFE_OPAQUE_ID_RE = /^[A-Za-z0-9_-]{4,64}$/;
const SAFE_APP_VERSION_RE = /^\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]{1,24})?$/;
const SAFE_ROUTE_TEMPLATE_RE = /^\/[A-Za-z0-9_./{}-]{0,160}$/;

export function sanitizeMobileLogString(value: string): string {
  let sanitized = value;
  for (const pattern of MOBILE_SENSITIVE_VALUE_PATTERNS) {
    sanitized = sanitized.replace(pattern, (...args: unknown[]) => {
      const capturedPrefix = typeof args[1] === "string" ? args[1] : undefined;
      return capturedPrefix !== undefined ? `${capturedPrefix}[REDACTED]` : "[REDACTED]";
    });
  }
  return sanitized;
}

function sanitizeRouteTemplate(route: string): string {
  const withoutQuery = route.split("?")[0]?.split("#")[0] ?? "";
  const scrubbed = sanitizeMobileLogString(withoutQuery);
  if (!SAFE_ROUTE_TEMPLATE_RE.test(scrubbed) || scrubbed.includes("[REDACTED]")) {
    return "/[REDACTED]";
  }
  return scrubbed;
}

function validateAllowlistedStringField(key: string, value: string): string | null {
  switch (key) {
    case "event":
      return SAFE_EVENT_NAME_RE.test(value) && sanitizeMobileLogString(value) === value
        ? value
        : null;
    case "route":
      return sanitizeRouteTemplate(value);
    case "method":
      return ALLOWED_HTTP_METHODS.has(value) ? value : null;
    case "errorCode":
    case "error_code":
      return SAFE_ERROR_CODE_RE.test(value) ? value : null;
    case "requestId":
    case "request_id":
    case "correlationId":
    case "correlation_id":
      return SAFE_OPAQUE_ID_RE.test(value) &&
        !value.startsWith("eyJ") &&
        sanitizeMobileLogString(value) === value
        ? value
        : null;
    case "platform":
      return ALLOWED_PLATFORMS.has(value) ? value : null;
    case "appVersion":
    case "app_version":
      return SAFE_APP_VERSION_RE.test(value) ? value : null;
    case "environment":
      return ALLOWED_ENVIRONMENTS.has(value) ? value : null;
    case "wipePhase":
    case "wipe_phase":
      return ALLOWED_WIPE_PHASES.has(value) ? value : null;
    case "reason":
      return ALLOWED_MOBILE_DIAGNOSTIC_REASONS.has(value) ? value : null;
    case "documentCategory":
    case "document_category":
      return ALLOWED_DOCUMENT_CATEGORIES.has(value) ? value : null;
    case "storageProvider":
    case "storage_provider":
      return ALLOWED_STORAGE_PROVIDERS.has(value) ? value : null;
    default:
      return null;
  }
}

export function redactMobileLogPayload(payload: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(payload)) {
    if (!ALLOWED_MOBILE_LOG_FIELDS.has(key) || value === null || value === undefined) {
      continue;
    }
    if (NUMERIC_MOBILE_LOG_FIELDS.has(key)) {
      if (typeof value === "number" && Number.isFinite(value)) {
        out[key] = value;
      }
      continue;
    }
    if (typeof value === "string") {
      const validated = validateAllowlistedStringField(key, value);
      if (validated !== null) {
        out[key] = validated;
      }
    }
  }
  return out;
}
