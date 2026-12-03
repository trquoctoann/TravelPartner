/**
 * Combined Physical Android Closure Evidence Validator (`ARCH-01` + `OFFSEC-01` + `DOC-00`).
 *
 * Enforces fail-closed physical-device evidence rules across:
 * - `AC-AD-01`..`AC-AD-08`: Physical Android ARCH-01 offline create -> cold restart -> sync ->
 *   cold restart offline read with corrected `adb reverse --remove tcp:8000` API isolation.
 * - `AC-HD-01`..`AC-HD-08`: Hardware Android Keystore, native SQLCipher non-plaintext DB header,
 *   encrypted `.enc` cache, multi-account + logout/revocation + interrupted-wipe recovery,
 *   built APK `allowBackup="false"` + `data_extraction_rules.xml`, `FLAG_SECURE` app-switcher
 *   protection, live `DOC-00` Vault round-trip, and `adb logcat` zero-secret leak audit.
 */

import {
  type AdbTransportType,
  type EvidenceValidationResult,
  type PhysicalDeviceEvidenceRecord,
  validatePhysicalDeviceEvidenceRecord,
} from "../spike_arch_sync_01/androidDevicePreflight";

export type CombinedExecutionMode =
  | "PHYSICAL_ANDROID_DEVICE"
  | "ANDROID_EMULATOR"
  | "HOST_JEST_ONLY"
  | "METRO_BUNDLE_EXPORT_ONLY"
  | "PREBUILD_CONFIG_ONLY";

export type HardwareKeystoreSecurityLevel =
  | "STRONGBOX"
  | "TRUSTED_ENVIRONMENT"
  | "SOFTWARE"
  | "UNKNOWN";

export interface CombinedAndroidClosureEvidenceRecord
  extends Omit<PhysicalDeviceEvidenceRecord, "executionMode" | "transport"> {
  readonly executionMode: CombinedExecutionMode;
  readonly transport: Exclude<AdbTransportType, "UNKNOWN">;
  readonly embeddedDebugJsBundleVerified: boolean;
  // Separate Mode A (API isolation with wireless/USB ADB connected) vs Mode B (genuine Airplane Mode)
  readonly modeAApiIsolationVerified: boolean;
  readonly modeAApiIsolationBackendRequestCount: number;
  readonly modeBGenuineOfflineVerified: boolean;
  readonly modeBOfflineBackendRequestCount: number;
  // OFFSEC-01 & DOC-00 Hardware Checks (AC-HD-01 .. AC-HD-08)
  readonly secureStoreHardwareAvailable: boolean;
  readonly hardwareKeystoreSecurityLevel: HardwareKeystoreSecurityLevel;
  readonly keystoreInsideSecureHardware: boolean;
  readonly keystoreKeySurvivedForceStop: boolean;
  readonly keystoreKeySurvivedColdReboot: boolean;
  readonly sqlcipherCipherVersion: string;
  readonly sqlcipherHeaderNotPlaintextSqlite: boolean;
  readonly sqlcipherPlaintextLeakCount: number;
  readonly encryptedCachePlaintextLeakCount: number;
  readonly multiAccountIsolationVerifiedOnDevice: boolean;
  readonly logoutAndRevocationWipeVerifiedOnDevice: boolean;
  readonly interruptedWipeRecoveryVerifiedAfterForceStop: boolean;
  readonly apkManifestAllowBackupFalse: boolean;
  readonly apkManifestDataExtractionRulesPresent: boolean;
  readonly apkManifestNoGlobalCleartext: boolean;
  readonly flagSecureAppSwitcherVerified: boolean;
  readonly doc00UploadDownloadIdorRevokeVerified: boolean;
  readonly logcatSensitiveSecretLeakCount: number;
  readonly serverLogSensitiveSecretLeakCount: number;
}

export function validateCombinedAndroidClosureEvidence(
  record: CombinedAndroidClosureEvidenceRecord
): EvidenceValidationResult {
  const errors: string[] = [];

  if (record.executionMode !== "PHYSICAL_ANDROID_DEVICE") {
    errors.push(`NON_PHYSICAL_DEVICE_EVIDENCE_REJECTED:${record.executionMode}`);
  } else {
    const baseCheck = validatePhysicalDeviceEvidenceRecord({
      ...record,
      executionMode: "PHYSICAL_ANDROID_DEVICE",
    });
    errors.push(...baseCheck.errors);
  }

  // Embedded JS bundle & separated Mode A (API isolation) vs Mode B (genuine Airplane Mode) checks.
  if (record.transport !== "WIRELESS_ADB" && record.transport !== "USB_ADB") {
    errors.push(`AC-AD-01:INVALID_TRANSPORT:${String(record.transport)}`);
  }
  if (!record.embeddedDebugJsBundleVerified) {
    errors.push("AC-AD-02:EMBEDDED_DEBUG_JS_BUNDLE_NOT_VERIFIED");
  }
  if (!record.modeAApiIsolationVerified) {
    errors.push("AC-AD-04:MODE_A_API_ISOLATION_NOT_VERIFIED");
  }
  if (record.modeAApiIsolationBackendRequestCount !== 0) {
    errors.push("AC-AD-04:MODE_A_BACKEND_REQUESTS_DETECTED");
  }
  if (!record.modeBGenuineOfflineVerified) {
    errors.push("AC-AD-04:MODE_B_GENUINE_AIRPLANE_OFFLINE_NOT_VERIFIED");
  }
  if (record.modeBOfflineBackendRequestCount !== 0) {
    errors.push("AC-AD-04:MODE_B_BACKEND_REQUESTS_DETECTED");
  }

  // AC-HD-01: Hardware Android Keystore key protection (distinguished from mere SecureStore API check).
  if (!record.secureStoreHardwareAvailable) {
    errors.push("AC-HD-01:SECURE_STORE_HARDWARE_UNAVAILABLE");
  }
  if (
    !record.keystoreInsideSecureHardware ||
    (record.hardwareKeystoreSecurityLevel !== "STRONGBOX" &&
      record.hardwareKeystoreSecurityLevel !== "TRUSTED_ENVIRONMENT")
  ) {
    errors.push(`AC-HD-01:HARDWARE_KEYSTORE_NOT_VERIFIED:${record.hardwareKeystoreSecurityLevel}`);
  }
  if (!record.keystoreKeySurvivedForceStop) {
    errors.push("AC-HD-01:KEYSTORE_KEY_FORCE_STOP_NOT_VERIFIED");
  }
  if (!record.keystoreKeySurvivedColdReboot) {
    errors.push("AC-HD-01:KEYSTORE_KEY_COLD_REBOOT_NOT_VERIFIED");
  }

  // AC-HD-02: Native SQLCipher binary database encryption.
  if (!record.sqlcipherCipherVersion.trim()) {
    errors.push("AC-HD-02:SQLCIPHER_VERSION_MISSING");
  }
  if (!record.sqlcipherHeaderNotPlaintextSqlite) {
    errors.push("AC-HD-02:SQLITE_HEADER_STILL_PLAINTEXT");
  }
  if (record.sqlcipherPlaintextLeakCount !== 0) {
    errors.push("AC-HD-02:SQLCIPHER_PLAINTEXT_LEAK_DETECTED");
  }

  // AC-HD-03: Encrypted `.enc` file cache inspection.
  if (record.encryptedCachePlaintextLeakCount !== 0) {
    errors.push("AC-HD-03:ENCRYPTED_CACHE_PLAINTEXT_LEAK_DETECTED");
  }

  // AC-HD-04: Account isolation, logout/revocation cleanup, interrupted-wipe recovery.
  if (!record.multiAccountIsolationVerifiedOnDevice) {
    errors.push("AC-HD-04:MULTI_ACCOUNT_ISOLATION_NOT_VERIFIED");
  }
  if (!record.logoutAndRevocationWipeVerifiedOnDevice) {
    errors.push("AC-HD-04:LOGOUT_REVOCATION_WIPE_NOT_VERIFIED");
  }
  if (!record.interruptedWipeRecoveryVerifiedAfterForceStop) {
    errors.push("AC-HD-04:INTERRUPTED_WIPE_RECOVERY_NOT_VERIFIED");
  }

  // AC-HD-05: OS backup exclusion & no global cleartext in built APK manifest.
  if (!record.apkManifestAllowBackupFalse) {
    errors.push("AC-HD-05:APK_ALLOW_BACKUP_NOT_FALSE");
  }
  if (!record.apkManifestDataExtractionRulesPresent) {
    errors.push("AC-HD-05:APK_DATA_EXTRACTION_RULES_MISSING");
  }
  if (!record.apkManifestNoGlobalCleartext) {
    errors.push("AC-HD-05:APK_GLOBAL_CLEARTEXT_ENABLED");
  }

  // AC-HD-06: App-switcher / screen privacy (`FLAG_SECURE`).
  if (!record.flagSecureAppSwitcherVerified) {
    errors.push("AC-HD-06:FLAG_SECURE_APP_SWITCHER_NOT_VERIFIED");
  }

  // AC-HD-07: Live DOC-00 private document upload, grant download, IDOR 403, and revocation.
  if (!record.doc00UploadDownloadIdorRevokeVerified) {
    errors.push("AC-HD-07:DOC00_DEVICE_FLOW_NOT_VERIFIED");
  }

  // AC-HD-08: Zero sensitive leaks in `adb logcat` and backend JSON logs.
  if (record.logcatSensitiveSecretLeakCount !== 0) {
    errors.push("AC-HD-08:LOGCAT_SENSITIVE_LEAK_DETECTED");
  }
  if (record.serverLogSensitiveSecretLeakCount !== 0) {
    errors.push("AC-HD-08:SERVER_LOG_SENSITIVE_LEAK_DETECTED");
  }

  return {
    valid: errors.length === 0,
    errors,
  };
}
