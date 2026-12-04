import { spawnSync } from "node:child_process";
import path from "node:path";

import {
  type HostAndroidProbe,
  type PhysicalDeviceEvidenceRecord,
  evaluateAndroidDevicePreflight,
  parseAdbDevicesOutput,
  parseJavaMajorVersion,
  validatePhysicalDeviceEvidenceRecord,
} from "./androidDevicePreflight";

const PREFLIGHT_SCRIPT = path.resolve(__dirname, "check-android-device-prereqs.mjs");

function makeCompletePhysicalEvidence(): PhysicalDeviceEvidenceRecord {
  return {
    executionMode: "PHYSICAL_ANDROID_DEVICE",
    deviceSerial: "R5CT90ABCDE",
    manufacturer: "Google",
    model: "Pixel 7",
    androidRelease: "14",
    apiLevel: 34,
    buildFingerprint: "google/panther/panther:14/AP2A.240805.005/12025142:user/release-keys",
    applicationId: "com.travelpartner.mobile",
    apkSha256: "a".repeat(64),
    keystoreAuthVerified: true,
    apiForwardingRemovedDuringOfflinePhases: true,
    offlinePhaseBackendRequestCount: 0,
    offlineCreateColdRestartVerified: true,
    onlineSyncRlsVerified: true,
    offlineReadAfterColdRestartVerified: true,
    logcatJwtLeakCount: 0,
    serverLogJwtLeakCount: 0,
    matchedCorrelationIds: ["mob-arch01-device-1"],
    talkBackVerified: true,
    fontScale200Verified: true,
  };
}

describe("ARCH-01 Physical Android Preflight & Evidence Guard", () => {
  it("parses modern and legacy Java major versions cleanly", () => {
    expect(parseJavaMajorVersion('java version "17.0.12" 2024-07-16 LTS')).toBe(17);
    expect(parseJavaMajorVersion('openjdk version "21.0.5" 2024-10-15')).toBe(21);
    expect(parseJavaMajorVersion('java version "1.8.0_402"')).toBe(8);
    expect(parseJavaMajorVersion("not a java banner")).toBeNull();
  });

  it("distinguishes authorized physical devices (USB and Wireless ADB) from emulators, unauthorized, and offline entries", () => {
    const raw = [
      "List of devices attached",
      "emulator-5554          device product:sdk_gphone64_x86_64 model:sdk_gphone64_x86_64 device:emu64xa transport_id:1",
      "R5CT90ABCDE            device usb:1-1 product:panther model:Pixel_7 device:panther transport_id:2",
      "10.4.4.246:45957       device product:zircon_global model:23090RA98G device:zircon transport_id:6",
      "adb-abcd1234-xyz._adb-tls-connect._tcp device product:zircon_global model:23090RA98G device:zircon transport_id:7",
      "ZY2244UNAUTH           unauthorized usb:1-2 transport_id:3",
      "RF8N11OFFLINE          offline usb:1-3 transport_id:4",
      "LNX99NOPERM            no permissions (verify udev rules) usb:1-4 transport_id:5",
    ].join("\n");

    const parsed = parseAdbDevicesOutput(raw);
    expect(parsed).toHaveLength(7);
    expect(parsed[0]).toMatchObject({
      serial: "emulator-5554",
      state: "device",
      transport: "UNKNOWN",
      isEmulator: true,
      model: "sdk_gphone64_x86_64",
    });
    expect(parsed[1]).toMatchObject({
      serial: "R5CT90ABCDE",
      state: "device",
      transport: "USB_ADB",
      isEmulator: false,
      model: "Pixel_7",
    });
    expect(parsed[2]).toMatchObject({
      serial: "10.4.4.246:45957",
      state: "device",
      transport: "WIRELESS_ADB",
      isEmulator: false,
      model: "23090RA98G",
    });
    expect(parsed[3]).toMatchObject({
      serial: "adb-abcd1234-xyz._adb-tls-connect._tcp",
      state: "device",
      transport: "WIRELESS_ADB",
      isEmulator: false,
    });
    expect(parsed[4]).toMatchObject({ serial: "ZY2244UNAUTH", state: "unauthorized", isEmulator: false });
    expect(parsed[5]).toMatchObject({ serial: "RF8N11OFFLINE", state: "offline", isEmulator: false });
    expect(parsed[6]).toMatchObject({ serial: "LNX99NOPERM", state: "no_permissions", isEmulator: false });
  });

  it("blocks when Android SDK, adb, or physical device is missing, and rejects emulator-only runs", () => {
    const missingAll: HostAndroidProbe = {
      javaMajorVersion: 17,
      androidSdkDir: null,
      hasPlatformApi35: false,
      hasBuildTools35: false,
      adbPath: null,
      sdkmanagerPath: null,
      easPath: null,
      hasEasJson: false,
      hasExpoDevClient: false,
      expoConfigValid: true,
      androidPackage: "com.travelpartner.mobile",
      adbDevices: [],
    };
    const resMissing = evaluateAndroidDevicePreflight(missingAll);
    expect(resMissing.overallStatus).toBe("BLOCKED_ON_PREREQUISITES");
    expect(resMissing.blockingCodes).toEqual([
      "ANDROID_SDK_MISSING",
      "ADB_MISSING",
      "NO_PHYSICAL_ANDROID_DEVICE",
    ]);

    const emulatorOnly: HostAndroidProbe = {
      ...missingAll,
      androidSdkDir: "C:\\Android\\Sdk",
      hasPlatformApi35: true,
      hasBuildTools35: true,
      adbPath: "C:\\Android\\Sdk\\platform-tools\\adb.exe",
      adbDevices: parseAdbDevicesOutput(
        "List of devices attached\nemulator-5554 device product:sdk_gphone64_x86_64 model:sdk_gphone64_x86_64"
      ),
    };
    const resEmu = evaluateAndroidDevicePreflight(emulatorOnly);
    expect(resEmu.overallStatus).toBe("BLOCKED_ON_PREREQUISITES");
    expect(resEmu.blockingCodes).toEqual(["EMULATOR_ONLY_NOT_ACCEPTED", "NO_PHYSICAL_ANDROID_DEVICE"]);

    const readyLocal: HostAndroidProbe = {
      ...emulatorOnly,
      adbDevices: parseAdbDevicesOutput(
        "List of devices attached\nR5CT90ABCDE device product:panther model:Pixel_7 device:panther"
      ),
    };
    const resReady = evaluateAndroidDevicePreflight(readyLocal);
    expect(resReady.overallStatus).toBe("READY_FOR_PHYSICAL_DEVICE");
    expect(resReady.localBuildReady).toBe(true);
    expect(resReady.authorizedPhysicalDevices).toHaveLength(1);

    const readyEas: HostAndroidProbe = {
      ...missingAll,
      adbPath: "/usr/bin/adb",
      easPath: "/usr/local/bin/eas",
      hasEasJson: true,
      hasExpoDevClient: true,
      adbDevices: readyLocal.adbDevices,
    };
    const resEas = evaluateAndroidDevicePreflight(readyEas);
    expect(resEas.overallStatus).toBe("READY_FOR_PHYSICAL_DEVICE");
    expect(resEas.easBuildReady).toBe(true);
  });

  it("refuses host-only, bundle-only, emulator, or JWT-leaking evidence for ARCH-01 closure", () => {
    const valid = makeCompletePhysicalEvidence();
    expect(validatePhysicalDeviceEvidenceRecord(valid)).toEqual({ valid: true, errors: [] });

    // Explicit owner scope amendment waiving TalkBack is accepted while keeping font scaling strict.
    expect(
      validatePhysicalDeviceEvidenceRecord({
        ...valid,
        talkBackVerified: false,
        talkBackRemovedByOwnerDecision: true,
      })
    ).toEqual({ valid: true, errors: [] });
    expect(
      validatePhysicalDeviceEvidenceRecord({
        ...valid,
        talkBackVerified: false,
        talkBackRemovedByOwnerDecision: false,
      }).errors
    ).toContain("TALKBACK_SANITY_NOT_VERIFIED");

    // Formalized OEM-maximum hardware font-scale acceptance (>= 1.45, e.g., Xiaomi HyperOS XXL)
    // requires explicit acceptance and an observed scale >= 1.45; unaccepted or low scales fail closed.
    expect(
      validatePhysicalDeviceEvidenceRecord({
        ...valid,
        talkBackVerified: false,
        talkBackRemovedByOwnerDecision: true,
        fontScale200Verified: false,
        fontScaleOemMaxVerified: true,
        observedMaxFontScale: 1.45,
        fontScaleOemCeilingAccepted: true,
      })
    ).toEqual({ valid: true, errors: [] });
    expect(
      validatePhysicalDeviceEvidenceRecord({
        ...valid,
        fontScale200Verified: false,
        fontScaleOemMaxVerified: true,
        observedMaxFontScale: 1.45,
        fontScaleOemCeilingAccepted: false,
      }).errors
    ).toContain("FONT_SCALE_MAX_OR_200_NOT_VERIFIED");
    expect(
      validatePhysicalDeviceEvidenceRecord({
        ...valid,
        fontScale200Verified: false,
        fontScaleOemMaxVerified: true,
        observedMaxFontScale: 1.3,
        fontScaleOemCeilingAccepted: true,
      }).errors
    ).toContain("FONT_SCALE_MAX_OR_200_NOT_VERIFIED");

    const hostOnly = validatePhysicalDeviceEvidenceRecord({
      ...valid,
      executionMode: "HOST_JEST_ONLY",
    });
    expect(hostOnly.valid).toBe(false);
    expect(hostOnly.errors).toContain("HOST_OR_EMULATOR_EVIDENCE_REJECTED:HOST_JEST_ONLY");

    const bundleOnly = validatePhysicalDeviceEvidenceRecord({
      ...valid,
      executionMode: "METRO_BUNDLE_EXPORT_ONLY",
    });
    expect(bundleOnly.valid).toBe(false);
    expect(bundleOnly.errors).toContain("HOST_OR_EMULATOR_EVIDENCE_REJECTED:METRO_BUNDLE_EXPORT_ONLY");

    const emuDisguised = validatePhysicalDeviceEvidenceRecord({
      ...valid,
      deviceSerial: "emulator-5554",
      apiLevel: 29,
      apiForwardingRemovedDuringOfflinePhases: false,
      offlinePhaseBackendRequestCount: 2,
      matchedCorrelationIds: ["   "],
      logcatJwtLeakCount: 1,
      offlineCreateColdRestartVerified: false,
    });
    expect(emuDisguised.valid).toBe(false);
    expect(emuDisguised.errors).toEqual(
      expect.arrayContaining([
        "EMULATOR_EVIDENCE_REJECTED",
        "UNSUPPORTED_ANDROID_API_LEVEL",
        "OFFLINE_API_FORWARDING_NOT_REMOVED",
        "OFFLINE_PHASE_BACKEND_REQUESTS_DETECTED",
        "MISSING_TELEMETRY_CORRELATION_IDS",
        "LOGCAT_JWT_LEAK_DETECTED",
        "OFFLINE_CREATE_COLD_RESTART_NOT_VERIFIED",
      ])
    );
  });

  it("executes check-android-device-prereqs.mjs and emits valid structured preflight JSON", () => {
    const run = spawnSync(process.execPath, [PREFLIGHT_SCRIPT, "--strict"], {
      encoding: "utf-8",
      timeout: 15000,
    });
    expect(run.error).toBeUndefined();
    const parsed = JSON.parse(run.stdout) as {
      overall_status: string;
      blocking_codes: string[];
      mobile_config: { expo_config_valid: boolean; android_package: string };
      devices: { authorized_physical_devices: unknown[] };
    };
    expect(parsed.mobile_config.expo_config_valid).toBe(true);
    expect(parsed.mobile_config.android_package).toBe("com.travelpartner.mobile");
    if (parsed.devices.authorized_physical_devices.length === 0) {
      expect(parsed.overall_status).toBe("BLOCKED_ON_PREREQUISITES");
      expect(parsed.blocking_codes).toContain("NO_PHYSICAL_ANDROID_DEVICE");
      expect(run.status).toBe(2);
    } else {
      expect(["READY_FOR_PHYSICAL_DEVICE", "BLOCKED_ON_PREREQUISITES"]).toContain(
        parsed.overall_status
      );
    }
  });
});
