/**
 * Production R1 Android Development APK Builder (`com.travelpartner.mobile`).
 *
 * Builds the actual production TravelPartner Android APK directly from unmodified
 * `apps/mobile/app.json` (`expo-router/entry`, real production routes/providers, and
 * `plugins/withAndroidSecurityHardening.cjs`), inspects generated native security files
 * and APK metadata via `aapt2` and `jar`, writes the APK + JSON summary under a gitignored
 * `.local/` directory (default `.local/r1-0-b6-apk/`, overrideable via `--output-dir=.local/...`),
 * and cleans up ephemeral `apps/mobile/android/` unless `--keep-android` is specified.
 *
 * Usage:
 *   node apps/mobile/scripts/build-r1-android-apk.mjs [--abi=arm64-v8a|all] [--standalone-offline] [--output-dir=.local/r1-1-b7-apk] [--keep-android] [--overwrite-existing-android]
 */

import { spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const MOBILE_ROOT = path.resolve(__dirname, "..");
const REPO_ROOT = path.resolve(MOBILE_ROOT, "../..");
const ANDROID_DIR = path.join(MOBILE_ROOT, "android");
const DEFAULT_OUTPUT_DIR = path.join(REPO_ROOT, ".local", "r1-0-b6-apk");

export function resolveOutputDir(rawArg, repoRoot = REPO_ROOT) {
  if (!rawArg || !rawArg.trim()) {
    return path.join(repoRoot, ".local", "r1-0-b6-apk");
  }
  const localRoot = path.resolve(repoRoot, ".local");
  const resolved = path.isAbsolute(rawArg)
    ? path.resolve(rawArg)
    : path.resolve(repoRoot, rawArg.trim());
  const rel = path.relative(localRoot, resolved);
  if (!rel || rel.startsWith("..") || path.isAbsolute(rel)) {
    throw new Error(
      `Refusing --output-dir outside gitignored .local/: ${rawArg}. ` +
        "Pass a subdirectory under .local/ (e.g., --output-dir=.local/r1-1-b7-apk)."
    );
  }
  return resolved;
}

const require = createRequire(import.meta.url);
const { assertSafePublicAuthEnv } = require("./validate-public-auth-env.cjs");
const { verifyLockedSdk } = require("./verify-locked-sdk.cjs");
const { verifyNativeToolchain } = require("./verify-native-toolchain.cjs");

function locateAndroidSdk() {
  const candidates = [
    process.env.ANDROID_HOME,
    process.env.ANDROID_SDK_ROOT,
    process.platform === "win32" ? "D:\\Android\\Sdk" : null,
    process.platform === "win32"
      ? path.join(process.env.LOCALAPPDATA ?? "", "Android", "Sdk")
      : null,
    process.platform === "win32" ? "C:\\Android\\Sdk" : null,
  ].filter(Boolean);
  for (const dir of candidates) {
    if (fs.existsSync(dir)) {
      return dir;
    }
  }
  throw new Error(
    "Android SDK not found (set ANDROID_HOME or install into D:\\Android\\Sdk or %LOCALAPPDATA%\\Android\\Sdk)."
  );
}

function locateAapt2(sdkDir) {
  const buildToolsDir = path.join(sdkDir, "build-tools");
  if (!fs.existsSync(buildToolsDir)) {
    return null;
  }
  const versions = fs
    .readdirSync(buildToolsDir)
    .filter((entry) => fs.statSync(path.join(buildToolsDir, entry)).isDirectory())
    .sort()
    .reverse();
  const exe = process.platform === "win32" ? "aapt2.exe" : "aapt2";
  for (const ver of versions) {
    const candidate = path.join(buildToolsDir, ver, exe);
    if (fs.existsSync(candidate)) {
      return candidate;
    }
  }
  return null;
}

function runOrThrow(cmd, args, opts = {}) {
  console.log(`\n$ ${cmd} ${args.join(" ")}`);
  const res = spawnSync(cmd, args, {
    stdio: "inherit",
    cwd: opts.cwd ?? MOBILE_ROOT,
    env: opts.env ?? process.env,
    shell: opts.shell ?? false,
  });
  if (res.error) {
    throw res.error;
  }
  if (res.status !== 0) {
    throw new Error(`Command failed (${res.status}): ${cmd} ${args.join(" ")}`);
  }
}

function readGitState() {
  const headRes = spawnSync("git", ["rev-parse", "HEAD"], {
    cwd: REPO_ROOT,
    encoding: "utf-8",
  });
  const statusRes = spawnSync("git", ["status", "--short", "--untracked-files=no"], {
    cwd: REPO_ROOT,
    encoding: "utf-8",
  });
  return {
    git_head: (headRes.stdout ?? "").trim() || "unknown",
    tracked_worktree_clean: (statusRes.stdout ?? "").trim().length === 0,
  };
}

function sha256File(filePath) {
  const hash = crypto.createHash("sha256");
  hash.update(fs.readFileSync(filePath));
  return hash.digest("hex");
}

function configureStandaloneOfflineBundle() {
  // For physical Mode B Airplane Mode E2E (zero Metro bundler), embed the real production
  // expo-router/entry bundle into the debug APK without altering any tracked source or config.
  const appGradlePath = path.join(ANDROID_DIR, "app", "build.gradle");
  const appGradle = fs.readFileSync(appGradlePath, "utf-8");
  if (!appGradle.includes("debuggableVariants = []")) {
    const updatedGradle = appGradle.replace(
      /(react\s*\{)/,
      "$1\n    debuggableVariants = []"
    );
    if (updatedGradle === appGradle) {
      throw new Error("Could not inject debuggableVariants = [] into generated app/build.gradle.");
    }
    fs.writeFileSync(appGradlePath, updatedGradle, "utf-8");
  }

  const mainAppPath = path.join(
    ANDROID_DIR,
    "app",
    "src",
    "main",
    "java",
    "com",
    "travelpartner",
    "mobile",
    "MainApplication.kt"
  );
  const mainApp = fs.readFileSync(mainAppPath, "utf-8");
  if (!mainApp.includes("override fun getUseDeveloperSupport(): Boolean = false")) {
    const updatedMainApp = mainApp.replace(
      /override fun getUseDeveloperSupport\(\): Boolean\s*=\s*BuildConfig\.DEBUG/,
      "override fun getUseDeveloperSupport(): Boolean = false"
    );
    if (updatedMainApp === mainApp) {
      throw new Error("Could not disable developer support in generated MainApplication.kt.");
    }
    fs.writeFileSync(mainAppPath, updatedMainApp, "utf-8");
  }
}

function assertProductionPrebuild(environment) {
  const gradleProps = fs.readFileSync(path.join(ANDROID_DIR, "gradle.properties"), "utf-8");
  const mainManifest = fs.readFileSync(
    path.join(ANDROID_DIR, "app", "src", "main", "AndroidManifest.xml"),
    "utf-8"
  );
  const debugManifestPath = path.join(ANDROID_DIR, "app", "src", "debug", "AndroidManifest.xml");
  const debugManifest = fs.existsSync(debugManifestPath)
    ? fs.readFileSync(debugManifestPath, "utf-8")
    : "";
  const appBuildGradle = fs.readFileSync(path.join(ANDROID_DIR, "app", "build.gradle"), "utf-8");
  const mainXmlDir = path.join(ANDROID_DIR, "app", "src", "main", "res", "xml");
  const debugXmlDir = path.join(ANDROID_DIR, "app", "src", "debug", "res", "xml");
  const pkgDir = path.join(
    ANDROID_DIR,
    "app",
    "src",
    "main",
    "java",
    "com",
    "travelpartner",
    "mobile"
  );
  const mainActivity = fs.readFileSync(path.join(pkgDir, "MainActivity.kt"), "utf-8");
  const mainApp = fs.readFileSync(path.join(pkgDir, "MainApplication.kt"), "utf-8");
  const releaseNetCfg = fs.readFileSync(
    path.join(mainXmlDir, "tp_network_security_config.xml"),
    "utf-8"
  );
  const debugNetCfgPath = path.join(debugXmlDir, "tp_network_security_config.xml");

  const checks = {
    sqlcipher_gradle_property: gradleProps.includes("expo.sqlite.useSQLCipher=true"),
    application_id_com_travelpartner_mobile: /applicationId\s+['"]com\.travelpartner\.mobile['"]/.test(
      appBuildGradle
    ),
    no_spike_closure_entry: !appBuildGradle.includes("closureAppEntry"),
    manifest_allow_backup_false: mainManifest.includes('android:allowBackup="false"'),
    manifest_full_backup_rules: mainManifest.includes(
      'android:fullBackupContent="@xml/tp_backup_rules"'
    ),
    manifest_data_extraction_rules: mainManifest.includes(
      'android:dataExtractionRules="@xml/tp_data_extraction_rules"'
    ),
    manifest_network_security_config: mainManifest.includes(
      'android:networkSecurityConfig="@xml/tp_network_security_config"'
    ),
    manifest_travelpartner_scheme: mainManifest.includes('android:scheme="travelpartner"'),
    manifest_no_global_cleartext: !mainManifest.includes('usesCleartextTraffic="true"'),
    debug_manifest_no_global_cleartext: !debugManifest.includes('usesCleartextTraffic="true"'),
    release_net_config_forbids_cleartext: releaseNetCfg.includes(
      'cleartextTrafficPermitted="false"'
    ),
    debug_loopback_net_config_matches_env:
      environment === "local" ? fs.existsSync(debugNetCfgPath) : !fs.existsSync(debugNetCfgPath),
    backup_rules_xml_exists: fs.existsSync(path.join(mainXmlDir, "tp_backup_rules.xml")),
    data_extraction_rules_xml_exists: fs.existsSync(
      path.join(mainXmlDir, "tp_data_extraction_rules.xml")
    ),
    main_activity_flag_secure: mainActivity.includes("WindowManager.LayoutParams.FLAG_SECURE"),
    main_activity_display_metrics_refresh: mainActivity.includes(
      "DisplayMetricsHolder.initDisplayMetrics(this)"
    ),
    main_activity_fontscale_reload: mainActivity.includes("reloadReactHostForFontScaleChange()"),
    main_application_crypto_package: mainApp.includes("TravelPartnerCryptoPackage()"),
    main_application_no_spike_crypto: !mainApp.includes("ClosureCryptoPackage"),
    travel_partner_crypto_module_exists: fs.existsSync(
      path.join(pkgDir, "TravelPartnerCryptoModule.kt")
    ),
    travel_partner_crypto_package_exists: fs.existsSync(
      path.join(pkgDir, "TravelPartnerCryptoPackage.kt")
    ),
  };

  const failures = Object.entries(checks)
    .filter(([, ok]) => !ok)
    .map(([name]) => name);
  if (failures.length > 0) {
    throw new Error(`Production prebuild verification failed: ${failures.join(", ")}`);
  }
  return checks;
}

function inspectBuiltApkDexSymbols(apkPath) {
  // Inspect uncompressed or deflated DEX entries via Python stdlib zipfile (no extra deps)
  // to confirm TravelPartnerCryptoModule and expo-secure-store compiled into the APK DEX.
  const pyBin =
    process.platform === "win32" &&
    fs.existsSync(path.join(REPO_ROOT, "backend", ".venv", "Scripts", "python.exe"))
      ? path.join(REPO_ROOT, "backend", ".venv", "Scripts", "python.exe")
      : process.platform === "win32"
        ? "python"
        : "python3";
  const script = [
    "import json, sys, zipfile",
    "apk = sys.argv[1]",
    "needles = {",
    "  'TravelPartnerCryptoModule': b'TravelPartnerCryptoModule',",
    "  'TravelPartnerCryptoPackage': b'TravelPartnerCryptoPackage',",
    "  'ExpoSecureStoreModule': b'SecureStoreModule',",
    "  'ExpoSQLiteModule': b'SQLiteModule',",
    "  'ClosureCryptoModule': b'ClosureCryptoModule',",
    "}",
    "found = {k: False for k in needles}",
    "dex_count = 0",
    "with zipfile.ZipFile(apk, 'r') as zf:",
    "  for name in zf.namelist():",
    "    if name.endswith('.dex'):",
    "      dex_count += 1",
    "      data = zf.read(name)",
    "      for k, needle in needles.items():",
    "        if needle in data:",
    "          found[k] = True",
    "print(json.dumps({'dex_count': dex_count, 'symbols': found}))",
  ].join("\n");
  const res = spawnSync(pyBin, ["-c", script, apkPath], { encoding: "utf-8" });
  if (res.status !== 0 || !res.stdout) {
    return { dex_count: 0, symbols: {} };
  }
  return JSON.parse(res.stdout.trim());
}

export function assertAndroidDirSafeForBuild(androidDir, options = {}) {
  const overwriteExisting = Boolean(options.overwriteExisting);
  if (fs.existsSync(androidDir) && !overwriteExisting) {
    throw new Error(
      `Refusing to overwrite or delete pre-existing native directory at ${androidDir}. ` +
        "Move/remove it manually first, or pass --overwrite-existing-android explicitly if you want to replace it."
    );
  }
}

function main() {
  const abiArg = process.argv.find((a) => a.startsWith("--abi="))?.split("=")[1] ?? "arm64-v8a";
  const outputDirArg = process.argv.find((a) => a.startsWith("--output-dir="))?.slice("--output-dir=".length);
  const outputDir = outputDirArg ? resolveOutputDir(outputDirArg) : DEFAULT_OUTPUT_DIR;
  const standaloneOffline = process.argv.includes("--standalone-offline");
  const keepAndroid = process.argv.includes("--keep-android");
  const overwriteExistingAndroid = process.argv.includes("--overwrite-existing-android");

  // Never wipe or delete a developer's pre-existing `apps/mobile/android/` unless explicitly requested.
  assertAndroidDirSafeForBuild(ANDROID_DIR, { overwriteExisting: overwriteExistingAndroid });

  const environment = (process.env.EXPO_PUBLIC_ENVIRONMENT ?? "local").trim().toLowerCase();
  const sdkDir = locateAndroidSdk();
  const javaHome = process.env.JAVA_HOME || "C:\\Program Files\\Java\\jdk-17";
  if (!fs.existsSync(javaHome)) {
    throw new Error(`JDK not found at JAVA_HOME=${javaHome}.`);
  }

  const buildEnv = {
    ...process.env,
    ANDROID_HOME: sdkDir,
    ANDROID_SDK_ROOT: sdkDir,
    JAVA_HOME: javaHome,
    EXPO_NO_TELEMETRY: "1",
    EXPO_PUBLIC_ENVIRONMENT: environment,
    EXPO_PUBLIC_API_BASE_URL: process.env.EXPO_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8000",
    EXPO_PUBLIC_AUTH_BASE_URL:
      process.env.EXPO_PUBLIC_AUTH_BASE_URL ?? "http://127.0.0.1:8001/auth/v1",
    EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY:
      process.env.EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY ?? "local-dev-publishable-key",
    EXPO_PUBLIC_AUTH_REDIRECT_URL:
      process.env.EXPO_PUBLIC_AUTH_REDIRECT_URL ?? "travelpartner://auth/callback",
    EXPO_PUBLIC_HTTP_TIMEOUT_MS: process.env.EXPO_PUBLIC_HTTP_TIMEOUT_MS ?? "5000",
    PATH: `${path.join(javaHome, "bin")}${path.delimiter}${path.join(sdkDir, "platform-tools")}${path.delimiter}${process.env.PATH ?? ""}`,
  };

  // Enforce privileged Supabase key rejection before running native prebuild or Gradle.
  assertSafePublicAuthEnv(buildEnv, { requireInNonLocal: true });
  const sdkGuards = verifyLockedSdk();
  const toolchain = verifyNativeToolchain({ sdkDir, javaHome, pins: sdkGuards.toolchain, env: buildEnv });
  if (fs.existsSync(outputDir) && fs.readdirSync(outputDir).length) {
    throw new Error("Refusing to overwrite build provenance; use a fresh ignored output directory");
  }
  fs.mkdirSync(outputDir, { recursive: true });
  buildEnv.TP_NATIVE_PROVENANCE_DIR = outputDir;
  buildEnv.TP_SDK_MANIFEST = path.join(MOBILE_ROOT, "patches/locked-sdk-guards.json");
  fs.writeFileSync(path.join(outputDir, "locked-sdk-source-inputs.json"),
    JSON.stringify(sdkGuards, null, 2));

  const gitState = readGitState();
  const startedAt = new Date().toISOString();
  const packageJsonPath = path.join(MOBILE_ROOT, "package.json");
  const originalPackageJson = fs.readFileSync(packageJsonPath);
  let managedAndroidDir = false;

  try {
    const expoCli = path.join(MOBILE_ROOT, "node_modules", "expo", "bin", "cli");
    managedAndroidDir = true;
    runOrThrow(
      process.execPath,
      [expoCli, "prebuild", "--platform", "android", "--clean", "--no-install"],
      { cwd: MOBILE_ROOT, env: buildEnv }
    );

    const prebuildChecks = assertProductionPrebuild(environment);

    if (standaloneOffline) {
      configureStandaloneOfflineBundle();
    }

    const gradlew = process.platform === "win32" ? "gradlew.bat" : "./gradlew";
    const gradleArgs = [":app:assembleDebug", ":app:travelPartnerNativeDependencyReceipt", "--no-daemon",
      "--init-script", path.join(MOBILE_ROOT, "scripts/locked-sdk-source-build.init.gradle")];
    if (abiArg && abiArg !== "all") {
      gradleArgs.push(`-PreactNativeArchitectures=${abiArg}`);
    }
    runOrThrow(gradlew, gradleArgs, {
      cwd: ANDROID_DIR,
      env: buildEnv,
      shell: process.platform === "win32",
    });

    const builtApk = path.join(
      ANDROID_DIR,
      "app",
      "build",
      "outputs",
      "apk",
      "debug",
      "app-debug.apk"
    );
    if (!fs.existsSync(builtApk)) {
      throw new Error(`Expected APK missing at ${builtApk}`);
    }
    // Fail before publishing/copying any APK if consumed bytecode/DEX guards are absent.
    runOrThrow(process.env.TP_PYTHON ?? "python", [
      path.join(REPO_ROOT, "tools/b6-android-probe/verify_sdk_bytecode.py"),
      "--mobile", MOBILE_ROOT, "--apk", builtApk, "--output", outputDir, "--sdk", sdkDir,
    ], { cwd: REPO_ROOT, env: buildEnv });

    fs.mkdirSync(outputDir, { recursive: true });
    const apkFilename = standaloneOffline ? "app-debug-standalone-offline.apk" : "app-debug.apk";
    const outApk = path.join(outputDir, apkFilename);
    fs.copyFileSync(builtApk, outApk);
    const apkSha256 = sha256File(outApk);
    const apkBytes = fs.statSync(outApk).size;

    const aapt2 = locateAapt2(sdkDir);
    let manifestTree = "";
    let badging = "";
    if (aapt2) {
      const mRes = spawnSync(aapt2, ["dump", "xmltree", outApk, "--file", "AndroidManifest.xml"], {
        encoding: "utf-8",
      });
      manifestTree = mRes.stdout ?? "";
      fs.writeFileSync(path.join(outputDir, "AndroidManifest.xmltree.txt"), manifestTree, "utf-8");

      const badgingRes = spawnSync(aapt2, ["dump", "badging", outApk], { encoding: "utf-8" });
      badging = badgingRes.stdout ?? "";
      fs.writeFileSync(path.join(outputDir, "apk-badging.txt"), badging, "utf-8");
    }

    const jarExe = path.join(javaHome, "bin", process.platform === "win32" ? "jar.exe" : "jar");
    let apkEntries = "";
    if (fs.existsSync(jarExe)) {
      const listRes = spawnSync(jarExe, ["tf", outApk], { encoding: "utf-8" });
      apkEntries = listRes.stdout ?? "";
    }

    const dexInfo = inspectBuiltApkDexSymbols(outApk);
    const expectedAbi = abiArg && abiArg !== "all" ? abiArg : "arm64-v8a";
    const expectedLibEntry = `lib/${expectedAbi}/libexpo-sqlite.so`;
    const expectedCryptoLibEntry = `lib/${expectedAbi}/libcrypto.so`;

    const apkChecks = {
      badging_package_com_travelpartner_mobile: badging.includes(
        "package: name='com.travelpartner.mobile'"
      ),
      manifest_allow_backup_false: manifestTree.includes("allowBackup(0x01010280)=false"),
      manifest_data_extraction_rules: manifestTree.includes("dataExtractionRules"),
      manifest_full_backup_content: manifestTree.includes("fullBackupContent"),
      manifest_network_security_config: manifestTree.includes("networkSecurityConfig"),
      manifest_debuggable_true: manifestTree.includes("debuggable(0x0101000f)=true"),
      manifest_no_global_uses_cleartext: !manifestTree.includes("usesCleartextTraffic"),
      manifest_travelpartner_scheme: manifestTree.includes('"travelpartner"'),
      has_tp_backup_rules_xml: apkEntries.includes("res/xml/tp_backup_rules.xml"),
      has_tp_data_extraction_rules_xml: apkEntries.includes("res/xml/tp_data_extraction_rules.xml"),
      has_tp_network_security_config_xml: apkEntries.includes(
        "res/xml/tp_network_security_config.xml"
      ),
      has_native_expo_sqlite_so: apkEntries.includes(expectedLibEntry),
      has_native_sqlcipher_libcrypto_so: apkEntries.includes(expectedCryptoLibEntry),
      has_embedded_js_bundle: apkEntries.includes("assets/index.android.bundle"),
      dex_has_travel_partner_crypto_module: Boolean(dexInfo.symbols?.TravelPartnerCryptoModule),
      dex_has_travel_partner_crypto_package: Boolean(dexInfo.symbols?.TravelPartnerCryptoPackage),
      dex_has_expo_secure_store_module: Boolean(dexInfo.symbols?.ExpoSecureStoreModule),
      dex_has_expo_sqlite_module: Boolean(dexInfo.symbols?.ExpoSQLiteModule),
      dex_no_spike_closure_crypto: !dexInfo.symbols?.ClosureCryptoModule,
    };

    const summary = {
      started_at_utc: startedAt,
      finished_at_utc: new Date().toISOString(),
      ...gitState,
      locked_sdk_manifest_sha256: sdkGuards.manifest_sha256,
      native_toolchain: toolchain,
      native_dependency_receipt_sha256: sha256File(path.join(outputDir, "gradle-native-resolution.json")),
      compiled_sdk_guard_receipt_sha256: sha256File(path.join(outputDir, "compiled-sdk-guards.json")),
      build_mode: standaloneOffline ? "standalone_offline_debug_apk" : "standard_dev_debug_apk",
      environment,
      abi_filter: abiArg,
      sdk_dir: sdkDir,
      java_home: javaHome,
      aapt2_path: aapt2,
      apk_path: outApk,
      apk_bytes: apkBytes,
      apk_sha256: apkSha256,
      dex_count: dexInfo.dex_count,
      prebuild_checks: prebuildChecks,
      apk_checks: apkChecks,
    };

    const summaryFilename = standaloneOffline
      ? "build-summary-standalone-offline.json"
      : "build-summary.json";
    fs.writeFileSync(
      path.join(outputDir, summaryFilename),
      JSON.stringify(summary, null, 2),
      "utf-8"
    );
    console.log("\n=== PRODUCTION R1 ANDROID APK BUILD SUMMARY ===");
    console.log(JSON.stringify(summary, null, 2));

    const requiredApkKeys = [
      "badging_package_com_travelpartner_mobile",
      "manifest_allow_backup_false",
      "manifest_data_extraction_rules",
      "manifest_full_backup_content",
      "manifest_network_security_config",
      "manifest_debuggable_true",
      "manifest_no_global_uses_cleartext",
      "manifest_travelpartner_scheme",
      "has_tp_backup_rules_xml",
      "has_tp_data_extraction_rules_xml",
      "has_tp_network_security_config_xml",
      "has_native_expo_sqlite_so",
      "has_native_sqlcipher_libcrypto_so",
      "dex_has_travel_partner_crypto_module",
      "dex_has_travel_partner_crypto_package",
      "dex_has_expo_secure_store_module",
      "dex_has_expo_sqlite_module",
      "dex_no_spike_closure_crypto",
      ...(standaloneOffline ? ["has_embedded_js_bundle"] : []),
    ];
    const failedApkChecks = requiredApkKeys.filter((k) => !apkChecks[k]);
    if (failedApkChecks.length > 0) {
      throw new Error(`Built production APK failed assertions: ${failedApkChecks.join(", ")}`);
    }
  } finally {
    // Restore package.json if `expo prebuild` rewrote its android/ios scripts.
    try {
      const currentPackageJson = fs.readFileSync(packageJsonPath);
      if (!currentPackageJson.equals(originalPackageJson)) {
        fs.writeFileSync(packageJsonPath, originalPackageJson);
      }
    } catch (restoreErr) {
      console.warn(`Warning: could not restore package.json: ${restoreErr.message}`);
    }
    if (managedAndroidDir && !keepAndroid && fs.existsSync(ANDROID_DIR)) {
      try {
        fs.rmSync(ANDROID_DIR, { recursive: true, force: true, maxRetries: 6, retryDelay: 500 });
      } catch (cleanupErr) {
        console.warn(`Warning: partial cleanup of ${ANDROID_DIR}: ${cleanupErr.message}`);
      }
    }
  }
}

const isDirectEntry =
  typeof process.argv[1] === "string" && path.resolve(process.argv[1]) === __filename;
if (isDirectEntry) {
  main();
}
