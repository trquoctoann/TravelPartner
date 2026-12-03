/**
 * Isolated Metro Android bundle entry point for the physical Android closure harness.
 *
 * Strictly excluded from production `apps/mobile/app/` and `apps/mobile/src/`; bundled ONLY by
 * `check-closure-android-bundle.mjs` to prove the native harness and all of its shared imports
 * compile cleanly for Android/Hermes with zero Node-only module references.
 */

import { SyncCoordinator } from "../spike_arch_sync_01/syncCoordinator";
import { SyncStore } from "../spike_arch_sync_01/syncStore";
import {
  ALLOWED_MOBILE_DIAGNOSTIC_REASONS,
  ALLOWED_MOBILE_LOG_FIELDS,
  OfflineSecurityError,
  SimulatedCrashError,
  redactMobileLogPayload,
  sanitizeMobileLogString,
} from "../spike_offsec_doc_00/securityContracts";
import {
  ANDROID_EXPLICIT_FONT_FAMILY,
  CLOSURE_MAX_FONT_SCALE,
  computeAdaptiveClosureLayout,
  findOverflowingTokensAtScale,
  insertSoftBreakOpportunities,
} from "./closureFontLayout";
import {
  runFailClosedClosureBootstrap,
  writeDiagnosticReportAtomically,
} from "./closureStartupBootstrap";
import { validateCombinedAndroidClosureEvidence } from "./combinedEvidenceValidator";
import {
  ExpoEncryptedFileVault,
  ExpoSecureStoreKeyVault,
  ExpoSqlCipherAdapter,
  runNativeClosureWorkflow,
} from "./nativeAdapters";
import {
  base64ToBytes,
  bytesToBase64,
  bytesToHex,
  sha256HexPure,
  utf8ByteLength,
  utf8Decode,
  utf8Encode,
} from "./nativeSafePrimitives";

export const NATIVE_ANDROID_CLOSURE_HARNESS_EXPORTS = {
  ExpoSecureStoreKeyVault,
  ExpoSqlCipherAdapter,
  ExpoEncryptedFileVault,
  runNativeClosureWorkflow,
  SyncStore,
  SyncCoordinator,
  OfflineSecurityError,
  SimulatedCrashError,
  ALLOWED_MOBILE_LOG_FIELDS,
  ALLOWED_MOBILE_DIAGNOSTIC_REASONS,
  redactMobileLogPayload,
  sanitizeMobileLogString,
  validateCombinedAndroidClosureEvidence,
  runFailClosedClosureBootstrap,
  writeDiagnosticReportAtomically,
  ANDROID_EXPLICIT_FONT_FAMILY,
  CLOSURE_MAX_FONT_SCALE,
  computeAdaptiveClosureLayout,
  findOverflowingTokensAtScale,
  insertSoftBreakOpportunities,
  sha256HexPure,
  utf8Encode,
  utf8Decode,
  utf8ByteLength,
  bytesToHex,
  bytesToBase64,
  base64ToBytes,
};
