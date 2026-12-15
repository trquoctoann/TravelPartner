/**
 * Production Expo Config Plugin for the Android Boot-Epoch Trusted Clock Bridge (`R1.2-B4`).
 *
 * Emits and registers `TravelPartnerClockModule.kt` and `TravelPartnerClockPackage.kt` in the
 * generated Android app package, exposing a single read-only method `readBootClockSample(promise)`
 * that captures paired:
 * - `Settings.Global.getInt(contentResolver, Settings.Global.BOOT_COUNT, -1)` (boot epoch counter)
 * - `SystemClock.elapsedRealtime()` (deep-sleep-aware monotonic milliseconds since boot)
 * - `System.currentTimeMillis()` (current device wall-clock milliseconds)
 *
 * Strictly zero secrets, zero PII, zero test hooks, and fully compatible with
 * `withAndroidSecurityHardening.cjs` and New Architecture / Fabric.
 */

"use strict";

const fs = require("node:fs");
const path = require("node:path");
const { withDangerousMod, withMainApplication } = require("expo/config-plugins");

function buildTravelPartnerClockModuleKt(packageName) {
  return `package ${packageName}

import android.os.SystemClock
import android.provider.Settings
import com.facebook.react.bridge.Arguments
import com.facebook.react.bridge.Promise
import com.facebook.react.bridge.ReactApplicationContext
import com.facebook.react.bridge.ReactContextBaseJavaModule
import com.facebook.react.bridge.ReactMethod

class TravelPartnerClockModule(
  private val reactCtx: ReactApplicationContext
) : ReactContextBaseJavaModule(reactCtx) {

  override fun getName(): String = "TravelPartnerClock"

  @ReactMethod
  fun readBootClockSample(promise: Promise) {
    try {
      val bootCount = try {
        Settings.Global.getInt(reactCtx.contentResolver, Settings.Global.BOOT_COUNT, -1)
      } catch (_: Throwable) {
        -1
      }
      val elapsedRealtimeMs = SystemClock.elapsedRealtime()
      val wallClockMs = System.currentTimeMillis()

      val payload = Arguments.createMap().apply {
        if (bootCount >= 0) {
          putInt("bootCount", bootCount)
          putString("clockEpochId", "android-boot:$bootCount")
          putString("source", "ANDROID_BOOT_ELAPSED_REALTIME")
        } else {
          putNull("bootCount")
          putNull("clockEpochId")
          putString("source", "ANDROID_ELAPSED_REALTIME_NO_BOOT_COUNT")
        }
        putDouble("monotonicMs", elapsedRealtimeMs.toDouble())
        putDouble("wallClockMs", wallClockMs.toDouble())
      }
      promise.resolve(payload)
    } catch (_: Throwable) {
      promise.reject("CLOCK_READ_ERROR", "Failed to read Android boot-epoch clock sample.")
    }
  }
}
`;
}

function buildTravelPartnerClockPackageKt(packageName) {
  return `package ${packageName}

import com.facebook.react.ReactPackage
import com.facebook.react.bridge.NativeModule
import com.facebook.react.bridge.ReactApplicationContext
import com.facebook.react.uimanager.ViewManager

class TravelPartnerClockPackage : ReactPackage {
  override fun createNativeModules(reactContext: ReactApplicationContext): List<NativeModule> =
    listOf(TravelPartnerClockModule(reactContext))

  override fun createViewManagers(reactContext: ReactApplicationContext): List<ViewManager<*, *>> =
    emptyList()
}
`;
}

function injectClockPackageIntoMainApplication(contents) {
  if (contents.includes("TravelPartnerClockPackage()")) {
    return contents;
  }
  const returnPackagesRe = /(\n\s*return packages\b)/;
  const applyRe = /(PackageList\(this\)\.packages\.apply\s*\{)/;
  if (returnPackagesRe.test(contents)) {
    return contents.replace(
      returnPackagesRe,
      "\n            packages.add(TravelPartnerClockPackage())$1"
    );
  }
  if (applyRe.test(contents)) {
    return contents.replace(applyRe, "$1\n              add(TravelPartnerClockPackage())");
  }
  throw new Error("Could not locate PackageList(this).packages in MainApplication.kt");
}

function withAndroidBootClockBridge(config) {
  const androidPackage =
    (config.android && typeof config.android.package === "string" && config.android.package) ||
    "com.travelpartner.mobile";

  config = withDangerousMod(config, [
    "android",
    async (modConfig) => {
      const androidRoot = modConfig.modRequest.platformProjectRoot;
      const pkgSegments = androidPackage.split(".").filter(Boolean);
      const pkgDir = path.join(androidRoot, "app", "src", "main", "java", ...pkgSegments);
      fs.mkdirSync(pkgDir, { recursive: true });
      fs.writeFileSync(
        path.join(pkgDir, "TravelPartnerClockModule.kt"),
        buildTravelPartnerClockModuleKt(androidPackage),
        "utf-8"
      );
      fs.writeFileSync(
        path.join(pkgDir, "TravelPartnerClockPackage.kt"),
        buildTravelPartnerClockPackageKt(androidPackage),
        "utf-8"
      );
      return modConfig;
    },
  ]);

  config = withMainApplication(config, (modConfig) => {
    modConfig.modResults.contents = injectClockPackageIntoMainApplication(
      modConfig.modResults.contents
    );
    return modConfig;
  });

  return config;
}

module.exports = withAndroidBootClockBridge;
module.exports.buildTravelPartnerClockModuleKt = buildTravelPartnerClockModuleKt;
module.exports.buildTravelPartnerClockPackageKt = buildTravelPartnerClockPackageKt;
module.exports.injectClockPackageIntoMainApplication = injectClockPackageIntoMainApplication;
