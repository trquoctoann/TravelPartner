/**
 * Isolated ARCH-01 physical Android device preflight & evidence validation kernel.
 *
 * Lives strictly under `apps/mobile/tests/spike_arch_sync_01/` so zero spike code
 * enters the production Android Metro/Hermes JS bundle. Enforces strict separation
 * between host/bundle checks and genuine physical Android device execution.
 */

export type AdbDeviceState =
  | "device"
  | "unauthorized"
  | "no_permissions"
  | "offline"
  | "recovery"
  | "unknown";

export type AdbTransportType = "WIRELESS_ADB" | "USB_ADB" | "UNKNOWN";

export interface AdbDeviceEntry {
  readonly serial: string;
  readonly state: AdbDeviceState;
  readonly transport: AdbTransportType;
  readonly isEmulator: boolean;
  readonly product: string | null;
  readonly model: string | null;
  readonly device: string | null;
  readonly transportId: string | null;
}

export interface HostAndroidProbe {
  readonly javaMajorVersion: number | null;
  readonly androidSdkDir: string | null;
  readonly hasPlatformApi35: boolean;
  readonly hasBuildTools35: boolean;
  readonly adbPath: string | null;
  readonly sdkmanagerPath: string | null;
  readonly easPath: string | null;
  readonly hasEasJson: boolean;
  readonly hasExpoDevClient: boolean;
  readonly expoConfigValid: boolean;
  readonly androidPackage: string | null;
  readonly adbDevices: readonly AdbDeviceEntry[];
}

export type PreflightOverallStatus = "READY_FOR_PHYSICAL_DEVICE" | "BLOCKED_ON_PREREQUISITES";

export interface AndroidPreflightAssessment {
  readonly overallStatus: PreflightOverallStatus;
  readonly localBuildReady: boolean;
  readonly easBuildReady: boolean;
  readonly adbReady: boolean;
  readonly authorizedPhysicalDevices: readonly AdbDeviceEntry[];
  readonly emulatorDevices: readonly AdbDeviceEntry[];
  readonly unauthorizedDevices: readonly AdbDeviceEntry[];
  readonly offlineDevices: readonly AdbDeviceEntry[];
  readonly blockingCodes: readonly string[];
}

export type EvidenceExecutionMode =
  | "PHYSICAL_ANDROID_DEVICE"
  | "ANDROID_EMULATOR"
  | "HOST_JEST_ONLY"
  | "METRO_BUNDLE_EXPORT_ONLY";

export interface PhysicalDeviceEvidenceRecord {
  readonly executionMode: EvidenceExecutionMode;
  readonly transport?: AdbTransportType;
  readonly deviceSerial: string;
  readonly manufacturer: string;
  readonly model: string;
  readonly androidRelease: string;
  readonly apiLevel: number;
  readonly buildFingerprint: string;
  readonly applicationId: string;
  readonly apkSha256: string;
  readonly keystoreAuthVerified: boolean;
  readonly apiForwardingRemovedDuringOfflinePhases: boolean;
  readonly offlinePhaseBackendRequestCount: number;
  readonly offlineCreateColdRestartVerified: boolean;
  readonly onlineSyncRlsVerified: boolean;
  readonly offlineReadAfterColdRestartVerified: boolean;
  readonly logcatJwtLeakCount: number;
  readonly serverLogJwtLeakCount: number;
  readonly matchedCorrelationIds: readonly string[];
  readonly talkBackVerified: boolean;
  readonly talkBackRemovedByOwnerDecision?: boolean;
  readonly fontScale200Verified: boolean;
  readonly fontScaleOemMaxVerified?: boolean;
  readonly observedMaxFontScale?: number;
  readonly fontScaleOemCeilingAccepted?: boolean;
}

export interface EvidenceValidationResult {
  readonly valid: boolean;
  readonly errors: readonly string[];
}

const SHA256_HEX_RE = /^[0-9a-f]{64}$/i;
const EMULATOR_MARKERS = ["sdk_gphone", "generic_x86", "ranchu", "goldfish", "vbox86", "genymotion"];

export function parseJavaMajorVersion(versionOutput: string): number | null {
  const match = /version\s+"(\d+)(?:\.(\d+))?/i.exec(versionOutput);
  if (!match) {
    return null;
  }
  const first = Number.parseInt(match[1] ?? "", 10);
  if (!Number.isFinite(first) || first <= 0) {
    return null;
  }
  if (first === 1) {
    const legacyMinor = Number.parseInt(match[2] ?? "", 10);
    return Number.isFinite(legacyMinor) ? legacyMinor : null;
  }
  return first;
}

function isEmulatorIdentifier(
  serial: string,
  product: string | null,
  model: string | null,
  device: string | null
): boolean {
  if (serial.toLowerCase().startsWith("emulator-")) {
    return true;
  }
  const combined = `${product ?? ""} ${model ?? ""} ${device ?? ""}`.toLowerCase();
  return EMULATOR_MARKERS.some((marker) => combined.includes(marker));
}

function detectAdbTransport(serial: string, extraTokens: readonly string[]): AdbTransportType {
  if (serial.includes("._adb-tls-connect._tcp") || serial.includes("._adb-tls-pairing._tcp")) {
    return "WIRELESS_ADB";
  }
  if (/^(?:\d{1,3}(?:\.\d{1,3}){3}|\[[0-9a-fA-F:]+\]):\d{1,5}$/.test(serial)) {
    return "WIRELESS_ADB";
  }
  if (extraTokens.some((token) => token.startsWith("usb:"))) {
    return "USB_ADB";
  }
  return serial.toLowerCase().startsWith("emulator-") ? "UNKNOWN" : "USB_ADB";
}

export function parseAdbDevicesOutput(raw: string): AdbDeviceEntry[] {
  const entries: AdbDeviceEntry[] = [];
  for (const rawLine of raw.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("List of devices") || line.startsWith("*")) {
      continue;
    }
    const tokens = line.split(/\s+/);
    const serial = tokens[0];
    const stateRaw = tokens[1];
    if (!serial || !stateRaw) {
      continue;
    }
    const isNoPermissions = stateRaw === "no" && tokens[2] === "permissions";
    const state: AdbDeviceState = isNoPermissions
      ? "no_permissions"
      : stateRaw === "device" ||
          stateRaw === "unauthorized" ||
          stateRaw === "offline" ||
          stateRaw === "recovery"
        ? stateRaw
        : "unknown";

    let product: string | null = null;
    let model: string | null = null;
    let device: string | null = null;
    let transportId: string | null = null;
    const extraTokens = tokens.slice(isNoPermissions ? 3 : 2);
    for (const token of extraTokens) {
      const idx = token.indexOf(":");
      if (idx <= 0) {
        continue;
      }
      const key = token.slice(0, idx);
      const val = token.slice(idx + 1);
      if (key === "product") {
        product = val;
      } else if (key === "model") {
        model = val;
      } else if (key === "device") {
        device = val;
      } else if (key === "transport_id") {
        transportId = val;
      }
    }

    entries.push({
      serial,
      state,
      transport: detectAdbTransport(serial, extraTokens),
      isEmulator: isEmulatorIdentifier(serial, product, model, device),
      product,
      model,
      device,
      transportId,
    });
  }
  return entries;
}

export function evaluateAndroidDevicePreflight(
  probe: HostAndroidProbe
): AndroidPreflightAssessment {
  const blockingCodes: string[] = [];

  const jdkReady = probe.javaMajorVersion !== null && probe.javaMajorVersion >= 17;
  const sdkReady = probe.androidSdkDir !== null && probe.hasPlatformApi35 && probe.hasBuildTools35;
  const localBuildReady = jdkReady && sdkReady;
  const easBuildReady = probe.easPath !== null && probe.hasEasJson && probe.hasExpoDevClient;
  const adbReady = probe.adbPath !== null;

  if (!probe.expoConfigValid || probe.androidPackage !== "com.travelpartner.mobile") {
    blockingCodes.push("EXPO_CONFIG_INVALID");
  }

  if (!localBuildReady && !easBuildReady) {
    if (!jdkReady) {
      blockingCodes.push("JDK_17_REQUIRED");
    }
    if (probe.androidSdkDir === null) {
      blockingCodes.push("ANDROID_SDK_MISSING");
    } else {
      if (!probe.hasPlatformApi35) {
        blockingCodes.push("ANDROID_PLATFORM_35_MISSING");
      }
      if (!probe.hasBuildTools35) {
        blockingCodes.push("ANDROID_BUILD_TOOLS_35_MISSING");
      }
    }
  }

  if (!adbReady) {
    blockingCodes.push("ADB_MISSING");
  }

  const authorizedPhysicalDevices = probe.adbDevices.filter(
    (d) => d.state === "device" && !d.isEmulator
  );
  const emulatorDevices = probe.adbDevices.filter((d) => d.isEmulator);
  const unauthorizedDevices = probe.adbDevices.filter(
    (d) => (d.state === "unauthorized" || d.state === "no_permissions") && !d.isEmulator
  );
  const offlineDevices = probe.adbDevices.filter((d) => d.state === "offline" && !d.isEmulator);

  if (authorizedPhysicalDevices.length === 0) {
    if (unauthorizedDevices.length > 0) {
      blockingCodes.push("DEVICE_UNAUTHORIZED");
    }
    if (offlineDevices.length > 0) {
      blockingCodes.push("DEVICE_OFFLINE");
    }
    if (emulatorDevices.length > 0) {
      blockingCodes.push("EMULATOR_ONLY_NOT_ACCEPTED");
    }
    blockingCodes.push("NO_PHYSICAL_ANDROID_DEVICE");
  }

  const overallStatus: PreflightOverallStatus =
    blockingCodes.length === 0 ? "READY_FOR_PHYSICAL_DEVICE" : "BLOCKED_ON_PREREQUISITES";

  return {
    overallStatus,
    localBuildReady,
    easBuildReady,
    adbReady,
    authorizedPhysicalDevices,
    emulatorDevices,
    unauthorizedDevices,
    offlineDevices,
    blockingCodes,
  };
}

export function validatePhysicalDeviceEvidenceRecord(
  record: PhysicalDeviceEvidenceRecord
): EvidenceValidationResult {
  const errors: string[] = [];

  if (record.executionMode !== "PHYSICAL_ANDROID_DEVICE") {
    errors.push(`HOST_OR_EMULATOR_EVIDENCE_REJECTED:${record.executionMode}`);
  }
  if (record.transport !== undefined && record.transport !== "WIRELESS_ADB" && record.transport !== "USB_ADB") {
    errors.push(`UNSUPPORTED_ADB_TRANSPORT:${record.transport}`);
  }
  if (!record.deviceSerial.trim()) {
    errors.push("MISSING_DEVICE_SERIAL");
  } else if (isEmulatorIdentifier(record.deviceSerial, null, record.model, record.buildFingerprint)) {
    errors.push("EMULATOR_EVIDENCE_REJECTED");
  }
  if (!record.manufacturer.trim()) {
    errors.push("MISSING_MANUFACTURER");
  }
  if (!record.model.trim()) {
    errors.push("MISSING_MODEL");
  }
  if (!record.androidRelease.trim()) {
    errors.push("MISSING_ANDROID_RELEASE");
  }
  if (!Number.isInteger(record.apiLevel) || record.apiLevel < 30) {
    errors.push("UNSUPPORTED_ANDROID_API_LEVEL");
  }
  if (!record.buildFingerprint.trim()) {
    errors.push("MISSING_BUILD_FINGERPRINT");
  }
  if (record.applicationId !== "com.travelpartner.mobile") {
    errors.push("INVALID_APPLICATION_ID");
  }
  if (!SHA256_HEX_RE.test(record.apkSha256)) {
    errors.push("INVALID_APK_SHA256");
  }
  if (!record.keystoreAuthVerified) {
    errors.push("KEYSTORE_AUTH_NOT_VERIFIED");
  }
  if (!record.apiForwardingRemovedDuringOfflinePhases) {
    errors.push("OFFLINE_API_FORWARDING_NOT_REMOVED");
  }
  if (record.offlinePhaseBackendRequestCount !== 0) {
    errors.push("OFFLINE_PHASE_BACKEND_REQUESTS_DETECTED");
  }
  if (!record.offlineCreateColdRestartVerified) {
    errors.push("OFFLINE_CREATE_COLD_RESTART_NOT_VERIFIED");
  }
  if (!record.onlineSyncRlsVerified) {
    errors.push("ONLINE_SYNC_RLS_NOT_VERIFIED");
  }
  if (!record.offlineReadAfterColdRestartVerified) {
    errors.push("OFFLINE_READ_AFTER_COLD_RESTART_NOT_VERIFIED");
  }
  if (record.logcatJwtLeakCount !== 0) {
    errors.push("LOGCAT_JWT_LEAK_DETECTED");
  }
  if (record.serverLogJwtLeakCount !== 0) {
    errors.push("SERVER_LOG_JWT_LEAK_DETECTED");
  }
  if (record.matchedCorrelationIds.filter((id) => id.trim().length > 0).length === 0) {
    errors.push("MISSING_TELEMETRY_CORRELATION_IDS");
  }
  if (!record.talkBackVerified && !record.talkBackRemovedByOwnerDecision) {
    errors.push("TALKBACK_SANITY_NOT_VERIFIED");
  }
  const oemMaxFontScaleAccepted =
    record.fontScaleOemMaxVerified === true &&
    record.fontScaleOemCeilingAccepted === true &&
    typeof record.observedMaxFontScale === "number" &&
    Number.isFinite(record.observedMaxFontScale) &&
    record.observedMaxFontScale >= 1.45;
  if (!record.fontScale200Verified && !oemMaxFontScaleAccepted) {
    errors.push("FONT_SCALE_MAX_OR_200_NOT_VERIFIED");
  }

  return {
    valid: errors.length === 0,
    errors,
  };
}
