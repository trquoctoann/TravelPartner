/**
 * Isolated Physical Android Closure Runner (`ARCH-01` + `OFFSEC-01` + `DOC-00`).
 *
 * Usage:
 *   node apps/mobile/tests/spike_android_closure/run-android-closure.mjs [--strict] [--json]
 *
 * Enforces the local Android USB build path without polluting production `apps/mobile/app.json`,
 * `apps/mobile/src/`, `apps/mobile/app/`, or the production Android Metro/Hermes JS bundle.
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

function buildExecutionPlan(serial) {
  const s = serial ?? "<SERIAL>";
  return {
    local_build_path: "LOCAL_USB_ANDROID_GRADLE",
    isolated_security_plugin: path.relative(REPO_ROOT, SECURITY_PLUGIN).replace(/\\/g, "/"),
    unified_backend_server:
      "backend/tests/integration/spike_android_closure/closure_server_runner.py",
    steps: [
      {
        id: "1_backend_start",
        description: "Start isolated PostgreSQL 17 test DB and unified ARCH-01 + DOC-00 closure server",
        commands: [
          "docker compose -f infra/docker-compose.yml up -d --wait postgres",
          "uv --project backend run python backend/scripts/bootstrap_test_db.py",
          "uv --project backend run python backend/tests/integration/spike_android_closure/closure_server_runner.py --port 8000 --ready-file .local/android-closure-ready.json",
        ],
      },
      {
        id: "2_isolated_native_build",
        description:
          "On a disposable spike branch, wrap app.json with withAndroidClosureSecurity.cjs (SQLCipher, allowBackup=false, data_extraction_rules.xml, debug-only loopback networkSecurityConfig, FLAG_SECURE), build local debug APK, and install on physical Android",
        commands: [
          `adb -s ${s} reverse tcp:8000 tcp:8000`,
          "$env:EXPO_NO_TELEMETRY='1'; $env:EXPO_PUBLIC_ENVIRONMENT='local'; $env:EXPO_PUBLIC_API_BASE_URL='http://127.0.0.1:8000'",
          "corepack pnpm --dir apps/mobile exec expo prebuild --platform android --clean",
          `corepack pnpm --dir apps/mobile exec expo run:android --device ${s}`,
        ],
      },
      {
        id: "3_arch01_offline_phase_1",
        description:
          "Corrected API isolation: remove tcp:8000 forwarding (keep Metro tcp:8081 separate), enable Airplane Mode, verify 0 backend requests, create Trip offline, force-stop & cold restart",
        commands: [
          `adb -s ${s} reverse --remove tcp:8000`,
          `adb -s ${s} reverse --list`,
          `adb -s ${s} shell am force-stop com.travelpartner.mobile`,
        ],
      },
      {
        id: "4_online_sync_and_doc00",
        description:
          "Restore tcp:8000 forwarding, disable Airplane Mode, sync Trip to PostgreSQL 17 RLS, verify DOC-00 private upload/grant/download/IDOR-403/revoke & encrypted cache wipe",
        commands: [`adb -s ${s} reverse tcp:8000 tcp:8000`],
      },
      {
        id: "5_arch01_offline_phase_2",
        description:
          "Remove tcp:8000 forwarding again, enable Airplane Mode, verify 0 backend requests, force-stop & cold restart, read synced Trip strictly offline from SQLCipher DB",
        commands: [
          `adb -s ${s} reverse --remove tcp:8000`,
          `adb -s ${s} reverse --list`,
          `adb -s ${s} shell am force-stop com.travelpartner.mobile`,
        ],
      },
      {
        id: "6_hardware_security_audit",
        description:
          "Verify SQLCipher binary header != 'SQLite format 3', encrypted .enc blobs, allowBackup=false, FLAG_SECURE app-switcher protection, interrupted-wipe recovery, and 0 secrets in adb logcat",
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
  const preflight = runPreflight();
  const serial = preflight.devices?.authorized_physical_devices?.[0]?.serial ?? null;
  const blocked = preflight.overall_status !== "READY_FOR_PHYSICAL_DEVICE";

  const report = {
    timestamp_utc: new Date().toISOString(),
    closure_scope: ["ARCH-01", "OFFSEC-01", "DOC-00"],
    build_path: "LOCAL_ANDROID_USB",
    execution_status: blocked ? "BLOCKED_ON_PREREQUISITES" : "READY_TO_EXECUTE",
    blocking_codes: preflight.blocking_codes,
    preflight,
    execution_plan: buildExecutionPlan(serial),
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
