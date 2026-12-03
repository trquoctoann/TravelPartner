/**
 * Isolated ARCH-01 physical Android host preflight probe CLI.
 *
 * Usage:
 *   node apps/mobile/tests/spike_arch_sync_01/check-android-device-prereqs.mjs [--strict]
 *
 * Zero third-party dependencies; strictly excluded from the production mobile bundle.
 * Never marks native physical-device checks passed via host tests or Metro bundle export.
 */

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const MOBILE_ROOT = path.resolve(__dirname, "../..");
const REPO_ROOT = path.resolve(MOBILE_ROOT, "../..");
const IS_WIN = process.platform === "win32";
const EMULATOR_MARKERS = ["sdk_gphone", "generic_x86", "ranchu", "goldfish", "vbox86", "genymotion"];

function runCmd(cmd, args, opts = {}) {
  const result = spawnSync(cmd, args, {
    encoding: "utf-8",
    timeout: opts.timeout ?? 10000,
    cwd: opts.cwd ?? REPO_ROOT,
    env: { ...process.env, EXPO_NO_TELEMETRY: "1", ...(opts.env ?? {}) },
  });
  return {
    ok: !result.error && result.status === 0,
    status: result.status,
    stdout: (result.stdout ?? "").trim(),
    stderr: (result.stderr ?? "").trim(),
    error: result.error ? result.error.message : null,
  };
}

function findExecutable(name) {
  const probe = IS_WIN ? runCmd("where.exe", [name]) : runCmd("which", [name]);
  if (!probe.ok || !probe.stdout) {
    return null;
  }
  const firstLine = probe.stdout.split(/\r?\n/)[0]?.trim() ?? "";
  return firstLine || null;
}

function parseJavaMajor(output) {
  const match = /version\s+"(\d+)(?:\.(\d+))?/i.exec(output);
  if (!match) {
    return null;
  }
  const first = Number.parseInt(match[1] ?? "", 10);
  if (!Number.isFinite(first) || first <= 0) {
    return null;
  }
  if (first === 1) {
    const legacy = Number.parseInt(match[2] ?? "", 10);
    return Number.isFinite(legacy) ? legacy : null;
  }
  return first;
}

function locateAndroidSdk() {
  const candidates = [
    process.env.ANDROID_HOME,
    process.env.ANDROID_SDK_ROOT,
    IS_WIN ? path.join(process.env.LOCALAPPDATA ?? "", "Android", "Sdk") : null,
    IS_WIN ? "C:\\Android\\Sdk" : null,
    IS_WIN ? "D:\\Android\\Sdk" : null,
    !IS_WIN ? path.join(os.homedir(), "Android", "Sdk") : null,
    !IS_WIN ? path.join(os.homedir(), "Library", "Android", "sdk") : null,
    !IS_WIN ? "/usr/local/lib/android/sdk" : null,
  ].filter((p) => typeof p === "string" && p.length > 0);

  for (const dir of candidates) {
    try {
      if (fs.existsSync(dir) && fs.statSync(dir).isDirectory()) {
        return dir;
      }
    } catch {
      // Ignore unreadable external paths inside sandboxes.
    }
  }
  return null;
}

function existsSafe(targetPath) {
  try {
    return typeof targetPath === "string" && targetPath.length > 0 && fs.existsSync(targetPath);
  } catch {
    return false;
  }
}

function listDirSafe(dirPath) {
  try {
    if (!fs.existsSync(dirPath)) {
      return [];
    }
    return fs.readdirSync(dirPath);
  } catch {
    return [];
  }
}

function detectTransport(serial, extraTokens) {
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

function parseAdbDevices(raw) {
  const devices = [];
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
    const state = isNoPermissions ? "no_permissions" : stateRaw;
    let product = null;
    let model = null;
    let device = null;
    let transportId = null;
    const extraTokens = tokens.slice(isNoPermissions ? 3 : 2);
    for (const token of extraTokens) {
      const idx = token.indexOf(":");
      if (idx <= 0) {
        continue;
      }
      const key = token.slice(0, idx);
      const val = token.slice(idx + 1);
      if (key === "product") product = val;
      if (key === "model") model = val;
      if (key === "device") device = val;
      if (key === "transport_id") transportId = val;
    }
    const combined = `${product ?? ""} ${model ?? ""} ${device ?? ""}`.toLowerCase();
    const isEmulator =
      serial.toLowerCase().startsWith("emulator-") ||
      EMULATOR_MARKERS.some((m) => combined.includes(m));
    const transport = detectTransport(serial, extraTokens);
    devices.push({
      serial,
      state,
      transport,
      is_emulator: isEmulator,
      product,
      model,
      device,
      transport_id: transportId,
    });
  }
  return devices;
}

function probeDeviceProps(adbPath, serial) {
  const propKeys = [
    "ro.product.manufacturer",
    "ro.product.model",
    "ro.product.marketname",
    "ro.product.device",
    "ro.build.version.release",
    "ro.build.version.sdk",
    "ro.build.version.incremental",
    "ro.build.display.id",
    "ro.miui.ui.version.name",
    "ro.build.fingerprint",
    "ro.product.cpu.abi",
  ];
  const props = {};
  for (const key of propKeys) {
    const res = runCmd(adbPath, ["-s", serial, "shell", "getprop", key]);
    props[key] = res.ok && res.stdout ? res.stdout : null;
  }
  return props;
}

function main() {
  const strict = process.argv.includes("--strict");

  // 1. Java / JDK check
  const javaPath = findExecutable("java");
  const javaVersionRes = javaPath ? runCmd(javaPath, ["-version"]) : null;
  const javaVersionText = javaVersionRes
    ? [javaVersionRes.stdout, javaVersionRes.stderr].filter(Boolean).join("\n")
    : "";
  const javaMajor = javaVersionText ? parseJavaMajor(javaVersionText) : null;

  // 2. Android SDK / adb / sdkmanager / gradle / eas / docker
  const sdkDir = locateAndroidSdk();
  const platforms = sdkDir ? listDirSafe(path.join(sdkDir, "platforms")) : [];
  const buildTools = sdkDir ? listDirSafe(path.join(sdkDir, "build-tools")) : [];
  const hasPlatformApi35 = platforms.includes("android-35");
  const hasBuildTools35 = buildTools.some((entry) => entry.startsWith("35."));

  const sdkAdbCandidate = sdkDir
    ? path.join(sdkDir, "platform-tools", IS_WIN ? "adb.exe" : "adb")
    : null;
  const adbPath =
    findExecutable("adb") ?? (existsSafe(sdkAdbCandidate) ? sdkAdbCandidate : null);
  const sdkManagerCandidate = sdkDir
    ? path.join(sdkDir, "cmdline-tools", "latest", "bin", IS_WIN ? "sdkmanager.bat" : "sdkmanager")
    : null;
  const sdkmanagerPath =
    findExecutable("sdkmanager") ?? (existsSafe(sdkManagerCandidate) ? sdkManagerCandidate : null);
  const gradlePath = findExecutable("gradle");
  const easPath = findExecutable("eas");
  const dockerPath = findExecutable("docker");

  // 3. Mobile Expo config & package audit
  const appJson = JSON.parse(fs.readFileSync(path.join(MOBILE_ROOT, "app.json"), "utf-8"));
  const pkgJson = JSON.parse(fs.readFileSync(path.join(MOBILE_ROOT, "package.json"), "utf-8"));
  const allDeps = { ...(pkgJson.dependencies ?? {}), ...(pkgJson.devDependencies ?? {}) };
  const expoCliPath = path.join(MOBILE_ROOT, "node_modules", "expo", "bin", "cli");
  const expoVersionRes = existsSafe(expoCliPath)
    ? runCmd(process.execPath, [expoCliPath, "--version"], { cwd: MOBILE_ROOT })
    : null;
  const androidPackage = appJson?.expo?.android?.package ?? null;
  const plugins = Array.isArray(appJson?.expo?.plugins) ? appJson.expo.plugins : [];
  const hasPlugin = (name) =>
    plugins.some((entry) => entry === name || (Array.isArray(entry) && entry[0] === name));
  const hasEasJson = existsSafe(path.join(MOBILE_ROOT, "eas.json"));
  const hasAndroidNativeDir = existsSafe(path.join(MOBILE_ROOT, "android"));
  const hasExpoDevClient = typeof allDeps["expo-dev-client"] === "string";
  const expoConfigValid =
    androidPackage === "com.travelpartner.mobile" &&
    hasPlugin("expo-sqlite") &&
    hasPlugin("expo-secure-store");

  // 4. Physical Android device probe
  let adbDevices = [];
  let adbRaw = null;
  if (adbPath) {
    const adbRes = runCmd(adbPath, ["devices", "-l"]);
    adbRaw = adbRes.ok ? adbRes.stdout : adbRes.stderr || adbRes.error;
    if (adbRes.ok) {
      adbDevices = parseAdbDevices(adbRes.stdout);
    }
  }

  const authorizedPhysical = adbDevices
    .filter((d) => d.state === "device" && !d.is_emulator)
    .map((d) => ({
      ...d,
      properties: adbPath ? probeDeviceProps(adbPath, d.serial) : {},
    }));
  const emulators = adbDevices.filter((d) => d.is_emulator);
  const unauthorized = adbDevices.filter(
    (d) => (d.state === "unauthorized" || d.state === "no_permissions") && !d.is_emulator
  );
  const offline = adbDevices.filter((d) => d.state === "offline" && !d.is_emulator);

  const jdkReady = javaMajor !== null && javaMajor >= 17;
  const sdkReady = sdkDir !== null && hasPlatformApi35 && hasBuildTools35;
  const localBuildReady = jdkReady && sdkReady;
  const easBuildReady = easPath !== null && hasEasJson && hasExpoDevClient;
  const blockingCodes = [];

  if (!expoConfigValid) blockingCodes.push("EXPO_CONFIG_INVALID");
  if (!localBuildReady && !easBuildReady) {
    if (!jdkReady) blockingCodes.push("JDK_17_REQUIRED");
    if (!sdkDir) {
      blockingCodes.push("ANDROID_SDK_MISSING");
    } else {
      if (!hasPlatformApi35) blockingCodes.push("ANDROID_PLATFORM_35_MISSING");
      if (!hasBuildTools35) blockingCodes.push("ANDROID_BUILD_TOOLS_35_MISSING");
    }
  }
  if (!adbPath) blockingCodes.push("ADB_MISSING");
  if (authorizedPhysical.length === 0) {
    if (unauthorized.length > 0) blockingCodes.push("DEVICE_UNAUTHORIZED");
    if (offline.length > 0) blockingCodes.push("DEVICE_OFFLINE");
    if (emulators.length > 0) blockingCodes.push("EMULATOR_ONLY_NOT_ACCEPTED");
    blockingCodes.push("NO_PHYSICAL_ANDROID_DEVICE");
  }

  const overallStatus =
    blockingCodes.length === 0 ? "READY_FOR_PHYSICAL_DEVICE" : "BLOCKED_ON_PREREQUISITES";

  const report = {
    timestamp_utc: new Date().toISOString(),
    host_platform: process.platform,
    overall_status: overallStatus,
    blocking_codes: blockingCodes,
    toolchain: {
      java_home: process.env.JAVA_HOME ?? null,
      java_path: javaPath,
      java_major_version: javaMajor,
      android_home: process.env.ANDROID_HOME ?? null,
      android_sdk_root: process.env.ANDROID_SDK_ROOT ?? null,
      detected_sdk_dir: sdkDir,
      sdk_platforms: platforms,
      sdk_build_tools: buildTools,
      has_platform_api_35: hasPlatformApi35,
      has_build_tools_35: hasBuildTools35,
      adb_path: adbPath,
      sdkmanager_path: sdkmanagerPath,
      gradle_path: gradlePath,
      eas_path: easPath,
      docker_path: dockerPath,
    },
    mobile_config: {
      expo_cli_version: expoVersionRes?.ok ? expoVersionRes.stdout : null,
      expo_config_valid: expoConfigValid,
      android_package: androidPackage,
      new_arch_enabled: Boolean(appJson?.expo?.newArchEnabled),
      plugins: appJson?.expo?.plugins ?? [],
      has_android_native_dir: hasAndroidNativeDir,
      has_eas_json: hasEasJson,
      has_expo_dev_client: hasExpoDevClient,
      local_build_ready: localBuildReady,
      eas_build_ready: easBuildReady,
    },
    devices: {
      adb_raw: adbRaw,
      authorized_physical_devices: authorizedPhysical,
      emulator_devices: emulators,
      unauthorized_devices: unauthorized,
      offline_devices: offline,
    },
  };

  console.log(JSON.stringify(report, null, 2));
  if (strict && overallStatus !== "READY_FOR_PHYSICAL_DEVICE") {
    process.exitCode = 2;
  }
}

main();
