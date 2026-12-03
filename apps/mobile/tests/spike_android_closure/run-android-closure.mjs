/**
 * Isolated Physical Android Closure Runner (`ARCH-01` + `OFFSEC-01` + `DOC-00`).
 *
 * Usage:
 *   node apps/mobile/tests/spike_android_closure/run-android-closure.mjs [--strict] [--json] [--transport=wireless|usb]
 *
 * Supports Android 11+ TLS Wireless Debugging (`WIRELESS_ADB`, default for USB-restricted hosts)
 * and USB ADB without polluting production `apps/mobile/app.json`, `apps/mobile/src/`,
 * `apps/mobile/app/`, or the production Android Metro/Hermes JS bundle.
 * Exits with code 2 under `--strict` whenever JDK 17+, Android SDK (API 35 / Build-Tools 35),
 * `adb`, or an authorized physical (non-emulator) Android device is missing.
 */

import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const MOBILE_ROOT = path.resolve(__dirname, "../..");
const REPO_ROOT = path.resolve(MOBILE_ROOT, "../..");
const PREFLIGHT_CLI = path.join(
  MOBILE_ROOT,
  "tests",
  "spike_arch_sync_01",
  "check-android-device-prereqs.mjs"
);
const SECURITY_PLUGIN = path.join(__dirname, "withAndroidClosureSecurity.cjs");

function runPreflight() {
  const result = spawnSync(process.execPath, [PREFLIGHT_CLI, "--json"], {
    cwd: REPO_ROOT,
    encoding: "utf-8",
    timeout: 15000,
    env: { ...process.env, EXPO_NO_TELEMETRY: "1" },
  });
  const raw = (result.stdout ?? "").trim();
  if (!raw) {
    throw new Error(`Preflight CLI produced no output: ${result.stderr ?? ""}`);
  }
  return JSON.parse(raw);
}

function buildExecutionPlan(serial, transport) {
  const s = serial ?? "<SELECTED_SERIAL>";
  const isWireless = transport === "WIRELESS_ADB";
  return {
    transport,
    local_build_path: isWireless ? "LOCAL_WIRELESS_ADB_EMBEDDED_JS_APK" : "LOCAL_USB_ANDROID_GRADLE",
    isolated_security_plugin: path.relative(REPO_ROOT, SECURITY_PLUGIN).replace(/\\/g, "/"),
    unified_backend_server:
      "backend/tests/integration/spike_android_closure/closure_server_runner.py",
    steps: [
      ...(isWireless
        ? [
            {
              id: "0_wireless_adb_pair_and_connect",
              description:
                "Pair and connect physical Android 11+ device over TLS Wireless Debugging (pairing port and connection port are separate values; select actual authorized serial from adb devices -l)",
              commands: [
                "adb pair <DEVICE_IP>:<PAIRING_PORT>",
                "adb connect <DEVICE_IP>:<CONNECT_PORT>",
                "adb devices -l",
              ],
            },
          ]
        : []),
      {
        id: "1_backend_start",
        description: "Start isolated PostgreSQL 17 test DB and unified ARCH-01 + DOC-00 closure server",
        commands: [
          "docker compose -f docker-compose.yml up -d --wait postgres",
          "uv --project backend run python backend/scripts/bootstrap_test_db.py",
          "uv --project backend run python backend/tests/integration/spike_android_closure/closure_server_runner.py --port 8000 --ready-file .local/android-closure-ready.json",
        ],
      },
      {
        id: "2_isolated_embedded_js_apk_build_and_install",
        description:
          "Build isolated debuggable internal APK with embedded JavaScript (no Metro required for offline cold-start), SQLCipher, allowBackup=false, data_extraction_rules.xml, debug-only loopback networkSecurityConfig, KeyInfo hardware-keystore probe, and FLAG_SECURE; install wirelessly via adb -s",
        commands: [
          "node apps/mobile/tests/spike_android_closure/build-closure-apk.mjs",
          `adb -s ${s} install -r .local/closure-apk/app-debug.apk`,
          `adb -s ${s} reverse tcp:8000 tcp:8000`,
        ],
      },
      {
        id: "3a_arch01_mode_a_api_isolation",
        description:
          "Mode A (API isolation with Wireless ADB connected): keep Wi-Fi/wireless ADB active, remove tcp:8000 forwarding, verify adb reverse --list omits tcp:8000, confirm API failure and client-request-count delta == 0, create Trip offline, force-stop & cold restart",
        commands: [
          `adb -s ${s} reverse --remove tcp:8000`,
          `adb -s ${s} reverse --list`,
          `adb -s ${s} shell am force-stop com.travelpartner.mobile`,
        ],
      },
      {
        id: "3b_arch01_mode_b_genuine_airplane_offline",
        description:
          "Mode B (genuine offline device operation): enable Airplane Mode / Wi-Fi OFF (wireless ADB disconnects), create Trip offline and cold-relaunch using embedded JS, restore Wi-Fi, reconnect wireless ADB, restore tcp:8000 forwarding, sync to PostgreSQL 17 RLS, then repeat Airplane Mode cold-relaunch offline read",
        commands: [
          "adb connect <DEVICE_IP>:<CONNECT_PORT>",
          `adb -s ${s} reverse tcp:8000 tcp:8000`,
        ],
      },
      {
        id: "4_online_sync_and_doc00",
        description:
          "With tcp:8000 forwarding restored, sync offline Trips to PostgreSQL 17 RLS and run DOC-00 private upload, cross-account IDOR 403, short-lived X-Vault-Grant download, encrypted .enc cache, immediate revocation 403, and local cache cleanup",
        commands: [`adb -s ${s} reverse tcp:8000 tcp:8000`],
      },
      {
        id: "5_hardware_security_audit",
        description:
          "Verify Android KeyInfo hardware security level (StrongBox/TEE) across force-stop, SQLCipher cipher_version + binary header != 'SQLite format 3' + zero plaintext secrets in .db/.db-wal, encrypted .enc blobs, multi-account & interrupted-wipe recovery, built APK manifest backup exclusion, FLAG_SECURE app-switcher privacy, and zero secrets in app-scoped adb logcat",
        commands: [
          `adb -s ${s} shell "run-as com.travelpartner.mobile head -c 16 files/SQLite/tp_acct_*.db | od -An -tx1"`,
          `adb -s ${s} logcat -d | Select-String -Pattern "eyJ|Bearer |SYNTH-PASSPORT|SYNTH-PNR|X-Amz-Signature|passport.pdf"`,
        ],
      },
    ],
  };
}

function main() {
  const strict = process.argv.includes("--strict");
  const transportArg = process.argv.find((a) => a.startsWith("--transport="))?.split("=")[1];
  const preflight = runPreflight();
  const selectedDevice = preflight.devices?.authorized_physical_devices?.[0] ?? null;
  const serial = selectedDevice?.serial ?? null;
  const transport =
    transportArg === "usb"
      ? "USB_ADB"
      : transportArg === "wireless"
        ? "WIRELESS_ADB"
        : selectedDevice?.transport === "USB_ADB"
          ? "USB_ADB"
          : "WIRELESS_ADB";
  const blocked = preflight.overall_status !== "READY_FOR_PHYSICAL_DEVICE";

  const report = {
    timestamp_utc: new Date().toISOString(),
    closure_scope: ["ARCH-01", "OFFSEC-01", "DOC-00"],
    transport,
    build_path:
      transport === "WIRELESS_ADB" ? "LOCAL_ANDROID_WIRELESS_ADB" : "LOCAL_ANDROID_USB",
    execution_status: blocked ? "BLOCKED_ON_PREREQUISITES" : "READY_TO_EXECUTE",
    blocking_codes: preflight.blocking_codes,
    preflight,
    execution_plan: buildExecutionPlan(serial, transport),
    blocked_criteria: blocked
      ? [
          "AC-AD-01",
          "AC-AD-02",
          "AC-AD-03",
          "AC-AD-04",
          "AC-AD-05",
          "AC-AD-06",
          "AC-AD-07",
          "AC-AD-08",
          "AC-HD-01",
          "AC-HD-02",
          "AC-HD-03",
          "AC-HD-04",
          "AC-HD-05",
          "AC-HD-06",
          "AC-HD-07",
          "AC-HD-08",
        ]
      : [],
  };

  console.log(JSON.stringify(report, null, 2));
  if (strict && blocked) {
    process.exitCode = 2;
  }
}

main();
