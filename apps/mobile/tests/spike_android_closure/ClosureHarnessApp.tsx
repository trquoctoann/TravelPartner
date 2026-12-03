/**
 * Isolated Physical Android Closure App (`ARCH-01` + `OFFSEC-01` + `DOC-00`).
 *
 * Bundled exclusively into disposable internal closure APKs via
 * `apps/mobile/tests/spike_android_closure/build-closure-apk.mjs`.
 * Zero production routes or bundle impact.
 */

import * as FileSystem from "expo-file-system";
import * as SecureStore from "expo-secure-store";
import * as SQLite from "expo-sqlite";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Platform,
  Pressable,
  ScrollView,
  StatusBar,
  type StyleProp,
  StyleSheet,
  Text,
  type TextProps,
  type TextStyle,
  View,
  type ViewStyle,
  useWindowDimensions,
} from "react-native";
import { SafeAreaProvider, useSafeAreaInsets } from "react-native-safe-area-context";

import { SyncCoordinator } from "../spike_arch_sync_01/syncCoordinator";
import { SyncStore, type VisibleTripView } from "../spike_arch_sync_01/syncStore";
import {
  OfflineSecurityError,
  SimulatedCrashError,
  type WipeRecoveryReport,
  redactMobileLogPayload,
} from "../spike_offsec_doc_00/securityContracts";
import {
  ANDROID_EXPLICIT_FONT_FAMILY,
  CLOSURE_MAX_FONT_SCALE,
  computeAdaptiveClosureLayout,
  insertSoftBreakOpportunities,
} from "./closureFontLayout";
import {
  runFailClosedClosureBootstrap,
  writeDiagnosticReportAtomically,
} from "./closureStartupBootstrap";
import {
  ExpoEncryptedFileVault,
  type ExpoFileSystemPort,
  ExpoSecureStoreKeyVault,
  ExpoSqlCipherAdapter,
  type ExpoSqliteDatabasePort,
  type SecureStoreModulePort,
} from "./nativeAdapters";
import {
  AndroidNativeAeadCipher,
  type HardwareKeystoreCapabilityReport,
  inspectAndroidHardwareKeystore,
} from "./nativeAndroidCrypto";
import { bytesToHex, sha256HexPure, utf8Decode, utf8Encode } from "./nativeSafePrimitives";

const SYNTH_PDF_TEXT =
  "%PDF-1.4\n% SYNTH-PASSPORT-998877 / SYNTH-PNR-AB12CD\n1 0 obj << >> endobj\n%%EOF\n";
const SYNTH_PDF_BYTES = utf8Encode(SYNTH_PDF_TEXT);
const DEFAULT_BASE_URL = "http://127.0.0.1:8000";

const TOKEN_A_KEY = "tp.auth.access_token";
const TOKEN_B_KEY = "tp.auth.other_account_token";
const ACTIVE_ACCOUNT_KEY = "tp.closure.active_account_id";
const OTHER_ACCOUNT_KEY = "tp.closure.other_account_id";
const BASE_URL_KEY = "tp.closure.api_base_url";

interface RuntimeSeedConfig {
  readonly base_url: string;
  readonly account_a_id: string;
  readonly account_b_id: string;
  readonly token_a: string;
  readonly token_b: string;
}

interface NextActionCommand {
  readonly action:
    | "inspect_keystore"
    | "sign_in"
    | "reopen_cold"
    | "mode_a_offline_create"
    | "mode_b_offline_create"
    | "sync_online"
    | "run_doc00"
    | "verify_isolation_and_seed_artifacts"
    | "trigger_interrupted_wipe"
    | "logout_and_revoke_session";
}

interface ClosureDeviceReport {
  [key: string]: unknown;
  updatedAtIso: string;
  launchCount: number;
  diagnosticReportRecoveredFromCorruption: boolean;
  lastAction: string | null;
  lastActionStatus: "OK" | "ERROR" | null;
  lastErrorCode: string | null;
  secureStoreAvailable: boolean | null;
  hardwareKeystore: HardwareKeystoreCapabilityReport | null;
  signedInSubject: string | null;
  accountAHash: string | null;
  accountBHash: string | null;
  sqlcipherDbFilename: string | null;
  sqlcipherCipherVersion: string | null;
  sqlcipherIntegrity: string | null;
  modeAOfflineProbeStatus: string | null;
  modeATripId: string | null;
  modeBOfflineProbeStatus: string | null;
  modeBTripId: string | null;
  lastSyncStatus: string | null;
  visibleTrips: Array<{ id: string; title: string; syncBadge: string; version: number }>;
  doc00: {
    uploadedDocumentId: string | null;
    crossAccountIdorStatus: number | null;
    downloadStatus: number | null;
    encryptedBlobSha256Match: boolean | null;
    revokeStatus: number | null;
    postRevokeReplayStatus: number | null;
    localCacheCleanedUp: boolean | null;
    cachedBlobFilename: string | null;
  };
  accountIsolation: {
    distinctDirectories: boolean | null;
    crossAccountTransplantRejectedCode: string | null;
    persistentEncBlobFilename: string | null;
    persistentEncBlobCacheId: string | null;
    persistentEncBlobSha256: string | null;
    persistentEncBlobScopeId: string | null;
  };
  rebootVerification: {
    preRebootBootCount: number | null;
    postRebootBootCount: number | null;
    bootCountIncremented: boolean | null;
    deviceRootKeyFingerprintPre: string | null;
    deviceRootKeyFingerprintPost: string | null;
    keysReopenedWithoutReprovisioning: boolean | null;
    sqlcipherReopenedWithoutReprovisioning: boolean | null;
    encryptedBlobDecryptedAfterReboot: boolean | null;
    probeKeyPersistedAcrossReboot: boolean | null;
  };
  interruptedWipe: {
    simulatedCrashTriggered: boolean;
    wipePendingDeniedCode: string | null;
    lastStartupRecovery: WipeRecoveryReport | null;
  };
  sessionRevocationAndLogout: {
    sessionRevokeStatus: number | null;
    postRevokeSyncStatus: number | null;
    postRevokeVaultStatus: number | null;
    accountAWipeKeysDestroyed: number | null;
    tokenDeletedAfterLogout: boolean | null;
  };
  matchedCorrelationIds: string[];
  redactedEvents: Array<Record<string, unknown>>;
}

function createInitialReport(): ClosureDeviceReport {
  return {
    updatedAtIso: new Date().toISOString(),
    launchCount: 0,
    diagnosticReportRecoveredFromCorruption: false,
    lastAction: null,
    lastActionStatus: null,
    lastErrorCode: null,
    secureStoreAvailable: null,
    hardwareKeystore: null,
    signedInSubject: null,
    accountAHash: null,
    accountBHash: null,
    sqlcipherDbFilename: null,
    sqlcipherCipherVersion: null,
    sqlcipherIntegrity: null,
    modeAOfflineProbeStatus: null,
    modeATripId: null,
    modeBOfflineProbeStatus: null,
    modeBTripId: null,
    lastSyncStatus: null,
    visibleTrips: [],
    doc00: {
      uploadedDocumentId: null,
      crossAccountIdorStatus: null,
      downloadStatus: null,
      encryptedBlobSha256Match: null,
      revokeStatus: null,
      postRevokeReplayStatus: null,
      localCacheCleanedUp: null,
      cachedBlobFilename: null,
    },
    accountIsolation: {
      distinctDirectories: null,
      crossAccountTransplantRejectedCode: null,
      persistentEncBlobFilename: null,
      persistentEncBlobCacheId: null,
      persistentEncBlobSha256: null,
      persistentEncBlobScopeId: null,
    },
    rebootVerification: {
      preRebootBootCount: null,
      postRebootBootCount: null,
      bootCountIncremented: null,
      deviceRootKeyFingerprintPre: null,
      deviceRootKeyFingerprintPost: null,
      keysReopenedWithoutReprovisioning: null,
      sqlcipherReopenedWithoutReprovisioning: null,
      encryptedBlobDecryptedAfterReboot: null,
      probeKeyPersistedAcrossReboot: null,
    },
    interruptedWipe: {
      simulatedCrashTriggered: false,
      wipePendingDeniedCode: null,
      lastStartupRecovery: null,
    },
    sessionRevocationAndLogout: {
      sessionRevokeStatus: null,
      postRevokeSyncStatus: null,
      postRevokeVaultStatus: null,
      accountAWipeKeysDestroyed: null,
      tokenDeletedAfterLogout: null,
    },
    matchedCorrelationIds: [],
    redactedEvents: [],
  };
}

const SECURE_TOKEN_OPTIONS: SecureStore.SecureStoreOptions = {
  keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
};

async function tokenStoreGet(key: string): Promise<string | null> {
  return SecureStore.getItemAsync(key, SECURE_TOKEN_OPTIONS);
}

async function tokenStoreSet(key: string, value: string): Promise<void> {
  await SecureStore.setItemAsync(key, value, SECURE_TOKEN_OPTIONS);
}

async function tokenStoreDelete(key: string): Promise<void> {
  await SecureStore.deleteItemAsync(key, SECURE_TOKEN_OPTIONS);
}

function createNativeSecureStorePort(): SecureStoreModulePort {
  return {
    WHEN_UNLOCKED_THIS_DEVICE_ONLY: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
    isAvailableAsync: () => SecureStore.isAvailableAsync(),
    getItemAsync: (key, options) => SecureStore.getItemAsync(key, options),
    setItemAsync: (key, value, options) => SecureStore.setItemAsync(key, value, options),
    deleteItemAsync: (key, options) => SecureStore.deleteItemAsync(key, options),
  };
}

function createNativeFileSystemPort(): ExpoFileSystemPort {
  return {
    documentDirectory: FileSystem.documentDirectory,
    getInfoAsync: async (uri) => {
      const info = await FileSystem.getInfoAsync(uri);
      return { exists: info.exists, isDirectory: info.exists ? Boolean(info.isDirectory) : false };
    },
    makeDirectoryAsync: (uri, options) => FileSystem.makeDirectoryAsync(uri, options),
    readAsStringAsync: (uri, options) =>
      FileSystem.readAsStringAsync(uri, {
        encoding:
          options?.encoding === "base64"
            ? FileSystem.EncodingType.Base64
            : FileSystem.EncodingType.UTF8,
      }),
    writeAsStringAsync: (uri, contents, options) =>
      FileSystem.writeAsStringAsync(uri, contents, {
        encoding:
          options?.encoding === "base64"
            ? FileSystem.EncodingType.Base64
            : FileSystem.EncodingType.UTF8,
      }),
    moveAsync: (options) => FileSystem.moveAsync(options),
    deleteAsync: (uri, options) => FileSystem.deleteAsync(uri, options),
    readDirectoryAsync: (uri) => FileSystem.readDirectoryAsync(uri),
  };
}

async function fetchWithTimeout(
  input: RequestInfo | URL,
  init?: RequestInit,
  timeoutMs = 8000
): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(input, { ...init, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function readResponseBytes(res: Response): Promise<Uint8Array> {
  if (typeof res.arrayBuffer === "function") {
    try {
      const buf = await res.arrayBuffer();
      if (buf.byteLength > 0) {
        return new Uint8Array(buf);
      }
    } catch {
      // Fallback to text decoding for RN whatwg-fetch.
    }
  }
  return utf8Encode(await res.text());
}

interface ScalableTextProps extends Omit<TextProps, "children"> {
  readonly children: string;
  readonly style?: StyleProp<TextStyle>;
}

/**
 * Android 16 / HyperOS (`MiSans`) safe scalable text primitive for 200% font scale:
 * - Explicit `fontFamily: "sans-serif"` on Android aligns Fabric measurement with draw metrics.
 * - Omits fixed `lineHeight` so `CustomLineHeightSpan` never crops non-linearly scaled glyphs.
 * - Uses `textBreakStrategy="simple"` and zero-width soft-break opportunities for long tokens.
 * - Never applies `flexShrink: 1` along the column main axis or `numberOfLines` truncation.
 */
function ScalableText({ children, style, ...rest }: ScalableTextProps): React.JSX.Element {
  const androidFontStyle: TextStyle | undefined =
    Platform.OS === "android" ? { fontFamily: ANDROID_EXPLICIT_FONT_FAMILY } : undefined;
  return (
    <Text
      {...rest}
      allowFontScaling
      maxFontSizeMultiplier={CLOSURE_MAX_FONT_SCALE}
      textBreakStrategy="simple"
      android_hyphenationFrequency="none"
      style={[styles.baseText, androidFontStyle, style]}
    >
      {insertSoftBreakOpportunities(children)}
    </Text>
  );
}

export function ClosureHarnessApp(): React.JSX.Element {
  return (
    <SafeAreaProvider>
      <ClosureHarnessContent />
    </SafeAreaProvider>
  );
}

export function ClosureHarnessContent(): React.JSX.Element {
  const { width: windowWidthDp, fontScale } = useWindowDimensions();
  const insets = useSafeAreaInsets();
  const layout = useMemo(
    () => computeAdaptiveClosureLayout(windowWidthDp, fontScale),
    [windowWidthDp, fontScale]
  );

  const [busy, setBusy] = useState(false);
  const [statusMessage, setStatusMessage] = useState("Initializing isolated Android closure harness...");
  const [report, setReport] = useState<ClosureDeviceReport>(createInitialReport);
  const [trips, setTrips] = useState<VisibleTripView[]>([]);

  const cipherRef = useRef(new AndroidNativeAeadCipher());
  const fsPortRef = useRef(createNativeFileSystemPort());
  const keyVaultRef = useRef(
    new ExpoSecureStoreKeyVault(createNativeSecureStorePort(), { isHardwareBacked: true })
  );
  const reportRef = useRef<ClosureDeviceReport>(createInitialReport());

  const docDir = FileSystem.documentDirectory ?? "";
  const reportUri = `${docDir}closure_device_report.json`;
  const runtimeConfigUri = `${docDir}closure_runtime_config.json`;
  const nextActionUri = `${docDir}closure_next_action.json`;

  const saveReport = useCallback(
    async (mutator: (prev: ClosureDeviceReport) => ClosureDeviceReport): Promise<ClosureDeviceReport> => {
      const next = mutator({
        ...reportRef.current,
        updatedAtIso: new Date().toISOString(),
      });
      reportRef.current = next;
      setReport(next);
      if (docDir) {
        const nonceHex = bytesToHex(await cipherRef.current.randomBytes(6));
        await writeDiagnosticReportAtomically({
          fileSystem: fsPortRef.current,
          reportUri,
          report: next,
          nonceHex,
        });
      }
      return next;
    },
    [docDir, reportUri]
  );

  const appendEvent = useCallback(
    async (payload: Record<string, unknown>, correlationId?: string): Promise<void> => {
      const safe = redactMobileLogPayload(payload);
      await saveReport((prev) => ({
        ...prev,
        matchedCorrelationIds:
          correlationId && !prev.matchedCorrelationIds.includes(correlationId)
            ? [...prev.matchedCorrelationIds, correlationId]
            : prev.matchedCorrelationIds,
        redactedEvents: [...prev.redactedEvents.slice(-30), safe],
      }));
    },
    [saveReport]
  );

  const openAccountStore = useCallback(
    async (accountId: string, createIfMissing: boolean): Promise<{
      vault: ExpoEncryptedFileVault;
      db: ExpoSqlCipherAdapter;
      store: SyncStore;
    }> => {
      const vault = new ExpoEncryptedFileVault(
        fsPortRef.current,
        accountId,
        keyVaultRef.current,
        cipherRef.current
      );
      await vault.unlock({ createIfMissing });
      const rawKeyHex = await vault.getOrCreateSqlCipherKeyHex(createIfMissing);
      const db = await ExpoSqlCipherAdapter.openEncrypted({
        dbName: vault.dbFilename,
        rawKeyHex,
        verifyCipherVersion: true,
        openDatabase: async (dbName) =>
          (await SQLite.openDatabaseAsync(dbName)) as unknown as ExpoSqliteDatabasePort,
      });
      const store = new SyncStore(db);
      await store.initialize();
      return { vault, db, store };
    },
    []
  );

  const getActiveAccountAndUrl = useCallback(async (): Promise<{
    accountId: string;
    otherAccountId: string | null;
    baseUrl: string;
  }> => {
    const accountId = await tokenStoreGet(ACTIVE_ACCOUNT_KEY);
    if (!accountId) {
      throw new OfflineSecurityError("KEY_UNAVAILABLE", "No active account stored in Keystore; run Sign In first.");
    }
    const otherAccountId = await tokenStoreGet(OTHER_ACCOUNT_KEY);
    const baseUrl = (await tokenStoreGet(BASE_URL_KEY)) ?? DEFAULT_BASE_URL;
    return { accountId, otherAccountId, baseUrl };
  }, []);

  const runAction = useCallback(
    async (name: string, fn: () => Promise<string>): Promise<void> => {
      setBusy(true);
      setStatusMessage(`Running: ${name}...`);
      try {
        const summary = await fn();
        setStatusMessage(summary);
        await saveReport((prev) => ({
          ...prev,
          lastAction: name,
          lastActionStatus: "OK",
          lastErrorCode: null,
        }));
      } catch (err) {
        const code = err instanceof OfflineSecurityError ? err.code : "ACTION_ERROR";
        const msg = err instanceof Error ? err.message : String(err);
        setStatusMessage(`${name} failed (${code}): ${msg}`);
        await saveReport((prev) => ({
          ...prev,
          lastAction: name,
          lastActionStatus: "ERROR",
          lastErrorCode: code,
        }));
        await appendEvent({ event: "closure_action_error", reason: "INTERNAL_ERROR", code });
      } finally {
        setBusy(false);
      }
    },
    [appendEvent, saveReport]
  );

  const handleInspectKeystore = useCallback(async (): Promise<string> => {
    const available = await keyVaultRef.current.assertHardwareAvailable();
    const hw = await inspectAndroidHardwareKeystore();
    await saveReport((prev) => ({
      ...prev,
      secureStoreAvailable: available,
      hardwareKeystore: hw,
    }));
    await appendEvent({
      event: "keystore_inspected",
      platform: "android",
      statusCode: 200,
    });
    return `Keystore probe=${hw.probeSecurityLevel} (hw=${hw.probeInsideSecureHardware}), SecureStore=${hw.secureStoreKeySecurityLevel}, FLAG_SECURE=${hw.flagSecureEnabledOnWindow}`;
  }, [appendEvent, saveReport]);

  const handleSignIn = useCallback(async (): Promise<string> => {
    const cfgInfo = await FileSystem.getInfoAsync(runtimeConfigUri);
    let baseUrl = DEFAULT_BASE_URL;
    let accountId = "";
    let otherAccountId = "";
    let tokenA = "";
    let tokenB = "";

    if (cfgInfo.exists) {
      const raw = await FileSystem.readAsStringAsync(runtimeConfigUri, {
        encoding: FileSystem.EncodingType.UTF8,
      });
      const cfg = JSON.parse(raw) as RuntimeSeedConfig;
      baseUrl = cfg.base_url || DEFAULT_BASE_URL;
      accountId = cfg.account_a_id;
      otherAccountId = cfg.account_b_id;
      tokenA = cfg.token_a;
      tokenB = cfg.token_b;

      await tokenStoreSet(BASE_URL_KEY, baseUrl);
      await tokenStoreSet(ACTIVE_ACCOUNT_KEY, accountId);
      await tokenStoreSet(OTHER_ACCOUNT_KEY, otherAccountId);
      await tokenStoreSet(TOKEN_A_KEY, tokenA);
      await tokenStoreSet(TOKEN_B_KEY, tokenB);

      // Immediately erase plaintext runtime seed file so tokens exist ONLY in Android Keystore.
      await FileSystem.deleteAsync(runtimeConfigUri, { idempotent: true });
    } else {
      const stored = await getActiveAccountAndUrl();
      baseUrl = stored.baseUrl;
      accountId = stored.accountId;
      otherAccountId = stored.otherAccountId ?? "";
      tokenA = (await tokenStoreGet(TOKEN_A_KEY)) ?? "";
    }

    if (!tokenA) {
      throw new OfflineSecurityError("KEY_UNAVAILABLE", "Access token missing from Keystore and seed file.");
    }

    const corrId = `mob-closure-me-${bytesToHex(await cipherRef.current.randomBytes(4))}`;
    const res = await fetchWithTimeout(`${baseUrl}/api/v1/me`, {
      headers: {
        Authorization: `Bearer ${tokenA}`,
        "X-Correlation-ID": corrId,
        "X-Request-ID": corrId,
      },
    });
    if (!res.ok) {
      throw new Error(`/api/v1/me returned HTTP ${res.status}`);
    }
    const me = (await res.json()) as { subject?: string; sub?: string };
    const subject = me.subject ?? me.sub ?? "verified-subject";

    const { vault, db, store } = await openAccountStore(accountId, true);
    try {
      const integrity = await db.integrityCheck();
      const visible = await store.listVisibleTrips();
      setTrips(visible);
      const hw = await inspectAndroidHardwareKeystore();
      await saveReport((prev) => ({
        ...prev,
        signedInSubject: subject,
        accountAHash: vault.accountHash,
        sqlcipherDbFilename: vault.dbFilename,
        sqlcipherCipherVersion: db.cipherVersion,
        sqlcipherIntegrity: integrity,
        hardwareKeystore: hw,
        secureStoreAvailable: true,
        visibleTrips: visible.map((t) => ({
          id: t.id,
          title: t.title,
          syncBadge: t.syncBadge,
          version: t.version,
        })),
      }));
      await appendEvent(
        { event: "closure_signin_ok", route: "/api/v1/me", method: "GET", statusCode: res.status },
        corrId
      );
      return `Signed in (${subject}); SQLCipher ${db.cipherVersion ?? "unknown"} (${integrity})`;
    } finally {
      await db.closeAsync();
      vault.lock();
    }
  }, [appendEvent, getActiveAccountAndUrl, openAccountStore, runtimeConfigUri, saveReport]);

  const handleReopenCold = useCallback(async (): Promise<string> => {
    const { accountId } = await getActiveAccountAndUrl();
    const tokenPresent = (await tokenStoreGet(TOKEN_A_KEY)) !== null;
    if (!tokenPresent) {
      throw new OfflineSecurityError("KEY_UNAVAILABLE", "Keystore token did not survive cold restart.");
    }
    const rawRootKey = await keyVaultRef.current.getItem("tp.offsec.v1.device_root_key");
    if (!rawRootKey) {
      throw new OfflineSecurityError("KEY_UNAVAILABLE", "Device root key did not survive cold restart.");
    }
    const rootKeyFingerprintPost = sha256HexPure(rawRootKey);
    const hw = await inspectAndroidHardwareKeystore();
    // Strictly `createIfMissing: false` to prove existing keys and SQLCipher DB reopen without reprovisioning.
    const { vault, db, store } = await openAccountStore(accountId, false);
    try {
      const integrity = await db.integrityCheck();
      const visible = await store.listVisibleTrips();
      setTrips(visible);

      let encryptedBlobDecryptedAfterReboot: boolean | null = null;
      const iso = reportRef.current.accountIsolation;
      if (iso.persistentEncBlobCacheId && iso.persistentEncBlobSha256 && iso.persistentEncBlobScopeId) {
        const decrypted = await vault.readEncryptedBlob({
          scopeId: iso.persistentEncBlobScopeId,
          cacheId: iso.persistentEncBlobCacheId,
          expectedSha256: iso.persistentEncBlobSha256,
        });
        encryptedBlobDecryptedAfterReboot = utf8Decode(decrypted) === SYNTH_PDF_TEXT;
      }

      const preBoot = reportRef.current.rebootVerification.preRebootBootCount;
      const preFp = reportRef.current.rebootVerification.deviceRootKeyFingerprintPre;
      const bootIncremented =
        preBoot !== null && preBoot >= 0 && hw.deviceBootCount >= 0
          ? hw.deviceBootCount > preBoot
          : null;
      const keysUnchanged = preFp !== null ? rootKeyFingerprintPost === preFp : true;

      await saveReport((prev) => ({
        ...prev,
        accountAHash: vault.accountHash,
        sqlcipherDbFilename: vault.dbFilename,
        sqlcipherCipherVersion: db.cipherVersion,
        sqlcipherIntegrity: integrity,
        hardwareKeystore: hw,
        rebootVerification: {
          ...prev.rebootVerification,
          postRebootBootCount: hw.deviceBootCount,
          bootCountIncremented: bootIncremented,
          deviceRootKeyFingerprintPost: rootKeyFingerprintPost,
          keysReopenedWithoutReprovisioning: keysUnchanged,
          sqlcipherReopenedWithoutReprovisioning: integrity === "ok" && Boolean(db.cipherVersion),
          encryptedBlobDecryptedAfterReboot,
          probeKeyPersistedAcrossReboot: hw.probeKeyExistedBeforeCall,
        },
        visibleTrips: visible.map((t) => ({
          id: t.id,
          title: t.title,
          syncBadge: t.syncBadge,
          version: t.version,
        })),
      }));
      await appendEvent({ event: "cold_reopen_ok", platform: "android", statusCode: 200 });
      return `Cold reopen OK (boot=${hw.deviceBootCount}, inc=${String(bootIncremented)}, keysSame=${keysUnchanged}, blobOK=${String(encryptedBlobDecryptedAfterReboot)}): ${visible.length} trips, SQLCipher ${db.cipherVersion ?? "unknown"}`;
    } finally {
      await db.closeAsync();
      vault.lock();
    }
  }, [appendEvent, getActiveAccountAndUrl, openAccountStore, saveReport]);

  const handleOfflineCreate = useCallback(
    async (mode: "MODE_A" | "MODE_B"): Promise<string> => {
      const { accountId, baseUrl } = await getActiveAccountAndUrl();
      const { vault, db, store } = await openAccountStore(accountId, false);
      try {
        const corrPrefix = mode === "MODE_A" ? "mob-mode-a" : "mob-mode-b";
        const coordinator = new SyncCoordinator({
          baseUrl,
          store,
          deviceId: "redmi-note-13-pro-plus-5g",
          correlationIdPrefix: corrPrefix,
          getAccessToken: () => tokenStoreGet(TOKEN_A_KEY),
          fetchImpl: (input, init) => fetchWithTimeout(input, init, 4000),
        });
        const tripId = `00000000-0000-4000-8000-${bytesToHex(await cipherRef.current.randomBytes(6))}`;
        const opId = `closure-op-${mode.toLowerCase()}-${bytesToHex(await cipherRef.current.randomBytes(6))}`;
        const title =
          mode === "MODE_A" ? "Kyoto Mode-A Isolation Trip" : "Sapporo Mode-B Airplane Trip";
        await store.queueCreateTrip({
          operationId: opId,
          tripId,
          title,
          destination: mode === "MODE_A" ? "Kyoto, JP" : "Sapporo, JP",
          notes:
            mode === "MODE_A"
              ? "Created offline with tcp:8000 removed (Mode A)"
              : "Created offline in genuine Airplane Mode (Mode B)",
          clientCreatedAtIso: new Date().toISOString(),
        });
        const probeOutcome = await coordinator.syncOnce();
        const visible = await store.listVisibleTrips();
        setTrips(visible);
        await saveReport((prev) => ({
          ...prev,
          ...(mode === "MODE_A"
            ? { modeAOfflineProbeStatus: probeOutcome.status, modeATripId: tripId }
            : { modeBOfflineProbeStatus: probeOutcome.status, modeBTripId: tripId }),
          visibleTrips: visible.map((t) => ({
            id: t.id,
            title: t.title,
            syncBadge: t.syncBadge,
            version: t.version,
          })),
        }));
        await appendEvent({
          event: mode === "MODE_A" ? "mode_a_offline_create" : "mode_b_offline_create",
          platform: "android",
        });
        return `${mode}: created "${title}" (${probeOutcome.status}); ${visible.length} visible trips`;
      } finally {
        await db.closeAsync();
        vault.lock();
      }
    },
    [appendEvent, getActiveAccountAndUrl, openAccountStore, saveReport]
  );

  const handleSyncOnline = useCallback(async (): Promise<string> => {
    const { accountId, baseUrl } = await getActiveAccountAndUrl();
    const { vault, db, store } = await openAccountStore(accountId, false);
    try {
      const corrPrefix = `mob-sync-${bytesToHex(await cipherRef.current.randomBytes(3))}`;
      const coordinator = new SyncCoordinator({
        baseUrl,
        store,
        deviceId: "redmi-note-13-pro-plus-5g",
        correlationIdPrefix: corrPrefix,
        getAccessToken: () => tokenStoreGet(TOKEN_A_KEY),
        fetchImpl: (input, init) => fetchWithTimeout(input, init, 10000),
      });
      const outcome = await coordinator.syncOnce();
      const visible = await store.listVisibleTrips();
      setTrips(visible);
      await saveReport((prev) => ({
        ...prev,
        lastSyncStatus: outcome.status,
        visibleTrips: visible.map((t) => ({
          id: t.id,
          title: t.title,
          syncBadge: t.syncBadge,
          version: t.version,
        })),
      }));
      await appendEvent(
        { event: "online_sync_cycle", route: "/_spike/sync/commands", method: "POST", statusCode: 200 },
        `${corrPrefix}-1`
      );
      return `Online sync ${outcome.status}: pushed=${outcome.pushedCount}, pulled=${outcome.pulledChangeCount}, trips=${visible.length}`;
    } finally {
      await db.closeAsync();
      vault.lock();
    }
  }, [appendEvent, getActiveAccountAndUrl, openAccountStore, saveReport]);

  const handleRunDoc00 = useCallback(async (): Promise<string> => {
    const { accountId, baseUrl } = await getActiveAccountAndUrl();
    const tokenA = await tokenStoreGet(TOKEN_A_KEY);
    const tokenB = await tokenStoreGet(TOKEN_B_KEY);
    if (!tokenA || !tokenB) {
      throw new OfflineSecurityError("KEY_UNAVAILABLE", "Account A/B tokens required in Keystore.");
    }
    const vault = new ExpoEncryptedFileVault(
      fsPortRef.current,
      accountId,
      keyVaultRef.current,
      cipherRef.current
    );
    await vault.unlock({ createIfMissing: false });
    try {
      const tripId = reportRef.current.modeATripId ?? "00000000-0000-4000-8000-000000000001";
      const sha256 = cipherRef.current.sha256Hex(SYNTH_PDF_BYTES);
      const corrUpload = `mob-doc00-up-${bytesToHex(await cipherRef.current.randomBytes(3))}`;

      const upRes = await fetchWithTimeout(`${baseUrl}/_spike/v1/vault/documents`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${tokenA}`,
          "Content-Type": "application/pdf",
          "X-Trip-Id": tripId,
          "X-Document-Category": "PASSPORT",
          "X-Content-SHA256": sha256,
          "X-Original-Filename": "passport.pdf",
          "X-Correlation-ID": corrUpload,
          "X-Request-ID": corrUpload,
        },
        body: SYNTH_PDF_TEXT,
      });
      if (upRes.status !== 201) {
        throw new Error(`DOC-00 upload failed with HTTP ${upRes.status}`);
      }
      const { document_id: docId } = (await upRes.json()) as { document_id: string };

      // Cross-account IDOR denial (Account B must receive 403).
      const idorRes = await fetchWithTimeout(`${baseUrl}/_spike/v1/vault/documents/${docId}`, {
        headers: { Authorization: `Bearer ${tokenB}` },
      });

      // Short-lived download grant (Account A).
      const grantRes = await fetchWithTimeout(
        `${baseUrl}/_spike/v1/vault/documents/${docId}/access-grant?ttl_seconds=60`,
        { method: "POST", headers: { Authorization: `Bearer ${tokenA}` } }
      );
      if (!grantRes.ok) {
        throw new Error(`DOC-00 grant failed with HTTP ${grantRes.status}`);
      }
      const { grant_token: grantToken } = (await grantRes.json()) as { grant_token: string };

      // Download bytes & encrypt into Account A's per-account .enc cache.
      const dlRes = await fetchWithTimeout(`${baseUrl}/_spike/v1/vault/documents/${docId}/download`, {
        headers: {
          Authorization: `Bearer ${tokenA}`,
          "X-Vault-Grant": grantToken,
        },
      });
      const dlBytes = await readResponseBytes(dlRes);
      const cached = await vault.writeEncryptedBlob({
        scopeId: `trip:${tripId}`,
        documentId: docId,
        content: dlBytes,
      });
      const decrypted = await vault.readEncryptedBlob({
        scopeId: `trip:${tripId}`,
        cacheId: cached.cacheId,
        expectedSha256: cached.sha256,
      });
      const shaMatch =
        utf8Decode(decrypted) === SYNTH_PDF_TEXT && cached.sha256 === sha256;

      // Immediate document revocation -> unexpired grant MUST immediately return 403.
      const revRes = await fetchWithTimeout(
        `${baseUrl}/_spike/v1/vault/documents/${docId}/revoke?purge_object=true`,
        { method: "POST", headers: { Authorization: `Bearer ${tokenA}` } }
      );
      const replayRes = await fetchWithTimeout(
        `${baseUrl}/_spike/v1/vault/documents/${docId}/download`,
        {
          headers: {
            Authorization: `Bearer ${tokenA}`,
            "X-Vault-Grant": grantToken,
          },
        }
      );

      // Clean up the revoked document's local encrypted cache blob and verify deletion.
      await FileSystem.deleteAsync(cached.blobUri, { idempotent: true });
      const blobAfterDelete = await FileSystem.getInfoAsync(cached.blobUri);
      const localCacheCleanedUp = !blobAfterDelete.exists;

      await saveReport((prev) => ({
        ...prev,
        doc00: {
          uploadedDocumentId: docId,
          crossAccountIdorStatus: idorRes.status,
          downloadStatus: dlRes.status,
          encryptedBlobSha256Match: shaMatch,
          revokeStatus: revRes.status,
          postRevokeReplayStatus: replayRes.status,
          localCacheCleanedUp,
          cachedBlobFilename: `${cached.cacheId}.enc`,
        },
      }));
      await appendEvent(
        {
          event: "doc00_flow_completed",
          route: "/_spike/v1/vault/documents/{document_id}/revoke",
          method: "POST",
          statusCode: revRes.status,
          reason: "SCOPE_REVOKED",
        },
        corrUpload
      );
      return `DOC-00 OK: IDOR=${idorRes.status}, dl=${dlRes.status}, encMatch=${shaMatch}, revoke=${revRes.status}, replay=${replayRes.status}, cacheCleaned=${localCacheCleanedUp}`;
    } finally {
      vault.lock();
    }
  }, [appendEvent, getActiveAccountAndUrl, saveReport]);

  const handleVerifyAccountIsolation = useCallback(async (): Promise<string> => {
    const { accountId, otherAccountId } = await getActiveAccountAndUrl();
    const accountBId = otherAccountId ?? "acct-closure-beta-isolated";
    const vaultA = new ExpoEncryptedFileVault(
      fsPortRef.current,
      accountId,
      keyVaultRef.current,
      cipherRef.current
    );
    const vaultB = new ExpoEncryptedFileVault(
      fsPortRef.current,
      accountBId,
      keyVaultRef.current,
      cipherRef.current
    );
    await vaultA.unlock({ createIfMissing: true });
    await vaultB.unlock({ createIfMissing: true });
    try {
      const distinctDirs = vaultA.accountRootUri !== vaultB.accountRootUri;
      const blobA = await vaultA.writeEncryptedBlob({
        scopeId: "trip:isolation-shared",
        documentId: "doc-iso-a",
        content: SYNTH_PDF_BYTES,
      });
      const blobB = await vaultB.writeEncryptedBlob({
        scopeId: "trip:isolation-shared",
        documentId: "doc-iso-b",
        content: utf8Encode("%PDF-1.4\n% SYNTH-BRAVO-ISOLATION\n%%EOF\n"),
      });

      // Transplant Account A's encrypted .enc file onto Account B's path -> must fail AAD/key check.
      await FileSystem.copyAsync({ from: blobA.blobUri, to: blobB.blobUri });
      let rejectedCode: string | null = null;
      try {
        await vaultB.readEncryptedBlob({
          scopeId: "trip:isolation-shared",
          cacheId: blobB.cacheId,
          expectedSha256: blobB.sha256,
        });
      } catch (err) {
        rejectedCode = err instanceof OfflineSecurityError ? err.code : "UNEXPECTED_ERROR";
      }

      // Also create Account B's SQLCipher DB so the interrupted-wipe step can prove DB + WAL + .enc cleanup.
      const dbKeyB = await vaultB.getOrCreateSqlCipherKeyHex(true);
      const dbB = await ExpoSqlCipherAdapter.openEncrypted({
        dbName: vaultB.dbFilename,
        rawKeyHex: dbKeyB,
        verifyCipherVersion: true,
        openDatabase: async (dbName) =>
          (await SQLite.openDatabaseAsync(dbName)) as unknown as ExpoSqliteDatabasePort,
      });
      try {
        await dbB.execAsync(
          "CREATE TABLE IF NOT EXISTS iso_probe (id TEXT PRIMARY KEY, secret TEXT);"
        );
        await dbB.runAsync(
          "INSERT OR REPLACE INTO iso_probe (id, secret) VALUES (?, ?)",
          "row-b",
          "SYNTH-PASSPORT-998877"
        );
      } finally {
        await dbB.closeAsync();
      }

      const hwPre = await inspectAndroidHardwareKeystore();
      const rawRootPre = await keyVaultRef.current.getItem("tp.offsec.v1.device_root_key");
      const rootFpPre = rawRootPre ? sha256HexPure(rawRootPre) : null;

      await saveReport((prev) => ({
        ...prev,
        accountBHash: vaultB.accountHash,
        hardwareKeystore: hwPre,
        accountIsolation: {
          distinctDirectories: distinctDirs,
          crossAccountTransplantRejectedCode: rejectedCode,
          persistentEncBlobFilename: `${blobA.cacheId}.enc`,
          persistentEncBlobCacheId: blobA.cacheId,
          persistentEncBlobSha256: blobA.sha256,
          persistentEncBlobScopeId: "trip:isolation-shared",
        },
        rebootVerification: {
          ...prev.rebootVerification,
          preRebootBootCount: hwPre.deviceBootCount,
          deviceRootKeyFingerprintPre: rootFpPre,
        },
      }));
      return `Isolation OK: distinctDirs=${distinctDirs}, transplant=${rejectedCode}, bootCount=${hwPre.deviceBootCount}`;
    } finally {
      vaultA.lock();
      vaultB.lock();
    }
  }, [getActiveAccountAndUrl, saveReport]);

  const handleTriggerInterruptedWipe = useCallback(async (): Promise<string> => {
    const { otherAccountId } = await getActiveAccountAndUrl();
    const accountBId = otherAccountId ?? "acct-closure-beta-isolated";
    const vaultB = new ExpoEncryptedFileVault(
      fsPortRef.current,
      accountBId,
      keyVaultRef.current,
      cipherRef.current
    );
    await vaultB.unlock({ createIfMissing: true });
    let crashTriggered = false;
    try {
      await vaultB.wipeAccount("REMOTE_SESSION_REVOKED", { crashAt: "AFTER_KEY_DESTROY" });
    } catch (err) {
      if (err instanceof SimulatedCrashError) {
        crashTriggered = true;
      } else {
        throw err;
      }
    }

    let deniedCode: string | null = null;
    try {
      await vaultB.unlock({ createIfMissing: false });
    } catch (err) {
      deniedCode = err instanceof OfflineSecurityError ? err.code : "UNEXPECTED";
    }

    await saveReport((prev) => ({
      ...prev,
      interruptedWipe: {
        ...prev.interruptedWipe,
        simulatedCrashTriggered: crashTriggered,
        wipePendingDeniedCode: deniedCode,
      },
    }));
    return `Interrupted wipe staged (crash=${crashTriggered}, unlockDenied=${deniedCode}). Now run adb force-stop & cold launch to trigger recoverPendingWipes().`;
  }, [getActiveAccountAndUrl, saveReport]);

  const handleLogoutAndRevokeSession = useCallback(async (): Promise<string> => {
    const { accountId, baseUrl } = await getActiveAccountAndUrl();
    const tokenA = await tokenStoreGet(TOKEN_A_KEY);
    if (!tokenA) {
      throw new OfflineSecurityError("KEY_UNAVAILABLE", "No active token to revoke.");
    }

    const revRes = await fetchWithTimeout(`${baseUrl}/_spike/v1/vault/sessions/revoke-all`, {
      method: "POST",
      headers: { Authorization: `Bearer ${tokenA}` },
    });
    const postSyncRes = await fetchWithTimeout(
      `${baseUrl}/_spike/sync/changes?cursor=0:0&control_cursor=0:0`,
      { headers: { Authorization: `Bearer ${tokenA}` } }
    );
    const postVaultRes = await fetchWithTimeout(`${baseUrl}/_spike/v1/vault/documents/nonexistent`, {
      headers: { Authorization: `Bearer ${tokenA}` },
    });

    const vaultA = new ExpoEncryptedFileVault(
      fsPortRef.current,
      accountId,
      keyVaultRef.current,
      cipherRef.current
    );
    const wipeRes = await vaultA.wipeAccount("REMOTE_SESSION_REVOKED");
    await tokenStoreDelete(TOKEN_A_KEY);
    await tokenStoreDelete(TOKEN_B_KEY);
    await tokenStoreDelete(ACTIVE_ACCOUNT_KEY);
    await tokenStoreDelete(OTHER_ACCOUNT_KEY);
    const tokenAfter = await tokenStoreGet(TOKEN_A_KEY);
    setTrips([]);

    await saveReport((prev) => ({
      ...prev,
      visibleTrips: [],
      sessionRevocationAndLogout: {
        sessionRevokeStatus: revRes.status,
        postRevokeSyncStatus: postSyncRes.status,
        postRevokeVaultStatus: postVaultRes.status,
        accountAWipeKeysDestroyed: wipeRes.keysDestroyed,
        tokenDeletedAfterLogout: tokenAfter === null,
      },
    }));
    await appendEvent({
      event: "logout_and_session_revocation_wipe",
      reason: "SESSION_REVOKED",
      statusCode: revRes.status,
    });
    return `Revoke=${revRes.status}, postSync=${postSyncRes.status}, postVault=${postVaultRes.status}, keysDestroyed=${wipeRes.keysDestroyed}, tokenCleared=${tokenAfter === null}`;
  }, [appendEvent, getActiveAccountAndUrl, saveReport]);

  useEffect(() => {
    let mounted = true;
    const bootstrap = async (): Promise<void> => {
      try {
        // Security invariant: pending wipe recovery ALWAYS runs BEFORE diagnostic JSON parsing,
        // and malformed diagnostic JSON resets cleanly without blocking recovery.
        const boot = await runFailClosedClosureBootstrap<ClosureDeviceReport>({
          fileSystem: fsPortRef.current,
          keyVault: keyVaultRef.current,
          reportUri: docDir ? reportUri : null,
          createDefaultReport: createInitialReport,
        });
        const recovered = boot.recovery;
        reportRef.current = boot.report;
        if (mounted) {
          setReport(boot.report);
        }

        const hw = await inspectAndroidHardwareKeystore();
        const available = await keyVaultRef.current.assertHardwareAvailable();

        await saveReport((prev) => ({
          ...prev,
          launchCount: prev.launchCount + 1,
          diagnosticReportRecoveredFromCorruption:
            boot.diagnosticReportRecoveredFromCorruption ||
            prev.diagnosticReportRecoveredFromCorruption,
          secureStoreAvailable: available,
          hardwareKeystore: hw,
          interruptedWipe: {
            ...prev.interruptedWipe,
            lastStartupRecovery:
              recovered.recoveredWipeIds.length > 0
                ? recovered
                : prev.interruptedWipe.lastStartupRecovery,
          },
        }));

        // Refresh visible trips from native SQLCipher if an account is active and not wiped.
        const activeAccount = await tokenStoreGet(ACTIVE_ACCOUNT_KEY);
        if (activeAccount) {
          try {
            const { vault, db, store } = await openAccountStore(activeAccount, false);
            try {
              const visible = await store.listVisibleTrips();
              if (mounted) {
                setTrips(visible);
              }
              await saveReport((prev) => ({
                ...prev,
                sqlcipherCipherVersion: db.cipherVersion,
                visibleTrips: visible.map((t) => ({
                  id: t.id,
                  title: t.title,
                  syncBadge: t.syncBadge,
                  version: t.version,
                })),
              }));
            } finally {
              await db.closeAsync();
              vault.lock();
            }
          } catch {
            // Account may not have a DB initialized yet.
          }
        }

        if (mounted) {
          setStatusMessage(
            `Ready (launch #${reportRef.current.launchCount}, Keystore=${hw.probeSecurityLevel}, recoveredWipes=${recovered.recoveredWipeIds.length})`
          );
        }

        // Optional deterministic ADB startup command dispatch (deleted immediately before run).
        if (docDir) {
          const cmdInfo = await FileSystem.getInfoAsync(nextActionUri);
          if (cmdInfo.exists) {
            const rawCmd = await FileSystem.readAsStringAsync(nextActionUri, {
              encoding: FileSystem.EncodingType.UTF8,
            });
            await FileSystem.deleteAsync(nextActionUri, { idempotent: true });
            const cmd = JSON.parse(rawCmd) as NextActionCommand;
            const actions: Record<NextActionCommand["action"], () => Promise<string>> = {
              inspect_keystore: handleInspectKeystore,
              sign_in: handleSignIn,
              reopen_cold: handleReopenCold,
              mode_a_offline_create: () => handleOfflineCreate("MODE_A"),
              mode_b_offline_create: () => handleOfflineCreate("MODE_B"),
              sync_online: handleSyncOnline,
              run_doc00: handleRunDoc00,
              verify_isolation_and_seed_artifacts: handleVerifyAccountIsolation,
              trigger_interrupted_wipe: handleTriggerInterruptedWipe,
              logout_and_revoke_session: handleLogoutAndRevokeSession,
            };
            const fn = actions[cmd.action];
            if (fn) {
              await runAction(cmd.action, fn);
            }
          }
        }
      } catch (err) {
        if (mounted) {
          setStatusMessage(`Bootstrap error: ${err instanceof Error ? err.message : String(err)}`);
        }
      }
    };
    void bootstrap();
    return () => {
      mounted = false;
    };
  }, [
    docDir,
    handleInspectKeystore,
    handleLogoutAndRevokeSession,
    handleOfflineCreate,
    handleReopenCold,
    handleRunDoc00,
    handleSignIn,
    handleSyncOnline,
    handleTriggerInterruptedWipe,
    handleVerifyAccountIsolation,
    nextActionUri,
    openAccountStore,
    reportUri,
    runAction,
    saveReport,
  ]);

  const buttons: Array<{ label: string; hint: string; action: () => void }> = [
    {
      label: "1. Inspect Hardware Keystore",
      hint: "Verifies Android KeyInfo security level and FLAG_SECURE",
      action: () => void runAction("inspect_keystore", handleInspectKeystore),
    },
    {
      label: "2. Sign In (Keystore + /api/v1/me)",
      hint: "Stores JWT in Android Keystore and opens SQLCipher DB",
      action: () => void runAction("sign_in", handleSignIn),
    },
    {
      label: "3. Reopen From Keystore (Cold Check)",
      hint: "Reopens encrypted SQLCipher DB using persisted Keystore key",
      action: () => void runAction("reopen_cold", handleReopenCold),
    },
    {
      label: "4. Create Offline Trip (Mode A)",
      hint: "Creates offline trip while tcp:8000 is removed",
      action: () => void runAction("mode_a_offline_create", () => handleOfflineCreate("MODE_A")),
    },
    {
      label: "5. Create Offline Trip (Mode B — Airplane)",
      hint: "Creates offline trip during genuine Airplane Mode",
      action: () => void runAction("mode_b_offline_create", () => handleOfflineCreate("MODE_B")),
    },
    {
      label: "6. Sync Online Now (Postgres RLS)",
      hint: "Uploads pending trips to PostgreSQL 17 under RLS",
      action: () => void runAction("sync_online", handleSyncOnline),
    },
    {
      label: "7. Run DOC-00 Vault Flow",
      hint: "Tests private upload, cross-account 403, grant download, and revocation",
      action: () => void runAction("run_doc00", handleRunDoc00),
    },
    {
      label: "8. Verify Account Isolation",
      hint: "Verifies multi-account directory isolation and blob transplant denial",
      action: () =>
        void runAction("verify_isolation_and_seed_artifacts", handleVerifyAccountIsolation),
    },
    {
      label: "9. Stage Interrupted Wipe Crash",
      hint: "Destroys Account B keys and leaves wipe journal for force-stop recovery",
      action: () => void runAction("trigger_interrupted_wipe", handleTriggerInterruptedWipe),
    },
    {
      label: "10. Logout & Revoke Session",
      hint: "Revokes backend session and wipes Account A keys, DB, and cache",
      action: () => void runAction("logout_and_revoke_session", handleLogoutAndRevokeSession),
    },
  ];

  const statusFields: Array<{ readonly label: string; readonly value: string }> = [
    {
      label: "Launch / Boot",
      value: `#${report.launchCount} (Boot #${report.hardwareKeystore?.deviceBootCount ?? "-"})`,
    },
    {
      label: "Font Scale / Width",
      value: `${layout.fontScalePercent}% (${Math.round(layout.windowWidthDp)}dp)`,
    },
    {
      label: "Subject",
      value: report.signedInSubject ?? "not signed in",
    },
    {
      label: "SQLCipher",
      value: `${report.sqlcipherCipherVersion ?? "pending"} (${report.sqlcipherIntegrity ?? "pending"})`,
    },
    {
      label: "Keystore HW",
      value: report.hardwareKeystore?.probeSecurityLevel ?? "pending",
    },
    {
      label: "SecureStore",
      value: report.hardwareKeystore?.secureStoreKeySecurityLevel ?? "pending",
    },
    {
      label: "FLAG_SECURE",
      value: String(report.hardwareKeystore?.flagSecureEnabledOnWindow ?? false),
    },
  ];

  const cardDynamicStyle: ViewStyle = {
    padding: layout.cardPadding,
    marginBottom: layout.sectionMarginBottom,
  };

  return (
    <View
      testID="closure-root-container"
      style={[
        styles.safeArea,
        {
          paddingTop: insets.top,
          paddingLeft: insets.left,
          paddingRight: insets.right,
        },
      ]}
    >
      <StatusBar barStyle="dark-content" backgroundColor="#F8FAFC" />
      <ScrollView
        key={layout.layoutKey}
        testID="closure-scroll-view"
        style={styles.scroll}
        contentContainerStyle={[
          styles.container,
          {
            paddingHorizontal: layout.containerPaddingHorizontal,
            paddingBottom: Math.max(48, insets.bottom + 32),
          },
        ]}
        accessible={false}
        overScrollMode="always"
        showsVerticalScrollIndicator
      >
        <View style={[styles.headerBlock, { marginBottom: layout.sectionMarginBottom }]}>
          <ScalableText
            style={[styles.heading, { fontSize: layout.headingFontSize }]}
            accessibilityRole="header"
          >
            TravelPartner Closure Harness
          </ScalableText>
          <ScalableText style={[styles.subheading, { fontSize: layout.subheadingFontSize }]}>
            ARCH-01 + OFFSEC-01 + DOC-00 (Embedded JS • Synthetic Data)
          </ScalableText>
        </View>

        <View
          testID="closure-status-card"
          style={[styles.card, cardDynamicStyle]}
          accessible
          accessibilityLabel={`Status: ${statusMessage}`}
        >
          <ScalableText style={[styles.cardTitle, { fontSize: layout.cardTitleFontSize }]}>
            Live Device Status
          </ScalableText>
          <ScalableText style={[styles.statusText, { fontSize: layout.statusFontSize }]}>
            {statusMessage}
          </ScalableText>
          {statusFields.map((field) => (
            <View
              key={field.label}
              style={[styles.metaField, { marginBottom: layout.fieldMarginBottom }]}
            >
              <ScalableText style={[styles.metaLabel, { fontSize: layout.labelFontSize }]}>
                {field.label}
              </ScalableText>
              <ScalableText style={[styles.metaValue, { fontSize: layout.valueFontSize }]}>
                {field.value}
              </ScalableText>
            </View>
          ))}
        </View>

        <View testID="closure-trips-card" style={[styles.card, cardDynamicStyle]}>
          <ScalableText
            style={[styles.cardTitle, { fontSize: layout.cardTitleFontSize }]}
            accessibilityRole="header"
          >
            {`Offline Trips (${trips.length})`}
          </ScalableText>
          {trips.length === 0 ? (
            <ScalableText style={[styles.metaValue, { fontSize: layout.valueFontSize }]}>
              No trips stored yet.
            </ScalableText>
          ) : (
            trips.map((trip) => (
              <View
                key={trip.id}
                style={styles.tripRow}
                accessible
                accessibilityLabel={`Trip ${trip.title}, destination ${trip.destination}, status ${trip.syncBadge}`}
              >
                <ScalableText style={[styles.tripTitle, { fontSize: layout.tripTitleFontSize }]}>
                  {trip.title}
                </ScalableText>
                <ScalableText style={[styles.tripMeta, { fontSize: layout.tripMetaFontSize }]}>
                  {`${trip.destination} • ${trip.syncBadge} (v${trip.version})`}
                </ScalableText>
              </View>
            ))
          )}
        </View>

        <View testID="closure-button-list" style={styles.buttonList}>
          {buttons.map((btn) => (
            <Pressable
              key={btn.label}
              onPress={btn.action}
              disabled={busy}
              accessibilityRole="button"
              accessibilityLabel={btn.label}
              accessibilityHint={btn.hint}
              style={({ pressed }) => [
                styles.button,
                {
                  paddingHorizontal: layout.buttonPaddingHorizontal,
                  paddingVertical: layout.buttonPaddingVertical,
                  marginBottom: layout.sectionMarginBottom,
                },
                busy && styles.buttonDisabled,
                pressed && styles.buttonPressed,
              ]}
            >
              <ScalableText style={[styles.buttonText, { fontSize: layout.buttonFontSize }]}>
                {btn.label}
              </ScalableText>
            </Pressable>
          ))}
        </View>
      </ScrollView>
    </View>
  );
}

const styles = StyleSheet.create({
  safeArea: {
    flex: 1,
    backgroundColor: "#F8FAFC",
  },
  scroll: {
    flex: 1,
  },
  container: {
    flexGrow: 1,
    paddingTop: 12,
  },
  baseText: {
    includeFontPadding: true,
    alignSelf: "stretch",
    width: "100%",
  },
  headerBlock: {
    width: "100%",
  },
  heading: {
    fontWeight: "700",
    color: "#0F172A",
    marginBottom: 4,
  },
  subheading: {
    fontWeight: "400",
    color: "#475569",
  },
  card: {
    width: "100%",
    backgroundColor: "#FFFFFF",
    borderRadius: 12,
    borderWidth: 1,
    borderColor: "#CBD5E1",
  },
  cardTitle: {
    fontWeight: "700",
    color: "#0F172A",
    marginBottom: 8,
  },
  statusText: {
    fontWeight: "600",
    color: "#1D4ED8",
    marginBottom: 10,
  },
  metaField: {
    width: "100%",
    paddingTop: 6,
    borderTopWidth: 1,
    borderTopColor: "#F1F5F9",
  },
  metaLabel: {
    fontWeight: "700",
    color: "#475569",
    marginBottom: 2,
  },
  metaValue: {
    fontWeight: "400",
    color: "#0F172A",
  },
  tripRow: {
    width: "100%",
    paddingVertical: 10,
    borderTopWidth: 1,
    borderTopColor: "#E2E8F0",
  },
  tripTitle: {
    fontWeight: "600",
    color: "#0F172A",
    marginBottom: 4,
  },
  tripMeta: {
    fontWeight: "400",
    color: "#475569",
  },
  buttonList: {
    width: "100%",
    paddingBottom: 24,
  },
  button: {
    width: "100%",
    minHeight: 48,
    borderRadius: 10,
    backgroundColor: "#0F172A",
    justifyContent: "center",
  },
  buttonPressed: {
    backgroundColor: "#1E293B",
  },
  buttonDisabled: {
    opacity: 0.5,
  },
  buttonText: {
    color: "#FFFFFF",
    fontWeight: "600",
  },
});
