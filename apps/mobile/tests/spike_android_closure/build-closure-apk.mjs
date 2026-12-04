/**
 * Isolated Embedded-JS Debuggable Closure APK Builder (`ARCH-01` + `OFFSEC-01` + `DOC-00`).
 *
 * Builds `com.travelpartner.mobile` (`app-debug.apk`) with:
 * - `android:debuggable="true"` (so `adb shell run-as com.travelpartner.mobile` works)
 * - Embedded JavaScript bundle (`debuggableVariants = []`, `assets/index.android.bundle`) so the
 *   app cold-starts cleanly with Wi-Fi OFF, Airplane Mode ON, Wireless ADB disconnected, and zero
 *   Metro bundler
 * - Native SQLCipher (`expo.sqlite.useSQLCipher=true`), Android KeyInfo hardware-keystore probe
 *   (`ClosureCryptoModule.kt`), `android:allowBackup="false"`, `tp_backup_rules.xml`,
 *   `tp_data_extraction_rules.xml`, debug-only loopback `networkSecurityConfig`, zero global
 *   `usesCleartextTraffic="true"`, and `FLAG_SECURE`
 * - Zero permanent changes to `apps/mobile/app.json`, `apps/mobile/package.json`,
 *   `apps/mobile/src/`, `apps/mobile/app/`, or the production Android JS bundle.
 *
 * Usage:
 *   node apps/mobile/tests/spike_android_closure/build-closure-apk.mjs [--abi=arm64-v8a] [--keep-android]
 */

import { spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const MOBILE_ROOT = path.resolve(__dirname, "../..");
const REPO_ROOT = path.resolve(MOBILE_ROOT, "../..");
const TEMP_APP_CONFIG = path.join(MOBILE_ROOT, "app.config.js");
const MOBILE_PKG_JSON = path.join(MOBILE_ROOT, "package.json");
const ANDROID_DIR = path.join(MOBILE_ROOT, "android");
const OUTPUT_DIR = path.join(REPO_ROOT, ".local", "closure-apk");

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
  throw new Error("Android SDK not found (set ANDROID_HOME or install into D:\\Android\\Sdk).");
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

function sha256File(filePath) {
  const hash = crypto.createHash("sha256");
  hash.update(fs.readFileSync(filePath));
  return hash.digest("hex");
}

function assertPrebuildApplied() {
  const gradleProps = fs.readFileSync(path.join(ANDROID_DIR, "gradle.properties"), "utf-8");
  const mainManifest = fs.readFileSync(
    path.join(ANDROID_DIR, "app", "src", "main", "AndroidManifest.xml"),
    "utf-8"
  );
  const appBuildGradle = fs.readFileSync(path.join(ANDROID_DIR, "app", "build.gradle"), "utf-8");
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

  const checks = [
    ["expo.sqlite.useSQLCipher=true", gradleProps.includes("expo.sqlite.useSQLCipher=true")],
    ['android:allowBackup="false"', mainManifest.includes('android:allowBackup="false"')],
    ['@xml/tp_backup_rules', mainManifest.includes("@xml/tp_backup_rules")],
    ['@xml/tp_data_extraction_rules', mainManifest.includes("@xml/tp_data_extraction_rules")],
    [
      '@xml/tp_debug_network_security_config',
      mainManifest.includes("@xml/tp_debug_network_security_config"),
    ],
    ["debuggableVariants = []", appBuildGradle.includes("debuggableVariants = []")],
    ["closureAppEntry.ts", appBuildGradle.includes("closureAppEntry.ts")],
    ["FLAG_SECURE in MainActivity.kt", mainActivity.includes("FLAG_SECURE")],
    [
      "DisplayMetricsHolder refresh in MainActivity.kt",
      mainActivity.includes("DisplayMetricsHolder.initDisplayMetrics(this)"),
    ],
    [
      "ReactHost fontScale cache invalidation in MainActivity.kt",
      mainActivity.includes("reloadReactHostForFontScaleChange()"),
    ],
    ["ClosureCryptoPackage in MainApplication.kt", mainApp.includes("ClosureCryptoPackage()")],
    [
      "getUseDeveloperSupport() = false in MainApplication.kt",
      mainApp.includes("override fun getUseDeveloperSupport(): Boolean = false"),
    ],
    ["ClosureCryptoModule.kt exists", fs.existsSync(path.join(pkgDir, "ClosureCryptoModule.kt"))],
  ];
  const failures = checks.filter(([, ok]) => !ok).map(([name]) => name);
  if (failures.length > 0) {
    throw new Error(`Prebuild verification failed: missing ${failures.join(", ")}`);
  }
  console.log("Prebuild verification PASSED (SQLCipher, backup exclusion, FLAG_SECURE, embedded JS, ClosureCryptoModule).");
}

function main() {
  const abiArg = process.argv.find((a) => a.startsWith("--abi="))?.split("=")[1] ?? "arm64-v8a";
  const keepAndroid = process.argv.includes("--keep-android");
  const sdkDir = locateAndroidSdk();
  const javaHome = process.env.JAVA_HOME || "C:\\Program Files\\Java\\jdk-17";
  const buildEnv = {
    ...process.env,
    ANDROID_HOME: sdkDir,
    ANDROID_SDK_ROOT: sdkDir,
    JAVA_HOME: javaHome,
    NODE_ENV: "production",
    EXPO_NO_TELEMETRY: "1",
    EXPO_PUBLIC_ENVIRONMENT: "local",
    EXPO_PUBLIC_API_BASE_URL: "http://127.0.0.1:8000",
    PATH: `${path.join(javaHome, "bin")}${path.delimiter}${path.join(sdkDir, "platform-tools")}${path.delimiter}${process.env.PATH ?? ""}`,
  };

  if (fs.existsSync(TEMP_APP_CONFIG)) {
    throw new Error(`Refusing to overwrite existing ${TEMP_APP_CONFIG}`);
  }

  const originalPkgJsonRaw = fs.readFileSync(MOBILE_PKG_JSON, "utf-8");

  // Register `withAndroidClosureSecurity.cjs` as the LAST plugin so it runs AFTER
  // `expo-secure-store` and supersedes its default backup rules cleanly.
  const tempConfigSource = `"use strict";
const base = require("./app.json").expo;

module.exports = () => ({
  ...base,
  plugins: [
    ...(base.plugins || []),
    [
      "./tests/spike_android_closure/withAndroidClosureSecurity.cjs",
      {
        allowDebugLoopbackCleartext: true,
        embedClosureApp: true,
        abiFilter: ${JSON.stringify(abiArg)},
      },
    ],
  ],
});
`;

  try {
    fs.writeFileSync(TEMP_APP_CONFIG, tempConfigSource, "utf-8");

    const expoCli = path.join(MOBILE_ROOT, "node_modules", "expo", "bin", "cli");
    runOrThrow(
      process.execPath,
      [expoCli, "prebuild", "--platform", "android", "--clean", "--no-install"],
      {
        cwd: MOBILE_ROOT,
        env: buildEnv,
      }
    );

    assertPrebuildApplied();

    const gradlew = process.platform === "win32" ? "gradlew.bat" : "./gradlew";
    runOrThrow(gradlew, [":app:assembleDebug", "--no-daemon"], {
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

    fs.mkdirSync(OUTPUT_DIR, { recursive: true });
    const outApk = path.join(OUTPUT_DIR, "app-debug.apk");
    fs.copyFileSync(builtApk, outApk);
    const apkSha256 = sha256File(outApk);
    const apkBytes = fs.statSync(outApk).size;

    const aapt2 = path.join(
      sdkDir,
      "build-tools",
      "35.0.0",
      process.platform === "win32" ? "aapt2.exe" : "aapt2"
    );
    let manifestTree = "";
    let apkEntries = "";
    if (fs.existsSync(aapt2)) {
      const mRes = spawnSync(aapt2, ["dump", "xmltree", outApk, "--file", "AndroidManifest.xml"], {
        encoding: "utf-8",
      });
      manifestTree = mRes.stdout ?? "";
      fs.writeFileSync(path.join(OUTPUT_DIR, "AndroidManifest.xmltree.txt"), manifestTree, "utf-8");

      const badgingRes = spawnSync(aapt2, ["dump", "badging", outApk], { encoding: "utf-8" });
      fs.writeFileSync(path.join(OUTPUT_DIR, "apk-badging.txt"), badgingRes.stdout ?? "", "utf-8");
    }

    const jarExe = path.join(javaHome, "bin", process.platform === "win32" ? "jar.exe" : "jar");
    if (fs.existsSync(jarExe)) {
      const listRes = spawnSync(jarExe, ["tf", outApk], { encoding: "utf-8" });
      apkEntries = listRes.stdout ?? "";
    }

    const summary = {
      built_at_utc: new Date().toISOString(),
      apk_path: outApk,
      apk_bytes: apkBytes,
      apk_sha256: apkSha256,
      abi_filter: abiArg,
      sdk_dir: sdkDir,
      java_home: javaHome,
      has_embedded_js_bundle: apkEntries.includes("assets/index.android.bundle"),
      has_native_expo_sqlite_arm64: apkEntries.includes("lib/arm64-v8a/libexpo-sqlite.so"),
      has_tp_backup_rules: apkEntries.includes("res/xml/tp_backup_rules.xml"),
      has_tp_data_extraction_rules: apkEntries.includes("res/xml/tp_data_extraction_rules.xml"),
      has_tp_debug_net_config: apkEntries.includes("res/xml/tp_debug_network_security_config.xml"),
      manifest_has_allow_backup_false: manifestTree.includes("allowBackup(0x01010280)=false"),
      manifest_has_data_extraction_rules: manifestTree.includes("dataExtractionRules"),
      manifest_has_full_backup_content: manifestTree.includes("fullBackupContent"),
      manifest_has_network_security_config: manifestTree.includes("networkSecurityConfig"),
      manifest_has_debuggable_true: manifestTree.includes("debuggable(0x0101000f)=true"),
      manifest_has_global_uses_cleartext: manifestTree.includes("usesCleartextTraffic"),
    };
    fs.writeFileSync(
      path.join(OUTPUT_DIR, "build-summary.json"),
      JSON.stringify(summary, null, 2),
      "utf-8"
    );
    console.log("\n=== ISOLATED CLOSURE APK BUILD SUMMARY ===");
    console.log(JSON.stringify(summary, null, 2));

    if (
      !summary.has_embedded_js_bundle ||
      !summary.has_native_expo_sqlite_arm64 ||
      !summary.manifest_has_allow_backup_false ||
      !summary.manifest_has_data_extraction_rules ||
      !summary.manifest_has_debuggable_true ||
      summary.manifest_has_global_uses_cleartext
    ) {
      throw new Error("Built APK failed security or embedded-JS manifest assertions.");
    }
  } finally {
    fs.writeFileSync(MOBILE_PKG_JSON, originalPkgJsonRaw, "utf-8");
    if (fs.existsSync(TEMP_APP_CONFIG)) {
      fs.rmSync(TEMP_APP_CONFIG, { force: true });
    }
    if (!keepAndroid && fs.existsSync(ANDROID_DIR)) {
      try {
        fs.rmSync(ANDROID_DIR, { recursive: true, force: true, maxRetries: 6, retryDelay: 500 });
      } catch (cleanupErr) {
        console.warn(`Warning: partial cleanup of ${ANDROID_DIR}: ${cleanupErr.message}`);
      }
    }
  }
}

main();
