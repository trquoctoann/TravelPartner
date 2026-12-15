import fs from "node:fs";
import os from "node:os";
import path from "node:path";

// Load CommonJS Expo config plugins directly to verify production Android clock bridge generation.
// eslint-disable-next-line @typescript-eslint/no-require-imports
const withAndroidBootClockBridge = require("../plugins/withAndroidBootClockBridge.cjs");
// eslint-disable-next-line @typescript-eslint/no-require-imports
const withAndroidSecurityHardening = require("../plugins/withAndroidSecurityHardening.cjs");
// eslint-disable-next-line @typescript-eslint/no-require-imports
const appJson = require("../app.json");

const SAMPLE_MAIN_APPLICATION_KT = `package com.travelpartner.mobile

import android.app.Application
import com.facebook.react.PackageList
import com.facebook.react.ReactApplication

class MainApplication : Application(), ReactApplication {
  override val reactNativeHost = object : DefaultReactNativeHost(this) {
    override fun getPackages(): List<ReactPackage> =
      PackageList(this).packages.apply {
        // Packages that cannot be autolinked yet can be added manually here.
      }
    override fun getUseDeveloperSupport(): Boolean = BuildConfig.DEBUG
  }
}
`;

describe("withAndroidBootClockBridge production Expo config plugin", () => {
  it("is registered in apps/mobile/app.json strictly after withAndroidSecurityHardening", () => {
    const plugins: unknown[] = appJson.expo.plugins;
    const securityIdx = plugins.indexOf("./plugins/withAndroidSecurityHardening.cjs");
    const clockIdx = plugins.indexOf("./plugins/withAndroidBootClockBridge.cjs");
    expect(securityIdx).toBeGreaterThanOrEqual(0);
    expect(clockIdx).toBeGreaterThan(securityIdx);
  });

  it("generates TravelPartnerClockModule.kt reading paired BOOT_COUNT, elapsedRealtime, and wallClockMs with zero secrets", () => {
    const kt = withAndroidBootClockBridge.buildTravelPartnerClockModuleKt("com.travelpartner.mobile");
    expect(kt).toContain("package com.travelpartner.mobile");
    expect(kt).toContain('override fun getName(): String = "TravelPartnerClock"');
    expect(kt).toContain("@ReactMethod");
    expect(kt).toContain("fun readBootClockSample(promise: Promise)");
    expect(kt).toContain("Settings.Global.BOOT_COUNT");
    expect(kt).toContain("SystemClock.elapsedRealtime()");
    expect(kt).toContain("System.currentTimeMillis()");
    expect(kt).toContain('"android-boot:$bootCount"');
    expect(kt).toContain('"ANDROID_BOOT_ELAPSED_REALTIME"');
    expect(kt).toContain('"ANDROID_ELAPSED_REALTIME_NO_BOOT_COUNT"');
    expect(kt).toContain("putNull(\"bootCount\")");
    expect(kt).toContain("putNull(\"clockEpochId\")");
    // No test hooks, PII, or secret storage access
    expect(kt).not.toContain("KeyStore");
    expect(kt).not.toContain("Closure");
  });

  it("registers TravelPartnerClockPackage idempotently alongside TravelPartnerCryptoPackage in MainApplication.kt", () => {
    const withCrypto = withAndroidSecurityHardening.injectCryptoPackageIntoMainApplication(
      SAMPLE_MAIN_APPLICATION_KT
    );
    const withBoth = withAndroidBootClockBridge.injectClockPackageIntoMainApplication(withCrypto);
    expect(withBoth).toContain("add(TravelPartnerCryptoPackage())");
    expect(withBoth).toContain("add(TravelPartnerClockPackage())");
    expect(withBoth).toContain("override fun getUseDeveloperSupport(): Boolean = BuildConfig.DEBUG");

    // Idempotent on re-run
    const twice = withAndroidBootClockBridge.injectClockPackageIntoMainApplication(withBoth);
    expect(twice).toBe(withBoth);
  });

  it("emits Kotlin module/package files and updates MainApplication.kt when invoked as an Expo plugin", async () => {
    const tmpAndroidRoot = fs.mkdtempSync(path.join(os.tmpdir(), "tp-android-clock-plugin-"));
    try {
      const baseConfig = {
        name: "TravelPartner",
        slug: "travel-partner",
        android: { package: "com.travelpartner.mobile" },
      };
      const configured = withAndroidBootClockBridge(baseConfig);
      const mods = configured.mods.android;

      await mods.dangerous({
        ...configured,
        modResults: undefined,
        modRequest: { platformProjectRoot: tmpAndroidRoot },
      });

      const mainAppRes = await mods.mainApplication({
        ...configured,
        modResults: { contents: SAMPLE_MAIN_APPLICATION_KT },
        modRequest: { platformProjectRoot: tmpAndroidRoot },
      });

      const pkgDir = path.join(
        tmpAndroidRoot,
        "app",
        "src",
        "main",
        "java",
        "com",
        "travelpartner",
        "mobile"
      );
      const modulePath = path.join(pkgDir, "TravelPartnerClockModule.kt");
      const packagePath = path.join(pkgDir, "TravelPartnerClockPackage.kt");
      expect(fs.existsSync(modulePath)).toBe(true);
      expect(fs.existsSync(packagePath)).toBe(true);
      expect(fs.readFileSync(modulePath, "utf-8")).toContain("Settings.Global.BOOT_COUNT");
      expect(fs.readFileSync(packagePath, "utf-8")).toContain(
        "listOf(TravelPartnerClockModule(reactContext))"
      );
      expect(mainAppRes.modResults.contents).toContain("add(TravelPartnerClockPackage())");
    } finally {
      fs.rmSync(tmpAndroidRoot, { recursive: true, force: true });
    }
  });
});
