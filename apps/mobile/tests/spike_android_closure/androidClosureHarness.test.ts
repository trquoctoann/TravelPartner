import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { compileModsAsync } from "@expo/config-plugins";
import type { ExpoConfig } from "@expo/config-types";
import type { SecureStoreOptions } from "expo-secure-store";
import type { SQLiteRunResult } from "expo-sqlite";

import { RealSqliteBridgeAdapter } from "../spike_arch_sync_01/realSqliteAdapter";
import type { SpikeSqliteAdapter } from "../spike_arch_sync_01/sqliteTypes";
import { OfflineSecurityError, SimulatedCrashError } from "../spike_offsec_doc_00/securityContracts";
import {
  computeAdaptiveClosureLayout,
  findOverflowingTokensAtScale,
  insertSoftBreakOpportunities,
} from "./closureFontLayout";
import {
  runFailClosedClosureBootstrap,
  writeDiagnosticReportAtomically,
} from "./closureStartupBootstrap";
import {
  type CombinedAndroidClosureEvidenceRecord,
  validateCombinedAndroidClosureEvidence,
} from "./combinedEvidenceValidator";
import {
  type AeadCipherPort,
  ExpoEncryptedFileVault,
  type ExpoFileInfo,
  type ExpoFileSystemPort,
  ExpoSecureStoreKeyVault,
  ExpoSqlCipherAdapter,
  type ExpoSqliteDatabasePort,
  type SecureStoreModulePort,
  runNativeClosureWorkflow,
  utf8Bytes,
} from "./nativeAdapters";
import {
  base64ToBytes,
  bytesToBase64,
  bytesToHex,
  sha256HexPure,
  utf8Decode,
  utf8Encode,
} from "./nativeSafePrimitives";

// eslint-disable-next-line @typescript-eslint/no-require-imports
const withAndroidClosureSecurity = require("./withAndroidClosureSecurity.cjs") as (
  config: ExpoConfig,
  options?: {
    allowDebugLoopbackCleartext?: boolean;
    embedClosureApp?: boolean;
    abiFilter?: string;
  }
) => ExpoConfig;

const SYNTH_PDF = utf8Bytes(
  "%PDF-1.4\n% SYNTH-PASSPORT-998877 / SYNTH-PNR-AB12CD\n1 0 obj << >> endobj\n%%EOF\n"
);

class NodeHostAeadCipher implements AeadCipherPort {
  randomBytes(length: number): Uint8Array {
    return new Uint8Array(crypto.randomBytes(length));
  }

  sha256Hex(data: Uint8Array | string): string {
    return crypto.createHash("sha256").update(data).digest("hex");
  }

  encryptAes256Gcm(key: Uint8Array, plaintext: Uint8Array, aad: string): Uint8Array {
    const iv = crypto.randomBytes(12);
    const cipher = crypto.createCipheriv("aes-256-gcm", Buffer.from(key), iv);
    cipher.setAAD(Buffer.from(aad, "utf-8"));
    const ciphertext = Buffer.concat([cipher.update(Buffer.from(plaintext)), cipher.final()]);
    const tag = cipher.getAuthTag();
    return new Uint8Array(Buffer.concat([Buffer.from([0x01]), iv, tag, ciphertext]));
  }

  decryptAes256Gcm(key: Uint8Array, envelope: Uint8Array, aad: string): Uint8Array {
    const buf = Buffer.from(envelope);
    if (buf.length < 29 || buf[0] !== 0x01) {
      throw new OfflineSecurityError("DECRYPTION_OR_INTEGRITY_FAILED", "Malformed AEAD envelope.");
    }
    const iv = buf.subarray(1, 13);
    const tag = buf.subarray(13, 29);
    const ciphertext = buf.subarray(29);
    try {
      const decipher = crypto.createDecipheriv("aes-256-gcm", Buffer.from(key), iv);
      decipher.setAAD(Buffer.from(aad, "utf-8"));
      decipher.setAuthTag(tag);
      return new Uint8Array(Buffer.concat([decipher.update(ciphertext), decipher.final()]));
    } catch {
      throw new OfflineSecurityError("DECRYPTION_OR_INTEGRITY_FAILED", "AEAD auth failed.");
    }
  }
}

class InMemorySecureStorePort implements SecureStoreModulePort {
  readonly WHEN_UNLOCKED_THIS_DEVICE_ONLY = 6;
  readonly store = new Map<string, string>();
  readonly observedOptions: SecureStoreOptions[] = [];

  constructor(private readonly delayMs = 0) {}

  private async tick(): Promise<void> {
    if (this.delayMs > 0) {
      await new Promise((r) => setTimeout(r, this.delayMs));
    }
  }

  /**
   * Mirrors Expo Android `SecureStoreModule.kt` (`DEFAULT_KEYSTORE_ALIAS = "key_v1"`),
   * where omitted `keychainService` and explicit `"key_v1"` address the exact same backing slot.
   */
  private storageKey(key: string, options?: SecureStoreOptions): string {
    const service = options?.keychainService || "key_v1";
    return `${service}-${key}`;
  }

  async isAvailableAsync(): Promise<boolean> {
    return true;
  }

  async getItemAsync(key: string, options?: SecureStoreOptions): Promise<string | null> {
    if (options) this.observedOptions.push(options);
    await this.tick();
    return this.store.get(this.storageKey(key, options)) ?? null;
  }

  async setItemAsync(key: string, value: string, options?: SecureStoreOptions): Promise<void> {
    if (options) this.observedOptions.push(options);
    await this.tick();
    this.store.set(this.storageKey(key, options), value);
  }

  async deleteItemAsync(key: string, options?: SecureStoreOptions): Promise<void> {
    if (options) this.observedOptions.push(options);
    await this.tick();
    this.store.delete(this.storageKey(key, options));
  }
}

class NodeBackedExpoFileSystem implements ExpoFileSystemPort {
  readonly documentDirectory: string;

  constructor(private readonly rootDir: string) {
    this.documentDirectory = `file://${rootDir.replace(/\\/g, "/")}/`;
  }

  private toFsPath(uri: string): string {
    const stripped = uri.replace(/^file:\/\//, "");
    return path.normalize(stripped);
  }

  async getInfoAsync(fileUri: string): Promise<ExpoFileInfo> {
    const p = this.toFsPath(fileUri);
    if (!fs.existsSync(p)) {
      return { exists: false, isDirectory: false };
    }
    const stat = fs.statSync(p);
    return { exists: true, isDirectory: stat.isDirectory() };
  }

  async makeDirectoryAsync(fileUri: string, options?: { intermediates?: boolean }): Promise<void> {
    fs.mkdirSync(this.toFsPath(fileUri), { recursive: options?.intermediates ?? true });
  }

  async readAsStringAsync(
    fileUri: string,
    options?: { encoding?: "utf8" | "base64" }
  ): Promise<string> {
    const buf = fs.readFileSync(this.toFsPath(fileUri));
    return options?.encoding === "base64" ? buf.toString("base64") : buf.toString("utf-8");
  }

  async writeAsStringAsync(
    fileUri: string,
    contents: string,
    options?: { encoding?: "utf8" | "base64" }
  ): Promise<void> {
    const p = this.toFsPath(fileUri);
    fs.mkdirSync(path.dirname(p), { recursive: true });
    const buf =
      options?.encoding === "base64"
        ? Buffer.from(contents, "base64")
        : Buffer.from(contents, "utf-8");
    fs.writeFileSync(p, buf);
  }

  async moveAsync(options: { from: string; to: string }): Promise<void> {
    const toPath = this.toFsPath(options.to);
    fs.mkdirSync(path.dirname(toPath), { recursive: true });
    fs.renameSync(this.toFsPath(options.from), toPath);
  }

  async deleteAsync(fileUri: string, options?: { idempotent?: boolean }): Promise<void> {
    const p = this.toFsPath(fileUri);
    if (!fs.existsSync(p)) {
      if (options?.idempotent) return;
      throw new Error(`Path does not exist: ${p}`);
    }
    fs.rmSync(p, { recursive: true, force: true });
  }

  async readDirectoryAsync(fileUri: string): Promise<string[]> {
    return fs.readdirSync(this.toFsPath(fileUri));
  }
}

describe("Isolated Native Android Closure Harness (ARCH-01 + OFFSEC-01 + DOC-00)", () => {
  const tempDirs: string[] = [];

  function makeTempDir(prefix: string): string {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
    tempDirs.push(dir);
    return dir;
  }

  afterEach(() => {
    while (tempDirs.length > 0) {
      const dir = tempDirs.pop();
      if (dir && fs.existsSync(dir)) {
        fs.rmSync(dir, { recursive: true, force: true });
      }
    }
  });

  it("compiles withAndroidClosureSecurity plugin to enforce SQLCipher, allowBackup=false, data_extraction_rules, debug-only loopback, and FLAG_SECURE", async () => {
    const projectRoot = makeTempDir("tp-expo-plugin-");
    const androidRoot = path.join(projectRoot, "android");
    const mainDir = path.join(androidRoot, "app", "src", "main");
    const javaDir = path.join(mainDir, "java", "com", "travelpartner", "mobile");
    fs.mkdirSync(javaDir, { recursive: true });

    fs.writeFileSync(path.join(androidRoot, "gradle.properties"), "org.gradle.jvmargs=-Xmx2048m\n");
    fs.writeFileSync(
      path.join(mainDir, "AndroidManifest.xml"),
      `<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android">
  <application android:name=".MainApplication" android:allowBackup="true" android:usesCleartextTraffic="true">
    <activity android:name=".MainActivity" android:exported="true" />
  </application>
</manifest>
`,
      "utf-8"
    );
    fs.writeFileSync(
      path.join(javaDir, "MainActivity.kt"),
      `package com.travelpartner.mobile

import android.os.Bundle
import com.facebook.react.ReactActivity

class MainActivity : ReactActivity() {
  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(null)
  }
}
`,
      "utf-8"
    );

    const baseConfig: ExpoConfig = {
      name: "TravelPartner",
      slug: "travel-partner",
      android: { package: "com.travelpartner.mobile" },
    };

    const modifiedConfig = withAndroidClosureSecurity(baseConfig, {
      allowDebugLoopbackCleartext: true,
    });
    await compileModsAsync(modifiedConfig, {
      projectRoot,
      platforms: ["android"],
    });

    const gradleProps = fs.readFileSync(path.join(androidRoot, "gradle.properties"), "utf-8");
    expect(gradleProps).toContain("expo.sqlite.useSQLCipher=true");

    const manifest = fs.readFileSync(path.join(mainDir, "AndroidManifest.xml"), "utf-8");
    expect(manifest).toContain('android:allowBackup="false"');
    expect(manifest).toContain('android:fullBackupContent="@xml/tp_backup_rules"');
    expect(manifest).toContain('android:dataExtractionRules="@xml/tp_data_extraction_rules"');
    expect(manifest).toContain('android:networkSecurityConfig="@xml/tp_debug_network_security_config"');
    expect(manifest).not.toContain('android:usesCleartextTraffic="true"');

    const backupXml = fs.readFileSync(
      path.join(mainDir, "res", "xml", "tp_backup_rules.xml"),
      "utf-8"
    );
    expect(backupXml).toContain('<exclude domain="database" path="." />');
    expect(backupXml).toContain('<exclude domain="sharedpref" path="." />');
    expect(backupXml).toContain('<exclude domain="file" path="." />');

    const extractionXml = fs.readFileSync(
      path.join(mainDir, "res", "xml", "tp_data_extraction_rules.xml"),
      "utf-8"
    );
    expect(extractionXml).toContain("<cloud-backup");
    expect(extractionXml).toContain("<device-transfer>");
    expect(extractionXml).toContain('<exclude domain="database" path="." />');

    const netConfig = fs.readFileSync(
      path.join(mainDir, "res", "xml", "tp_debug_network_security_config.xml"),
      "utf-8"
    );
    expect(netConfig).toContain('<base-config cleartextTrafficPermitted="false" />');
    expect(netConfig).toContain("127.0.0.1");
    expect(netConfig).toContain("localhost");

    const mainActivity = fs.readFileSync(path.join(javaDir, "MainActivity.kt"), "utf-8");
    expect(mainActivity).toContain("import android.view.WindowManager");
    expect(mainActivity).toContain("import android.content.res.Configuration");
    expect(mainActivity).toContain("import com.facebook.react.ReactApplication");
    expect(mainActivity).toContain("import com.facebook.react.uimanager.DisplayMetricsHolder");
    expect(mainActivity).toContain("WindowManager.LayoutParams.FLAG_SECURE");
    expect(mainActivity).toContain("DisplayMetricsHolder.initDisplayMetrics(this)");
    expect(mainActivity).toContain("recordAndDetectFontScaleChange(resources.configuration.fontScale)");
    expect(mainActivity).toContain("reloadReactHostForFontScaleChange()");
    expect(mainActivity).toContain("override fun onConfigurationChanged(newConfig: Configuration)");
    expect(mainActivity).toContain('host.reload("System fontScale changed")');
    // Verify MainActivity transformation is idempotent when applied twice.
    expect(
      (
        withAndroidClosureSecurity as unknown as {
          injectFlagSecureIntoMainActivity: (src: string) => string;
        }
      ).injectFlagSecureIntoMainActivity(mainActivity)
    ).toBe(mainActivity);

    // Verify release mode omits debug loopback networkSecurityConfig while retaining all protections.
    const releaseRoot = makeTempDir("tp-expo-plugin-release-");
    const relAndroid = path.join(releaseRoot, "android");
    const relMain = path.join(relAndroid, "app", "src", "main");
    const relJava = path.join(relMain, "java", "com", "travelpartner", "mobile");
    fs.mkdirSync(relJava, { recursive: true });
    fs.writeFileSync(path.join(relAndroid, "gradle.properties"), "org.gradle.jvmargs=-Xmx2048m\n");
    fs.writeFileSync(
      path.join(relMain, "AndroidManifest.xml"),
      `<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android">
  <application android:name=".MainApplication" android:allowBackup="true">
    <activity android:name=".MainActivity" android:exported="true" />
  </application>
</manifest>
`,
      "utf-8"
    );
    fs.writeFileSync(
      path.join(relJava, "MainActivity.kt"),
      `package com.travelpartner.mobile
import android.os.Bundle
import com.facebook.react.ReactActivity
class MainActivity : ReactActivity() {
  override fun onCreate(savedInstanceState: Bundle?) { super.onCreate(savedInstanceState) }
}
`,
      "utf-8"
    );
    const releaseBaseConfig: ExpoConfig = {
      name: "TravelPartner",
      slug: "travel-partner",
      android: { package: "com.travelpartner.mobile" },
    };
    const releaseCfg = withAndroidClosureSecurity(releaseBaseConfig, {
      allowDebugLoopbackCleartext: false,
    });
    await compileModsAsync(releaseCfg, { projectRoot: releaseRoot, platforms: ["android"] });
    const relManifest = fs.readFileSync(path.join(relMain, "AndroidManifest.xml"), "utf-8");
    expect(relManifest).toContain('android:allowBackup="false"');
    expect(relManifest).not.toContain("networkSecurityConfig");
    expect(
      fs.existsSync(path.join(relMain, "res", "xml", "tp_debug_network_security_config.xml"))
    ).toBe(false);

    // Verify embedClosureApp mode injects ClosureCryptoModule/Package, disables dev-server
    // dependency for offline cold-start, strips debug-manifest global cleartext, and embeds JS.
    const embedRoot = makeTempDir("tp-expo-plugin-embed-");
    const embAndroid = path.join(embedRoot, "android");
    const embMain = path.join(embAndroid, "app", "src", "main");
    const embDebug = path.join(embAndroid, "app", "src", "debug");
    const embJava = path.join(embMain, "java", "com", "travelpartner", "mobile");
    fs.mkdirSync(embJava, { recursive: true });
    fs.mkdirSync(embDebug, { recursive: true });
    fs.writeFileSync(path.join(embAndroid, "gradle.properties"), "org.gradle.jvmargs=-Xmx2048m\n");
    fs.writeFileSync(
      path.join(embAndroid, "app", "build.gradle"),
      `apply plugin: "com.android.application"\nreact {\n    entryFile = file("index.js")\n}\n`,
      "utf-8"
    );
    fs.writeFileSync(
      path.join(embMain, "AndroidManifest.xml"),
      `<?xml version="1.0" encoding="utf-8"?>\n<manifest xmlns:android="http://schemas.android.com/apk/res/android">\n  <application android:name=".MainApplication" android:allowBackup="true" />\n</manifest>\n`,
      "utf-8"
    );
    fs.writeFileSync(
      path.join(embDebug, "AndroidManifest.xml"),
      `<?xml version="1.0" encoding="utf-8"?>\n<manifest xmlns:android="http://schemas.android.com/apk/res/android" xmlns:tools="http://schemas.android.com/tools">\n  <application android:usesCleartextTraffic="true" tools:replace="android:usesCleartextTraffic" />\n</manifest>\n`,
      "utf-8"
    );
    fs.writeFileSync(
      path.join(embJava, "MainActivity.kt"),
      `package com.travelpartner.mobile\nimport android.os.Bundle\nimport com.facebook.react.ReactActivity\nclass MainActivity : ReactActivity() {\n  override fun onCreate(savedInstanceState: Bundle?) { super.onCreate(null) }\n}\n`,
      "utf-8"
    );
    fs.writeFileSync(
      path.join(embJava, "MainApplication.kt"),
      `package com.travelpartner.mobile\nclass MainApplication {\n  fun getPackages() {\n    val packages = PackageList(this).packages\n    return packages\n  }\n  override fun getUseDeveloperSupport(): Boolean = BuildConfig.DEBUG\n}\n`,
      "utf-8"
    );
    const embedCfg = withAndroidClosureSecurity(
      { name: "TravelPartner", slug: "travel-partner", android: { package: "com.travelpartner.mobile" } },
      { allowDebugLoopbackCleartext: true, embedClosureApp: true, abiFilter: "arm64-v8a" }
    );
    await compileModsAsync(embedCfg, { projectRoot: embedRoot, platforms: ["android"] });
    expect(fs.readFileSync(path.join(embAndroid, "gradle.properties"), "utf-8")).toContain(
      "reactNativeArchitectures=arm64-v8a"
    );
    expect(fs.existsSync(path.join(embJava, "ClosureCryptoModule.kt"))).toBe(true);
    expect(fs.existsSync(path.join(embJava, "ClosureCryptoPackage.kt"))).toBe(true);
    const embMainApp = fs.readFileSync(path.join(embJava, "MainApplication.kt"), "utf-8");
    expect(embMainApp).toContain("packages.add(ClosureCryptoPackage())");
    expect(embMainApp).toContain("override fun getUseDeveloperSupport(): Boolean = false");
    const embGradle = fs.readFileSync(path.join(embAndroid, "app", "build.gradle"), "utf-8");
    expect(embGradle).toContain("debuggableVariants = []");
    expect(embGradle).toContain("closureAppEntry.ts");
    const embDebugManifest = fs.readFileSync(path.join(embDebug, "AndroidManifest.xml"), "utf-8");
    expect(embDebugManifest).not.toContain("usesCleartextTraffic");
  });

  it("enforces ExpoSecureStoreKeyVault cross-alias serialization and ExpoSqlCipherAdapter keyed transaction isolation", async () => {
    const secureStore = new InMemorySecureStorePort(10);
    const keyVaultDefault = new ExpoSecureStoreKeyVault(secureStore, { isHardwareBacked: true });
    const keyVaultExplicitAndroidDefault = new ExpoSecureStoreKeyVault(secureStore, {
      isHardwareBacked: true,
      keychainService: "key_v1",
    });
    const keyVaultSiblingDefault = new ExpoSecureStoreKeyVault(secureStore, {
      isHardwareBacked: true,
    });

    expect(keyVaultDefault.isHardwareBacked).toBe(true);
    await expect(keyVaultDefault.assertHardwareAvailable()).resolves.toBe(true);
    await expect(
      keyVaultDefault.setItem("tp.offsec.v1.too_big", "A".repeat(600))
    ).rejects.toMatchObject({
      code: "KEY_VAULT_PAYLOAD_TOO_LARGE",
    });

    // Concurrent setItemIfAbsent mixing default wrapper (omitted keychainService) with explicit
    // Android default (`keychainService: "key_v1"`) MUST share serialization and converge on ONE
    // winning key without overwriting.
    const [r1, r2, r3] = await Promise.all([
      keyVaultDefault.setItemIfAbsent("tp.offsec.v1.device_root_key", "key-winner-default"),
      keyVaultExplicitAndroidDefault.setItemIfAbsent(
        "tp.offsec.v1.device_root_key",
        "key-loser-explicit-key-v1"
      ),
      keyVaultSiblingDefault.setItemIfAbsent("tp.offsec.v1.device_root_key", "key-loser-sibling"),
    ]);
    expect(r1.value).toBe(r2.value);
    expect(r2.value).toBe(r3.value);
    expect([r1.created, r2.created, r3.created].filter(Boolean)).toHaveLength(1);
    expect(secureStore.store.get("key_v1-tp.offsec.v1.device_root_key")).toBe(r1.value);
    expect(await keyVaultExplicitAndroidDefault.getItem("tp.offsec.v1.device_root_key")).toBe(
      r1.value
    );
    expect(secureStore.observedOptions.every((o) => o.keychainAccessible === 6)).toBe(true);

    // Strict SQLCipher single-connection model:
    // - Rejects any non-PRAGMA-key statement with SQLITE_NOTADB until PRAGMA key is executed.
    // - Executes BEGIN IMMEDIATE / COMMIT / ROLLBACK / SAVEPOINT strictly on the keyed connection.
    // - Rejects overlapping BEGIN IMMEDIATE calls (proving concurrent txns never collide).
    const executedSql: string[] = [];
    let keyApplied = false;
    let inTxn = false;
    let committedRows: string[] = [];
    let stagedRows: string[] = [];
    const savepointStack: Array<{ name: string; snapshot: string[] }> = [];

    const assertKeyed = (): void => {
      if (!keyApplied) {
        throw new Error("SQLITE_NOTADB: file is not a database (PRAGMA key missing)");
      }
    };

    const fakeSqlCipherDb: ExpoSqliteDatabasePort = {
      execAsync: async (sql: string) => {
        const trimmed = sql.trim();
        executedSql.push(trimmed);
        if (/^PRAGMA\s+key\s*=\s*"x'[0-9a-f]{64}'";?$/i.test(trimmed)) {
          keyApplied = true;
          return;
        }
        assertKeyed();
        if (/^BEGIN\s+IMMEDIATE;?$/i.test(trimmed)) {
          if (inTxn) {
            throw new Error("SQLITE_ERROR: cannot start a transaction within a transaction");
          }
          inTxn = true;
          stagedRows = [...committedRows];
          savepointStack.length = 0;
          return;
        }
        if (/^COMMIT;?$/i.test(trimmed)) {
          if (!inTxn) {
            throw new Error("SQLITE_ERROR: cannot commit - no transaction is active");
          }
          committedRows = [...stagedRows];
          inTxn = false;
          savepointStack.length = 0;
          return;
        }
        if (/^ROLLBACK;?$/i.test(trimmed)) {
          if (!inTxn) {
            throw new Error("SQLITE_ERROR: cannot rollback - no transaction is active");
          }
          stagedRows = [];
          inTxn = false;
          savepointStack.length = 0;
          return;
        }
        const spCreate = /^SAVEPOINT\s+(\w+);?$/i.exec(trimmed);
        if (spCreate?.[1]) {
          if (!inTxn) throw new Error("SAVEPOINT requires active transaction");
          savepointStack.push({ name: spCreate[1], snapshot: [...stagedRows] });
          return;
        }
        const spRollback = /^ROLLBACK\s+TO\s+SAVEPOINT\s+(\w+);?$/i.exec(trimmed);
        if (spRollback?.[1]) {
          const idx = savepointStack.findIndex((s) => s.name === spRollback[1]);
          if (idx < 0) throw new Error(`SQLITE_ERROR: no such savepoint: ${spRollback[1]}`);
          stagedRows = [...savepointStack[idx]!.snapshot];
          savepointStack.splice(idx + 1);
          return;
        }
        const spRelease = /^RELEASE\s+SAVEPOINT\s+(\w+);?$/i.exec(trimmed);
        if (spRelease?.[1]) {
          const idx = savepointStack.findIndex((s) => s.name === spRelease[1]);
          if (idx < 0) throw new Error(`SQLITE_ERROR: no such savepoint: ${spRelease[1]}`);
          savepointStack.splice(idx);
          return;
        }
      },
      getFirstAsync: async <T>(sql: string): Promise<T | null> => {
        executedSql.push(sql.trim());
        assertKeyed();
        if (sql.includes("cipher_version")) {
          return { cipher_version: "4.6.1 community" } as T;
        }
        if (sql.includes("integrity_check")) {
          return { integrity_check: "ok" } as T;
        }
        const rows = inTxn ? stagedRows : committedRows;
        return (rows.length > 0 ? { v: rows[rows.length - 1] } : null) as T | null;
      },
      getAllAsync: async <T>(): Promise<T[]> => {
        assertKeyed();
        const rows = inTxn ? stagedRows : committedRows;
        return rows.map((v) => ({ v }) as T);
      },
      runAsync: async (_sql: string, ...params: unknown[]) => {
        assertKeyed();
        const value = String(params[0] ?? "");
        if (inTxn) {
          stagedRows.push(value);
          return { changes: 1, lastInsertRowId: stagedRows.length };
        }
        committedRows.push(value);
        return { changes: 1, lastInsertRowId: committedRows.length };
      },
      closeAsync: async () => undefined,
    };

    await expect(
      ExpoSqlCipherAdapter.openEncrypted({
        dbName: "bad.db",
        rawKeyHex: "not-hex'; DROP TABLE users;--",
        openDatabase: async () => fakeSqlCipherDb,
      })
    ).rejects.toMatchObject({ code: "KEY_UNAVAILABLE" });

    const validHex = "a".repeat(64);
    const adapter = await ExpoSqlCipherAdapter.openEncrypted({
      dbName: "tp_acct_123.db",
      rawKeyHex: validHex,
      openDatabase: async () => fakeSqlCipherDb,
      verifyCipherVersion: true,
    });
    expect(executedSql[0]).toBe(`PRAGMA key = "x'${validHex}'";`);
    expect(executedSql[1]).toBe("PRAGMA cipher_compatibility = 4;");
    expect(await adapter.integrityCheck()).toBe("ok");

    // 1. Failed transaction executes BEGIN IMMEDIATE + ROLLBACK on the keyed connection.
    let capturedStaleTx: SpikeSqliteAdapter | null = null;
    await expect(
      adapter.withTransactionAsync(async (tx) => {
        capturedStaleTx = tx;
        await tx.runAsync("INSERT INTO t VALUES (?)", "rolled-back-row");
        expect(await tx.getAllAsync<{ v: string }>("SELECT v FROM t")).toEqual([
          { v: "rolled-back-row" },
        ]);
        throw new Error("Simulated mid-transaction abort");
      })
    ).rejects.toThrow("Simulated mid-transaction abort");
    expect(committedRows).toEqual([]);
    expect(inTxn).toBe(false);

    // Stale transaction handle MUST fail closed after commit/rollback.
    await expect(capturedStaleTx!.runAsync("INSERT INTO t VALUES (?)", "stale")).rejects.toMatchObject({
      code: "VAULT_LOCKED",
    });

    // 2. Concurrent independent transactions MUST serialize (NEVER be mistaken for nested
    //    savepoints): if txA aborts after yielding, independent txB and standalone writes commit
    //    cleanly and survive!
    const [resA, resB, resStandalone] = await Promise.allSettled([
      adapter.withTransactionAsync(async (txA) => {
        await txA.runAsync("INSERT INTO t VALUES (?)", "A-must-rollback");
        await new Promise((r) => setTimeout(r, 25));
        throw new Error("Independent txn A failed");
      }),
      adapter.withTransactionAsync(async (txB) => {
        await txB.runAsync("INSERT INTO t VALUES (?)", "B-must-commit");
        return "B-ok";
      }),
      adapter.runAsync("INSERT INTO t VALUES (?)", "OUTSIDE-must-commit"),
    ]);
    expect(resA.status).toBe("rejected");
    expect(resB).toEqual({ status: "fulfilled", value: "B-ok" });
    expect(resStandalone.status).toBe("fulfilled");
    expect(committedRows).toEqual(["B-must-commit", "OUTSIDE-must-commit"]);

    // 3. Explicit nested `tx.withTransactionAsync(...)` uses SAVEPOINT so inner failure rolls
    //    back only the inner savepoint while the outer transaction commits. Concurrent sibling
    //    nested savepoints on the same `tx` also serialize without corrupting the savepoint stack.
    await adapter.withTransactionAsync(async (tx) => {
      await tx.runAsync("INSERT INTO t VALUES (?)", "outer-committed-row");
      const [nestedFail, nestedOk] = await Promise.allSettled([
        tx.withTransactionAsync(async (innerTx1) => {
          await innerTx1.runAsync("INSERT INTO t VALUES (?)", "inner-rolled-back-row");
          await new Promise((r) => setTimeout(r, 15));
          throw new Error("Inner failure");
        }),
        tx.withTransactionAsync(async (innerTx2) => {
          await innerTx2.runAsync("INSERT INTO t VALUES (?)", "inner-committed-row");
          return "inner-2-ok";
        }),
      ]);
      expect(nestedFail.status).toBe("rejected");
      expect(nestedOk).toEqual({ status: "fulfilled", value: "inner-2-ok" });
    });
    expect(committedRows).toEqual([
      "B-must-commit",
      "OUTSIDE-must-commit",
      "outer-committed-row",
      "inner-committed-row",
    ]);

    await adapter.closeAsync();
    await expect(adapter.integrityCheck()).rejects.toMatchObject({ code: "VAULT_LOCKED" });
  });

  it("verifies pure-TS nativeSafePrimitives parity against Node crypto/Buffer with zero node:* leaks", () => {
    const samples = [
      "",
      "abc",
      "The quick brown fox jumps over the lazy dog",
      "Tiếng Việt — 東京 — ✈️".repeat(12),
      "x".repeat(256),
    ];
    for (const sample of samples) {
      const expectedSha = crypto.createHash("sha256").update(sample, "utf-8").digest("hex");
      expect(sha256HexPure(sample)).toBe(expectedSha);

      const encodedBytes = utf8Encode(sample);
      expect(Buffer.from(encodedBytes).equals(Buffer.from(sample, "utf-8"))).toBe(true);
      expect(utf8Decode(encodedBytes)).toBe(sample);
      expect(bytesToHex(encodedBytes)).toBe(Buffer.from(sample, "utf-8").toString("hex"));

      const b64 = bytesToBase64(encodedBytes);
      expect(b64).toBe(Buffer.from(sample, "utf-8").toString("base64"));
      expect(Buffer.from(base64ToBytes(b64)).equals(Buffer.from(sample, "utf-8"))).toBe(true);
    }

    // Static check: native-bundle modules must contain zero `node:` imports or `Buffer.` calls.
    const nativeFiles = [
      path.join(__dirname, "nativeSafePrimitives.ts"),
      path.join(__dirname, "nativeAdapters.ts"),
      path.join(__dirname, "closureFontLayout.ts"),
      path.join(__dirname, "closureStartupBootstrap.ts"),
      path.join(__dirname, "nativeHarnessEntry.ts"),
      path.resolve(__dirname, "../spike_arch_sync_01/syncStore.ts"),
      path.resolve(__dirname, "../spike_arch_sync_01/syncCoordinator.ts"),
      path.resolve(__dirname, "../spike_offsec_doc_00/securityContracts.ts"),
    ];
    for (const filePath of nativeFiles) {
      const src = fs.readFileSync(filePath, "utf-8");
      expect(src).not.toMatch(/["']node:[^"']+["']/);
      expect(src).not.toMatch(/\bBuffer\./);
    }

    // 145% (HyperOS Display XXL) and 200% (Accessibility max) font-scale width & soft-break checks.
    const hyperOsMax = computeAdaptiveClosureLayout(407, 1.45);
    expect(hyperOsMax.isLargeFont).toBe(true);
    expect(hyperOsMax.fontScalePercent).toBe(145);
    expect(hyperOsMax.containerPaddingHorizontal).toBe(10);

    for (const widthDp of [360, 406.67]) {
      const metrics = computeAdaptiveClosureLayout(widthDp, 2.0);
      expect(metrics.isLargeFont).toBe(true);
      expect(metrics.isExtraLargeFont).toBe(true);
      expect(metrics.fontScalePercent).toBe(200);
      expect(metrics.layoutKey).toBe(`closure-layout-200-${Math.round(widthDp)}`);

      const statusSamples = [
        "TRUSTED_ENVIRONMENT",
        "DECRYPTION_OR_INTEGRITY_FAILED",
        "WIPE_PENDING_ACCESS_DENIED",
        "closure-alpha-91fa864c",
        "Cold reopen OK (boot=94, inc=true, keysSame=true, blobOK=true): 2 trips, SQLCipher 4.6.0 community",
        "ARCH-01 + OFFSEC-01 + DOC-00 (Embedded JS • Synthetic Data)",
        "4.6.0 community (ok)",
      ];
      for (const sample of statusSamples) {
        const displayText = insertSoftBreakOpportunities(sample);
        const overflows = findOverflowingTokensAtScale({
          displayText,
          fontSizeSp: metrics.valueFontSize,
          fontScale: 2.0,
          maxWidthDp: metrics.cardInnerWidthDp,
        });
        expect(overflows).toEqual([]);
      }

      const buttonSamples = [
        "1. Inspect Hardware Keystore",
        "2. Sign In (Keystore + /api/v1/me)",
        "3. Reopen From Keystore (Cold Check)",
        "4. Create Offline Trip (Mode A)",
        "5. Create Offline Trip (Mode B — Airplane)",
        "6. Sync Online Now (Postgres RLS)",
        "7. Run DOC-00 Vault Flow",
        "8. Verify Account Isolation",
        "9. Stage Interrupted Wipe Crash",
        "10. Logout & Revoke Session",
      ];
      for (const label of buttonSamples) {
        const displayText = insertSoftBreakOpportunities(label);
        const overflows = findOverflowingTokensAtScale({
          displayText,
          fontSizeSp: metrics.buttonFontSize,
          fontScale: 2.0,
          maxWidthDp: metrics.buttonInnerWidthDp,
        });
        expect(overflows).toEqual([]);
      }
    }
  });

  it("verifies ExpoEncryptedFileVault account isolation, wipe-journal crash recovery, and combined ARCH-01/OFFSEC-01/DOC-00 workflow", async () => {
    const rootDir = makeTempDir("tp-native-closure-");
    const cipher = new NodeHostAeadCipher();
    const fsPort = new NodeBackedExpoFileSystem(rootDir);
    const secureStore = new InMemorySecureStorePort();
    const keyVault = new ExpoSecureStoreKeyVault(secureStore, { isHardwareBacked: false });

    // 1. Test interrupted-wipe crash recovery when diagnostic report JSON is truncated/corrupt.
    const crashVault = new ExpoEncryptedFileVault(fsPort, "acct-crash-test", keyVault, cipher);
    await crashVault.unlock({ createIfMissing: true });
    const blob = await crashVault.writeEncryptedBlob({
      scopeId: "trip:crash",
      documentId: "doc-crash-1",
      content: SYNTH_PDF,
    });
    // Raw file on disk must never contain PDF header or synthetic secrets.
    const rawDisk = fs.readFileSync(blob.blobUri.replace(/^file:\/\//, ""));
    expect(rawDisk.includes(Buffer.from("%PDF-1.4"))).toBe(false);
    expect(rawDisk.includes(Buffer.from("SYNTH-PASSPORT-998877"))).toBe(false);

    // Seed a dummy SQLite DB + WAL + SHM under Expo SQLite dir to verify crash recovery purges them.
    const crashDbBase = path.join(rootDir, "SQLite", crashVault.dbFilename);
    fs.mkdirSync(path.dirname(crashDbBase), { recursive: true });
    fs.writeFileSync(crashDbBase, "encrypted-db-placeholder");
    fs.writeFileSync(`${crashDbBase}-wal`, "encrypted-wal-placeholder");
    fs.writeFileSync(`${crashDbBase}-shm`, "encrypted-shm-placeholder");

    await expect(
      crashVault.wipeAccount("REMOTE_SESSION_REVOKED", { crashAt: "AFTER_KEY_DESTROY" })
    ).rejects.toThrow(SimulatedCrashError);
    await expect(crashVault.unlock({ createIfMissing: false })).rejects.toMatchObject({
      code: "WIPE_PENDING_ACCESS_DENIED",
    });

    // Simulate abrupt force-stop leaving malformed diagnostic JSON alongside pending wipe journal.
    const corruptReportUri = `${fsPort.documentDirectory}closure_device_report.json`;
    await fsPort.writeAsStringAsync(corruptReportUri, '{"launchCount": 3, "lastAct', {
      encoding: "utf8",
    });

    const boot = await runFailClosedClosureBootstrap({
      fileSystem: fsPort,
      keyVault,
      reportUri: corruptReportUri,
      createDefaultReport: () => ({ launchCount: 0, ok: true }),
    });
    expect(boot.recovery.recoveredWipeIds).toHaveLength(1);
    expect(boot.recovery.remainingPendingWipes).toBe(0);
    expect(boot.diagnosticReportRecoveredFromCorruption).toBe(true);
    expect(boot.report).toEqual({ launchCount: 0, ok: true });
    expect(fs.existsSync(crashVault.accountRootUri.replace(/^file:\/\//, ""))).toBe(false);
    expect(fs.existsSync(crashDbBase)).toBe(false);
    expect(fs.existsSync(`${crashDbBase}-wal`)).toBe(false);
    expect(fs.existsSync(`${crashDbBase}-shm`)).toBe(false);

    // Atomic diagnostic report persistence writes cleanly via staging + rename.
    await writeDiagnosticReportAtomically({
      fileSystem: fsPort,
      reportUri: corruptReportUri,
      report: { launchCount: 1, ok: true },
      nonceHex: "abcdef012345",
    });
    const cleanBoot = await runFailClosedClosureBootstrap({
      fileSystem: fsPort,
      keyVault,
      reportUri: corruptReportUri,
      createDefaultReport: () => ({ launchCount: 0, ok: false }),
    });
    expect(cleanBoot.diagnosticReportRecoveredFromCorruption).toBe(false);
    expect(cleanBoot.report).toEqual({ launchCount: 1, ok: true });

    // 1b. Multi-account isolation on ExpoFileSystem port (distinct dirs & transplant rejection).
    const acctAVault = new ExpoEncryptedFileVault(fsPort, "acct-iso-a", keyVault, cipher);
    const acctBVault = new ExpoEncryptedFileVault(fsPort, "acct-iso-b", keyVault, cipher);
    await Promise.all([
      acctAVault.unlock({ createIfMissing: true }),
      acctBVault.unlock({ createIfMissing: true }),
    ]);
    expect(acctAVault.accountRootUri).not.toBe(acctBVault.accountRootUri);
    const blobA = await acctAVault.writeEncryptedBlob({
      scopeId: "trip:shared",
      documentId: "doc-a",
      content: SYNTH_PDF,
    });
    const blobB = await acctBVault.writeEncryptedBlob({
      scopeId: "trip:shared",
      documentId: "doc-b",
      content: utf8Bytes("%PDF-1.4\n% BRAVO\n%%EOF\n"),
    });
    // Transplant Account A's encrypted .enc file over Account B's blob -> AAD/key mismatch.
    fs.copyFileSync(
      blobA.blobUri.replace(/^file:\/\//, ""),
      blobB.blobUri.replace(/^file:\/\//, "")
    );
    await expect(
      acctBVault.readEncryptedBlob({
        scopeId: "trip:shared",
        cacheId: blobB.cacheId,
        expectedSha256: blobB.sha256,
      })
    ).rejects.toMatchObject({ code: "DECRYPTION_OR_INTEGRITY_FAILED" });
    await acctAVault.wipeAccount("LOGOUT");
    await acctBVault.wipeAccount("LOGOUT");

    // 2. Run combined ARCH-01 + OFFSEC-01 + DOC-00 native workflow with strict offline API isolation.
    let apiReachable = true;
    let offlineRequestAttempts = 0;
    const syncedTrips = new Map<string, Record<string, unknown>>();
    const vaultDocs = new Map<
      string,
      { owner: string; bytes: Uint8Array; revoked: boolean; grantToken: string }
    >();

    const mockFetch: typeof fetch = async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (!apiReachable) {
        offlineRequestAttempts += 1;
        throw new TypeError("Network request failed (API isolated offline)");
      }
      const headers = new Headers(init?.headers);
      const auth = headers.get("authorization") ?? "";

      if (url.endsWith("/api/v1/me")) {
        return new Response(JSON.stringify({ subject: "closure-user-alpha" }), { status: 200 });
      }
      if (url.includes("/_spike/sync/changes")) {
        return new Response(
          JSON.stringify({
            protocol_version: 1,
            entitlement_events: [],
            next_control_cursor: "0:0",
            changes: [],
            next_cursor: "0:0",
            has_more: false,
            server_time: new Date().toISOString(),
          }),
          { status: 200 }
        );
      }
      if (url.includes("/_spike/sync/commands") && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as {
          operation_id: string;
          entity_id: string;
          scope_id?: string;
          payload: { title: string; destination: string; notes: string };
        };
        const nowIso = new Date().toISOString();
        const scopeId = body.scope_id ?? `trip:${body.entity_id}`;
        const serverTrip = {
          id: body.entity_id,
          scope_id: scopeId,
          title: body.payload.title,
          destination: body.payload.destination,
          notes: body.payload.notes,
          version: 1,
          deleted_at: null,
          updated_at: nowIso,
        };
        syncedTrips.set(body.entity_id, serverTrip);
        return new Response(
          JSON.stringify({
            operation_id: body.operation_id,
            replayed: false,
            entity_id: body.entity_id,
            scope_id: scopeId,
            version: 1,
            change_seq: 1,
            deleted_at: null,
            server_trip: serverTrip,
            applied_at: nowIso,
          }),
          { status: 200 }
        );
      }
      if (url.endsWith("/_spike/v1/vault/documents") && init?.method === "POST") {
        const docId = "doc-closure-001";
        vaultDocs.set(docId, {
          owner: auth,
          bytes: new Uint8Array(init.body as Buffer),
          revoked: false,
          grantToken: "grant-closure-token-1",
        });
        return new Response(JSON.stringify({ document_id: docId }), { status: 201 });
      }
      if (url.includes("/_spike/v1/vault/documents/")) {
        const match = /\/documents\/([^/?]+)/.exec(url);
        const docId = match?.[1] ?? "";
        const doc = vaultDocs.get(docId);
        if (!doc || doc.owner !== auth) {
          return new Response(
            JSON.stringify({ code: "FORBIDDEN", detail: "You do not have permission." }),
            { status: 403 }
          );
        }
        if (url.includes("/access-grant")) {
          return new Response(JSON.stringify({ grant_token: doc.grantToken }), { status: 200 });
        }
        if (url.includes("/revoke")) {
          doc.revoked = true;
          return new Response(JSON.stringify({ status: "DELETED" }), { status: 200 });
        }
        if (url.includes("/download")) {
          if (doc.revoked || headers.get("x-vault-grant") !== doc.grantToken) {
            return new Response(JSON.stringify({ code: "FORBIDDEN" }), { status: 403 });
          }
          return new Response(Buffer.from(doc.bytes), { status: 200 });
        }
      }
      return new Response("Not found", { status: 404 });
    };

    const sqliteDir = path.join(rootDir, "sqlite");
    fs.mkdirSync(sqliteDir, { recursive: true });
    // Bridge real host SQLite 3 through `ExpoSqlCipherAdapter.openEncrypted` so the full
    // `runNativeClosureWorkflow` + `SyncStore` executes on `ExpoSqlCipherAdapter` transactions!
    const openHostSqliteThroughSqlCipherAdapter = async (
      dbName: string,
      rawKeyHex: string
    ): Promise<SpikeSqliteAdapter> =>
      ExpoSqlCipherAdapter.openEncrypted({
        dbName,
        rawKeyHex,
        verifyCipherVersion: false,
        openDatabase: async (name) => {
          const bridge = await RealSqliteBridgeAdapter.open(path.join(sqliteDir, name));
          let pragmaKeySeen = false;
          const assertKeySeen = (): void => {
            if (!pragmaKeySeen) {
              throw new Error("SQLITE_NOTADB: PRAGMA key must execute first");
            }
          };
          return {
            execAsync: async (source: string) => {
              const trimmed = source.trim();
              if (/^PRAGMA\s+key\s*=\s*"x'[0-9a-f]{64}'";?$/i.test(trimmed)) {
                pragmaKeySeen = true;
                return;
              }
              assertKeySeen();
              if (/^PRAGMA\s+cipher_compatibility/i.test(trimmed)) {
                return;
              }
              if (/^(BEGIN\s+IMMEDIATE|COMMIT|ROLLBACK|SAVEPOINT|RELEASE\s+SAVEPOINT|ROLLBACK\s+TO\s+SAVEPOINT)\b/i.test(trimmed)) {
                // Single-statement txn control executes via conn.execute (no executescript commit).
                await bridge.runAsync(trimmed);
                return;
              }
              await bridge.execAsync(source);
            },
            getFirstAsync: async <T>(source: string, ...params: unknown[]) => {
              assertKeySeen();
              return bridge.getFirstAsync<T>(source, ...params);
            },
            getAllAsync: async <T>(source: string, ...params: unknown[]) => {
              assertKeySeen();
              return bridge.getAllAsync<T>(source, ...params);
            },
            runAsync: async (source: string, ...params: unknown[]) => {
              assertKeySeen();
              return (await bridge.runAsync(source, ...params)) as SQLiteRunResult;
            },
            closeAsync: () => bridge.closeAsync(),
          };
        },
      });

    const result = await runNativeClosureWorkflow({
      baseUrl: "http://127.0.0.1:8000",
      accountId: "acct-closure-alpha",
      accessToken: "token-alpha",
      otherAccountToken: "token-bravo",
      syntheticPdfBytes: SYNTH_PDF,
      keyVault,
      fileSystem: fsPort,
      cipher,
      openSqlCipherDb: (dbName, rawKeyHex) =>
        openHostSqliteThroughSqlCipherAdapter(dbName, rawKeyHex),
      fetchImpl: mockFetch,
      setApiReachable: async (reachable) => {
        apiReachable = reachable;
      },
    });

    expect(result.signedInSubject).toBe("closure-user-alpha");
    expect(result.badgeAfterOfflineRestart).toBe("Pending sync");
    expect(result.badgeAfterOnlineSync).toBe("Synced");
    expect(result.offlineReadAfterSecondRestartTitle).toBe("Kyoto Offline Closure Trip");
    expect(result.vaultRevokeInvalidatedGrant).toBe(true);
    expect(offlineRequestAttempts).toBeGreaterThanOrEqual(1);
    expect(JSON.stringify(result.redactedTelemetryEvents)).not.toContain("token-alpha");
    expect(JSON.stringify(result.redactedTelemetryEvents)).not.toContain("SYNTH-PASSPORT-998877");
  });

  it("fail-closed combined evidence validator rejects host/prebuild/emulator records and missing hardware security checks", () => {
    const completePhysicalRecord: CombinedAndroidClosureEvidenceRecord = {
      executionMode: "PHYSICAL_ANDROID_DEVICE",
      transport: "WIRELESS_ADB",
      deviceSerial: "10.4.4.246:45957",
      manufacturer: "Xiaomi",
      model: "23090RA98G",
      androidRelease: "14",
      apiLevel: 34,
      buildFingerprint: "Redmi/zircon_global/zircon:14/UP1A/OS1.0:user/release-keys",
      applicationId: "com.travelpartner.mobile",
      apkSha256: "a".repeat(64),
      embeddedDebugJsBundleVerified: true,
      keystoreAuthVerified: true,
      apiForwardingRemovedDuringOfflinePhases: true,
      offlinePhaseBackendRequestCount: 0,
      modeAApiIsolationVerified: true,
      modeAApiIsolationBackendRequestCount: 0,
      modeBGenuineOfflineVerified: true,
      modeBOfflineBackendRequestCount: 0,
      offlineCreateColdRestartVerified: true,
      onlineSyncRlsVerified: true,
      offlineReadAfterColdRestartVerified: true,
      logcatJwtLeakCount: 0,
      serverLogJwtLeakCount: 0,
      matchedCorrelationIds: ["mob-sync-1"],
      talkBackVerified: true,
      fontScale200Verified: true,
      secureStoreHardwareAvailable: true,
      hardwareKeystoreSecurityLevel: "TRUSTED_ENVIRONMENT",
      keystoreInsideSecureHardware: true,
      keystoreKeySurvivedForceStop: true,
      keystoreKeySurvivedColdReboot: true,
      sqlcipherCipherVersion: "4.6.1 community",
      sqlcipherHeaderNotPlaintextSqlite: true,
      sqlcipherPlaintextLeakCount: 0,
      encryptedCachePlaintextLeakCount: 0,
      multiAccountIsolationVerifiedOnDevice: true,
      logoutAndRevocationWipeVerifiedOnDevice: true,
      interruptedWipeRecoveryVerifiedAfterForceStop: true,
      apkManifestAllowBackupFalse: true,
      apkManifestDataExtractionRulesPresent: true,
      apkManifestNoGlobalCleartext: true,
      flagSecureAppSwitcherVerified: true,
      doc00UploadDownloadIdorRevokeVerified: true,
      logcatSensitiveSecretLeakCount: 0,
      serverLogSensitiveSecretLeakCount: 0,
    };

    expect(validateCombinedAndroidClosureEvidence(completePhysicalRecord)).toEqual({
      valid: true,
      errors: [],
    });

    // Formalized Redmi HyperOS OEM-maximum (145%) acceptance record passes when explicitly accepted.
    expect(
      validateCombinedAndroidClosureEvidence({
        ...completePhysicalRecord,
        talkBackVerified: false,
        talkBackRemovedByOwnerDecision: true,
        fontScale200Verified: false,
        fontScaleOemMaxVerified: true,
        observedMaxFontScale: 1.45,
        fontScaleOemCeilingAccepted: true,
      })
    ).toEqual({
      valid: true,
      errors: [],
    });

    // Rejects PREBUILD_CONFIG_ONLY / HOST_JEST_ONLY / ANDROID_EMULATOR.
    for (const badMode of [
      "PREBUILD_CONFIG_ONLY",
      "HOST_JEST_ONLY",
      "ANDROID_EMULATOR",
      "METRO_BUNDLE_EXPORT_ONLY",
    ] as const) {
      const check = validateCombinedAndroidClosureEvidence({
        ...completePhysicalRecord,
        executionMode: badMode,
      });
      expect(check.valid).toBe(false);
      expect(check.errors).toContain(`NON_PHYSICAL_DEVICE_EVIDENCE_REJECTED:${badMode}`);
    }

    // Rejects software-only keystore, missing Mode A/B checks, plaintext SQLite header, missing allowBackup=false, missing FLAG_SECURE, and logcat leaks.
    const failedSecurity = validateCombinedAndroidClosureEvidence({
      ...completePhysicalRecord,
      embeddedDebugJsBundleVerified: false,
      modeAApiIsolationVerified: false,
      modeBGenuineOfflineVerified: false,
      hardwareKeystoreSecurityLevel: "SOFTWARE",
      keystoreInsideSecureHardware: false,
      keystoreKeySurvivedColdReboot: false,
      sqlcipherHeaderNotPlaintextSqlite: false,
      apkManifestAllowBackupFalse: false,
      flagSecureAppSwitcherVerified: false,
      logcatSensitiveSecretLeakCount: 1,
    });
    expect(failedSecurity.valid).toBe(false);
    expect(failedSecurity.errors).toContain("AC-AD-02:EMBEDDED_DEBUG_JS_BUNDLE_NOT_VERIFIED");
    expect(failedSecurity.errors).toContain("AC-AD-04:MODE_A_API_ISOLATION_NOT_VERIFIED");
    expect(failedSecurity.errors).toContain("AC-AD-04:MODE_B_GENUINE_AIRPLANE_OFFLINE_NOT_VERIFIED");
    expect(failedSecurity.errors).toContain("AC-HD-01:HARDWARE_KEYSTORE_NOT_VERIFIED:SOFTWARE");
    expect(failedSecurity.errors).toContain("AC-HD-01:KEYSTORE_KEY_COLD_REBOOT_NOT_VERIFIED");
    expect(failedSecurity.errors).toContain("AC-HD-02:SQLITE_HEADER_STILL_PLAINTEXT");
    expect(failedSecurity.errors).toContain("AC-HD-05:APK_ALLOW_BACKUP_NOT_FALSE");
    expect(failedSecurity.errors).toContain("AC-HD-06:FLAG_SECURE_APP_SWITCHER_NOT_VERIFIED");
    expect(failedSecurity.errors).toContain("AC-HD-08:LOGCAT_SENSITIVE_LEAK_DETECTED");
  });
});
