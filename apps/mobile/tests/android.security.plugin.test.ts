import fs from "node:fs";
import os from "node:os";
import path from "node:path";

// Load CommonJS Expo config plugin directly to test production Android hardening invariants.
// eslint-disable-next-line @typescript-eslint/no-require-imports
const withAndroidSecurityHardening = require("../plugins/withAndroidSecurityHardening.cjs");
// eslint-disable-next-line @typescript-eslint/no-require-imports
const appJson = require("../app.json");

const SAMPLE_MAIN_ACTIVITY_KT = `package com.travelpartner.mobile

import android.os.Bundle
import com.facebook.react.ReactActivity

class MainActivity : ReactActivity() {
  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(null)
  }
}
`;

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

describe("withAndroidSecurityHardening production Expo config plugin", () => {
  it("installs the cache policy before React/network startup and is idempotent", () => {
    const original = `class MainApplication : Application() {
      override fun onCreate() {
        super.onCreate()
        SoLoader.init(this, false)
      }
    }`;
    const patched = withAndroidSecurityHardening.injectHttpCachePolicyIntoMainApplication(original);
    expect(patched.indexOf("TravelPartnerHttpCachePolicy.install(this)")).toBeLessThan(
      patched.indexOf("SoLoader.init")
    );
    expect(withAndroidSecurityHardening.injectHttpCachePolicyIntoMainApplication(patched)).toBe(patched);
    expect(() => withAndroidSecurityHardening.injectHttpCachePolicyIntoMainApplication("class Unknown {}"))
      .toThrow("before network bootstrap");
  });

  it("is registered in apps/mobile/app.json strictly after expo-secure-store", () => {
    const plugins: unknown[] = appJson.expo.plugins;
    const secureStoreIdx = plugins.indexOf("expo-secure-store");
    const hardeningIdx = plugins.indexOf("./plugins/withAndroidSecurityHardening.cjs");
    expect(secureStoreIdx).toBeGreaterThanOrEqual(0);
    expect(hardeningIdx).toBeGreaterThan(secureStoreIdx);
  });

  it("gates debug loopback cleartext strictly to local environment by default", () => {
    expect(
      withAndroidSecurityHardening.resolveAllowDebugLoopbackCleartext(
        {},
        { EXPO_PUBLIC_ENVIRONMENT: "local" }
      )
    ).toBe(true);
    expect(
      withAndroidSecurityHardening.resolveAllowDebugLoopbackCleartext(
        {},
        { EXPO_PUBLIC_ENVIRONMENT: "staging" }
      )
    ).toBe(false);
    expect(
      withAndroidSecurityHardening.resolveAllowDebugLoopbackCleartext(
        {},
        { EXPO_PUBLIC_ENVIRONMENT: "production" }
      )
    ).toBe(false);
    expect(
      withAndroidSecurityHardening.resolveAllowDebugLoopbackCleartext(
        { allowDebugLoopbackCleartext: false },
        { EXPO_PUBLIC_ENVIRONMENT: "local" }
      )
    ).toBe(false);
  });

  it("injects FLAG_SECURE and RN 0.76 live fontScale Fabric cache invalidation idempotently into MainActivity.kt", () => {
    const once = withAndroidSecurityHardening.injectSecurityIntoMainActivity(
      SAMPLE_MAIN_ACTIVITY_KT
    );
    expect(once).toContain("import android.content.res.Configuration");
    expect(once).toContain("import android.view.WindowManager");
    expect(once).toContain("import com.facebook.react.uimanager.DisplayMetricsHolder");
    expect(once).toContain("WindowManager.LayoutParams.FLAG_SECURE");
    expect(once).toContain("DisplayMetricsHolder.initDisplayMetrics(this)");
    expect(once).toContain("recordAndDetectFontScaleChange(resources.configuration.fontScale)");
    expect(once).toContain("override fun onConfigurationChanged(newConfig: Configuration)");
    expect(once).toContain('host.reload("System fontScale changed")');

    // Re-running on already patched MainActivity must be idempotent.
    const twice = withAndroidSecurityHardening.injectSecurityIntoMainActivity(once);
    expect(twice).toBe(once);
  });

  it("registers TravelPartnerCryptoPackage in MainApplication.kt without test-only embedClosureApp overrides", () => {
    const patched = withAndroidSecurityHardening.injectCryptoPackageIntoMainApplication(
      SAMPLE_MAIN_APPLICATION_KT
    );
    expect(patched).toContain("add(TravelPartnerCryptoPackage())");
    // Must preserve BuildConfig.DEBUG developer support (no closure-harness override).
    expect(patched).toContain("override fun getUseDeveloperSupport(): Boolean = BuildConfig.DEBUG");
    expect(patched).not.toContain("ClosureCrypto");

    expect(withAndroidSecurityHardening.injectCryptoPackageIntoMainApplication(patched)).toBe(
      patched
    );
  });

  it("emits release-safe XML resources, local-only debug loopback overlay, and TravelPartnerCryptoModule.kt", async () => {
    const tmpAndroidRoot = fs.mkdtempSync(path.join(os.tmpdir(), "tp-android-hardening-"));
    try {
      const debugManifestDir = path.join(tmpAndroidRoot, "app", "src", "debug");
      fs.mkdirSync(debugManifestDir, { recursive: true });
      const debugManifestPath = path.join(debugManifestDir, "AndroidManifest.xml");
      fs.writeFileSync(
        debugManifestPath,
        '<manifest><application android:usesCleartextTraffic="true" tools:replace="android:usesCleartextTraffic" /></manifest>',
        "utf-8"
      );

      const runMods = async (opts: { allowDebugLoopbackCleartext: boolean }) => {
        const baseConfig = {
          name: "TravelPartner",
          slug: "travel-partner",
          android: { package: "com.travelpartner.mobile" },
        };
        const configured = withAndroidSecurityHardening(baseConfig, opts);
        const mods = configured.mods.android;

        const gradleRes = await mods.gradleProperties({
          ...configured,
          modResults: [],
          modRequest: { platformProjectRoot: tmpAndroidRoot },
        });
        const manifestRes = await mods.manifest({
          ...configured,
          modResults: {
            manifest: {
              application: [
                {
                  $: {
                    "android:name": ".MainApplication",
                    "android:allowBackup": "true",
                    "android:usesCleartextTraffic": "true",
                  },
                },
              ],
            },
          },
          modRequest: { platformProjectRoot: tmpAndroidRoot },
        });
        await mods.dangerous({
          ...configured,
          modResults: undefined,
          modRequest: { platformProjectRoot: tmpAndroidRoot },
        });
        return { gradleRes, manifestRes };
      };

      // 1. Local debug build: main XML denies all cleartext, debug XML permits loopback only.
      const localRun = await runMods({ allowDebugLoopbackCleartext: true });
      expect(localRun.gradleRes.modResults).toContainEqual({
        type: "property",
        key: "expo.sqlite.useSQLCipher",
        value: "true",
      });
      const appAttrs = localRun.manifestRes.modResults.manifest.application[0].$;
      expect(appAttrs["android:allowBackup"]).toBe("false");
      expect(appAttrs["android:fullBackupContent"]).toBe("@xml/tp_backup_rules");
      expect(appAttrs["android:dataExtractionRules"]).toBe("@xml/tp_data_extraction_rules");
      expect(appAttrs["android:networkSecurityConfig"]).toBe("@xml/tp_network_security_config");
      expect(appAttrs["android:usesCleartextTraffic"]).toBeUndefined();

      const mainNetCfg = fs.readFileSync(
        path.join(tmpAndroidRoot, "app", "src", "main", "res", "xml", "tp_network_security_config.xml"),
        "utf-8"
      );
      expect(mainNetCfg).toContain('cleartextTrafficPermitted="false"');
      expect(mainNetCfg).not.toContain("127.0.0.1");

      const debugNetCfgPath = path.join(
        tmpAndroidRoot,
        "app",
        "src",
        "debug",
        "res",
        "xml",
        "tp_network_security_config.xml"
      );
      expect(fs.existsSync(debugNetCfgPath)).toBe(true);
      const debugNetCfg = fs.readFileSync(debugNetCfgPath, "utf-8");
      expect(debugNetCfg).toContain('cleartextTrafficPermitted="false"');
      expect(debugNetCfg).toContain("127.0.0.1");
      expect(debugNetCfg).toContain("localhost");

      const scrubbedDebugManifest = fs.readFileSync(debugManifestPath, "utf-8");
      expect(scrubbedDebugManifest).not.toContain("usesCleartextTraffic");

      const cryptoKt = fs.readFileSync(
        path.join(
          tmpAndroidRoot,
          "app",
          "src",
          "main",
          "java",
          "com",
          "travelpartner",
          "mobile",
          "TravelPartnerCryptoModule.kt"
        ),
        "utf-8"
      );
      expect(cryptoKt).toContain('override fun getName(): String = "TravelPartnerCrypto"');
      expect(cryptoKt).toContain("keyBytes?.fill(0)");
      expect(cryptoKt).not.toContain("ClosureCrypto");

      // 2. Non-local (staging/production) build: removes debug loopback overlay cleanly!
      await runMods({ allowDebugLoopbackCleartext: false });
      expect(fs.existsSync(debugNetCfgPath)).toBe(false);
    } finally {
      fs.rmSync(tmpAndroidRoot, { recursive: true, force: true });
    }
  });

  it("refuses Expo prebuild when a privileged Supabase key is set in EXPO_PUBLIC_*", () => {
    const env = process.env as Record<string, string | undefined>;
    const keyName = "EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY";
    const envName = "EXPO_PUBLIC_ENVIRONMENT";
    const prevKey = env[keyName];
    const prevEnv = env[envName];
    const serviceRoleJwt = [
      Buffer.from(JSON.stringify({ alg: "HS256", typ: "JWT" })).toString("base64url"),
      Buffer.from(JSON.stringify({ iss: "supabase", role: "service_role" })).toString("base64url"),
      "sig",
    ].join(".");

    try {
      env[envName] = "production";
      for (const badKey of ["sb_secret_prebuild_leak_1234", serviceRoleJwt]) {
        env[keyName] = badKey;
        expect(() =>
          withAndroidSecurityHardening({
            name: "TravelPartner",
            slug: "travel-partner",
            android: { package: "com.travelpartner.mobile" },
          })
        ).toThrow(/privileged Supabase|EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY/i);
      }
    } finally {
      if (prevKey === undefined) delete env[keyName];
      else env[keyName] = prevKey;
      if (prevEnv === undefined) delete env[envName];
      else env[envName] = prevEnv;
    }
  });

  it("refuses to overwrite or delete a pre-existing native android/ directory by default", () => {
    const { spawnSync } = require("node:child_process") as typeof import("node:child_process");
    const builderPath = path.resolve(__dirname, "../scripts/build-r1-android-apk.mjs");
    const builderUrl = new URL(`file:///${builderPath.replace(/\\/g, "/")}`).href;
    const tmpExistingAndroid = fs.mkdtempSync(path.join(os.tmpdir(), "tp-existing-android-"));
    const sentinelFile = path.join(tmpExistingAndroid, "keep-me.txt");
    fs.writeFileSync(sentinelFile, "developer-native-work", "utf-8");

    try {
      const refusal = spawnSync(
        process.execPath,
        [
          "--input-type=module",
          "-e",
          `import { assertAndroidDirSafeForBuild } from ${JSON.stringify(builderUrl)}; ` +
            `assertAndroidDirSafeForBuild(${JSON.stringify(tmpExistingAndroid)}, { overwriteExisting: false });`,
        ],
        { encoding: "utf-8" }
      );
      expect(refusal.status).not.toBe(0);
      expect(refusal.stderr).toMatch(/pre-existing native directory|--overwrite-existing-android/i);
      expect(fs.existsSync(sentinelFile)).toBe(true);
      expect(fs.readFileSync(sentinelFile, "utf-8")).toBe("developer-native-work");

      const explicitOverride = spawnSync(
        process.execPath,
        [
          "--input-type=module",
          "-e",
          `import { assertAndroidDirSafeForBuild } from ${JSON.stringify(builderUrl)}; ` +
            `assertAndroidDirSafeForBuild(${JSON.stringify(tmpExistingAndroid)}, { overwriteExisting: true });`,
        ],
        { encoding: "utf-8" }
      );
      expect(explicitOverride.status).toBe(0);
      expect(fs.existsSync(sentinelFile)).toBe(true);
    } finally {
      fs.rmSync(tmpExistingAndroid, { recursive: true, force: true });
    }
  });

  it("resolves --output-dir strictly inside gitignored .local/ with backward-compatible default", () => {
    const { spawnSync } = require("node:child_process") as typeof import("node:child_process");
    const builderPath = path.resolve(__dirname, "../scripts/build-r1-android-apk.mjs");
    const builderUrl = new URL(`file:///${builderPath.replace(/\\/g, "/")}`).href;
    const fakeRepoRoot = path.resolve(os.tmpdir(), "tp-fake-repo");

    const okRes = spawnSync(
      process.execPath,
      [
        "--input-type=module",
        "-e",
        `import { resolveOutputDir } from ${JSON.stringify(builderUrl)}; ` +
          `console.log(JSON.stringify({ ` +
          `def: resolveOutputDir(undefined, ${JSON.stringify(fakeRepoRoot)}), ` +
          `b7: resolveOutputDir(".local/r1-1-b7-apk", ${JSON.stringify(fakeRepoRoot)}) ` +
          `}));`,
      ],
      { encoding: "utf-8" }
    );
    expect(okRes.status).toBe(0);
    const parsed = JSON.parse(okRes.stdout.trim()) as { def: string; b7: string };
    expect(parsed.def).toBe(path.join(fakeRepoRoot, ".local", "r1-0-b6-apk"));
    expect(parsed.b7).toBe(path.join(fakeRepoRoot, ".local", "r1-1-b7-apk"));

    for (const badDir of [".local", "apps/mobile", ".local/../engineering"]) {
      const badRes = spawnSync(
        process.execPath,
        [
          "--input-type=module",
          "-e",
          `import { resolveOutputDir } from ${JSON.stringify(builderUrl)}; ` +
            `resolveOutputDir(${JSON.stringify(badDir)}, ${JSON.stringify(fakeRepoRoot)});`,
        ],
        { encoding: "utf-8" }
      );
      expect(badRes.status).not.toBe(0);
      expect(badRes.stderr).toMatch(/outside gitignored \.local\//i);
    }
  });
});
