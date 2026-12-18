/**
 * Production Expo Config Plugin for Android Offline Security & Dynamic Font-Scale Hardening
 * (promoted from Gate A / ADR-006 physical Android closure).
 *
 * Enforces:
 * 1. Native SQLCipher in `expo-sqlite` (`expo.sqlite.useSQLCipher=true` in `gradle.properties`).
 * 2. Strict OS backup exclusion (`android:allowBackup="false"`, `tp_backup_rules.xml`, and
 *    Android 12+ `tp_data_extraction_rules.xml` disabling cloud backup and device transfer),
 *    superseding `expo-secure-store`'s default backup rules.
 * 3. Release-safe `networkSecurityConfig`:
 *    - `app/src/main/res/xml/tp_network_security_config.xml` ALWAYS denies all cleartext traffic
 *      (`cleartextTrafficPermitted="false"`), guaranteeing release APKs never permit cleartext.
 *    - Strictly when local debug builds opt in (`EXPO_PUBLIC_ENVIRONMENT=local` or explicit
 *      `allowDebugLoopbackCleartext: true`), writes the Android debug-variant resource overlay
 *      `app/src/debug/res/xml/tp_network_security_config.xml` permitting cleartext ONLY for
 *      `127.0.0.1` and `localhost` (`adb reverse tcp:8000` / `tcp:8001`), while scrubbing
 *      Expo/RN's template global `android:usesCleartextTraffic="true"` from debug manifests.
 * 4. `MainActivity.kt` hardening:
 *    - `WindowManager.LayoutParams.FLAG_SECURE` for app-switcher thumbnail and screen privacy.
 *    - `DisplayMetricsHolder.initDisplayMetrics(this)` + `ReactHost.reload("System fontScale changed")`
 *      on `onCreate` and `onConfigurationChanged` so RN 0.76 Android Fabric invalidates stale
 *      `TextLayoutManager::textMeasureCache_` entries when system font scale changes live.
 * 5. Production native JCA AES-256-GCM + AndroidKeyStore inspection module
 *    (`TravelPartnerCryptoModule.kt` / `TravelPartnerCryptoPackage.kt`) registered in
 *    `MainApplication.kt`, excluding all test-only closure harness hooks.
 * 6. Application-owned no-disk-cache HTTP policy, installed before React/network startup,
 *    with bounded removal of legacy plaintext HTTP responses. Encrypted offline data is retained.
 */

"use strict";

const fs = require("node:fs");
const path = require("node:path");
const {
  AndroidConfig,
  withAndroidManifest,
  withDangerousMod,
  withGradleProperties,
  withMainActivity,
  withMainApplication,
} = require("expo/config-plugins");
const { assertSafePublicAuthEnv } = require("../scripts/validate-public-auth-env.cjs");

const TP_BACKUP_RULES_XML = `<?xml version="1.0" encoding="utf-8"?>
<full-backup-content>
    <exclude domain="root" path="." />
    <exclude domain="file" path="." />
    <exclude domain="database" path="." />
    <exclude domain="sharedpref" path="." />
    <exclude domain="external" path="." />
</full-backup-content>
`;

const TP_DATA_EXTRACTION_RULES_XML = `<?xml version="1.0" encoding="utf-8"?>
<data-extraction-rules>
    <cloud-backup disableIfNoEncryptionCapabilities="true">
        <exclude domain="root" path="." />
        <exclude domain="file" path="." />
        <exclude domain="database" path="." />
        <exclude domain="sharedpref" path="." />
        <exclude domain="external" path="." />
    </cloud-backup>
    <device-transfer>
        <exclude domain="root" path="." />
        <exclude domain="file" path="." />
        <exclude domain="database" path="." />
        <exclude domain="sharedpref" path="." />
        <exclude domain="external" path="." />
    </device-transfer>
</data-extraction-rules>
`;

const TP_RELEASE_NETWORK_SECURITY_CONFIG_XML = `<?xml version="1.0" encoding="utf-8"?>
<network-security-config>
    <base-config cleartextTrafficPermitted="false" />
</network-security-config>
`;

const TP_DEBUG_NETWORK_SECURITY_CONFIG_XML = `<?xml version="1.0" encoding="utf-8"?>
<network-security-config>
    <base-config cleartextTrafficPermitted="false" />
    <domain-config cleartextTrafficPermitted="true">
        <domain includeSubdomains="false">127.0.0.1</domain>
        <domain includeSubdomains="false">localhost</domain>
    </domain-config>
</network-security-config>
`;

function resolveAllowDebugLoopbackCleartext(options = {}, env = process.env) {
  if (typeof options.allowDebugLoopbackCleartext === "boolean") {
    return options.allowDebugLoopbackCleartext;
  }
  const rawEnv = String(env.EXPO_PUBLIC_ENVIRONMENT ?? "local")
    .trim()
    .toLowerCase();
  return rawEnv === "local";
}

function ensureKotlinImport(contents, importStmt) {
  if (contents.includes(importStmt)) {
    return contents;
  }
  return contents.replace(/^(package\s+[^\r\n]+\r?\n)/m, `$1${importStmt}\n`);
}

function injectSecurityIntoMainActivity(contents) {
  let updated = contents;
  for (const importStmt of [
    "import android.content.res.Configuration",
    "import android.view.WindowManager",
    "import com.facebook.react.ReactApplication",
    "import com.facebook.react.uimanager.DisplayMetricsHolder",
    "import kotlin.math.abs",
  ]) {
    updated = ensureKotlinImport(updated, importStmt);
  }

  if (!updated.includes("WindowManager.LayoutParams.FLAG_SECURE")) {
    const superOnCreateRe = /(super\.onCreate\([^\r\n)]*\))/;
    if (superOnCreateRe.test(updated)) {
      updated = updated.replace(
        superOnCreateRe,
        [
          "",
          "    DisplayMetricsHolder.initDisplayMetrics(this)",
          "    val shouldReloadForFontScale = recordAndDetectFontScaleChange(resources.configuration.fontScale)",
          "    $1",
          "    window.setFlags(WindowManager.LayoutParams.FLAG_SECURE, WindowManager.LayoutParams.FLAG_SECURE)",
          "    if (shouldReloadForFontScale) {",
          "      reloadReactHostForFontScaleChange()",
          "    }",
          "  ",
        ].join("\n")
      );
    } else {
      throw new Error("Could not locate super.onCreate(...) in MainActivity to inject FLAG_SECURE.");
    }
  }

  if (!updated.includes("recordAndDetectFontScaleChange(")) {
    throw new Error("Could not inject fontScale sync hook into MainActivity.onCreate.");
  }

  if (!updated.includes("private fun reloadReactHostForFontScaleChange()")) {
    const fontScaleHelpers = `
  override fun onConfigurationChanged(newConfig: Configuration) {
    super.onConfigurationChanged(newConfig)
    DisplayMetricsHolder.initDisplayMetrics(this)
    if (recordAndDetectFontScaleChange(newConfig.fontScale)) {
      reloadReactHostForFontScaleChange()
    }
  }

  /**
   * React Native 0.76 Android Fabric leaves C++ LayoutContext.fontSizeMultiplier at 1.0,
   * so TextLayoutManager::textMeasureCache_ retains stale 1.0x text boxes across in-process
   * MainActivity recreations when system fontScale changes live in Settings. Reloading
   * ReactHost destroys the stale ReactInstance and remounts the attached surface cleanly.
   */
  private fun reloadReactHostForFontScaleChange() {
    window.decorView.post {
      val host = (application as? ReactApplication)?.reactHost
      if (host?.currentReactContext != null) {
        host.reload("System fontScale changed")
      }
    }
  }

  companion object {
    private var lastAppliedFontScale: Float = Float.NaN

    private fun recordAndDetectFontScaleChange(currentFontScale: Float): Boolean {
      if (lastAppliedFontScale.isNaN()) {
        lastAppliedFontScale = currentFontScale
        return false
      }
      if (abs(currentFontScale - lastAppliedFontScale) > 0.001f) {
        lastAppliedFontScale = currentFontScale
        return true
      }
      return false
    }
  }
}
`;
    if (!/\}\s*$/.test(updated)) {
      throw new Error("Could not locate closing brace of MainActivity class.");
    }
    updated = updated.replace(/\}\s*$/, fontScaleHelpers);
  }

  return updated;
}

function buildTravelPartnerCryptoModuleKt(packageName) {
  return `package ${packageName}

import android.content.pm.PackageManager
import android.os.Build
import android.provider.Settings
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyInfo
import android.security.keystore.KeyProperties
import android.util.Base64
import android.view.WindowManager
import com.facebook.react.bridge.Arguments
import com.facebook.react.bridge.Promise
import com.facebook.react.bridge.ReactApplicationContext
import com.facebook.react.bridge.ReactContextBaseJavaModule
import com.facebook.react.bridge.ReactMethod
import java.security.KeyStore
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.SecretKeyFactory
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

class TravelPartnerCryptoModule(
  private val reactCtx: ReactApplicationContext
) : ReactContextBaseJavaModule(reactCtx) {

  private val secureRandom = SecureRandom()

  override fun getName(): String = "TravelPartnerCrypto"

  @ReactMethod
  fun randomBytesBase64(length: Int, promise: Promise) {
    try {
      if (length < 0 || length > 1024 * 1024) {
        promise.reject("INVALID_LENGTH", "Random length out of bounds.")
        return
      }
      val bytes = ByteArray(length)
      secureRandom.nextBytes(bytes)
      promise.resolve(Base64.encodeToString(bytes, Base64.NO_WRAP))
    } catch (_: Throwable) {
      promise.reject("CRYPTO_ERROR", "Secure random generation failed.")
    }
  }

  @ReactMethod
  fun encryptAes256GcmBase64(keyB64: String, plaintextB64: String, aad: String, promise: Promise) {
    var keyBytes: ByteArray? = null
    var plainBytes: ByteArray? = null
    try {
      keyBytes = Base64.decode(keyB64, Base64.DEFAULT)
      if (keyBytes.size != 32) {
        promise.reject("CRYPTO_ERROR", "AES-256-GCM key must be exactly 32 bytes.")
        return
      }
      plainBytes = Base64.decode(plaintextB64, Base64.DEFAULT)
      val iv = ByteArray(12)
      secureRandom.nextBytes(iv)

      val cipher = Cipher.getInstance("AES/GCM/NoPadding")
      cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(keyBytes, "AES"), GCMParameterSpec(128, iv))
      cipher.updateAAD(aad.toByteArray(Charsets.UTF_8))
      val out = cipher.doFinal(plainBytes)

      // Wire format: [0x01][12B IV][16B tag][ciphertext]
      val tagOffset = out.size - 16
      val ciphertext = out.copyOfRange(0, tagOffset)
      val tag = out.copyOfRange(tagOffset, out.size)
      val envelope = ByteArray(1 + 12 + 16 + ciphertext.size)
      envelope[0] = 0x01
      System.arraycopy(iv, 0, envelope, 1, 12)
      System.arraycopy(tag, 0, envelope, 13, 16)
      System.arraycopy(ciphertext, 0, envelope, 29, ciphertext.size)

      promise.resolve(Base64.encodeToString(envelope, Base64.NO_WRAP))
    } catch (_: Throwable) {
      promise.reject("CRYPTO_ERROR", "AES-256-GCM encryption failed.")
    } finally {
      keyBytes?.fill(0)
      plainBytes?.fill(0)
    }
  }

  @ReactMethod
  fun decryptAes256GcmBase64(keyB64: String, envelopeB64: String, aad: String, promise: Promise) {
    var keyBytes: ByteArray? = null
    try {
      keyBytes = Base64.decode(keyB64, Base64.DEFAULT)
      if (keyBytes.size != 32) {
        promise.reject("DECRYPTION_OR_INTEGRITY_FAILED", "AES-256-GCM key must be exactly 32 bytes.")
        return
      }
      val envelope = Base64.decode(envelopeB64, Base64.DEFAULT)
      if (envelope.size < 29 || envelope[0] != 0x01.toByte()) {
        promise.reject("DECRYPTION_OR_INTEGRITY_FAILED", "Malformed AEAD envelope.")
        return
      }
      val iv = envelope.copyOfRange(1, 13)
      val tag = envelope.copyOfRange(13, 29)
      val ciphertext = envelope.copyOfRange(29, envelope.size)
      val combined = ByteArray(ciphertext.size + tag.size)
      System.arraycopy(ciphertext, 0, combined, 0, ciphertext.size)
      System.arraycopy(tag, 0, combined, ciphertext.size, tag.size)

      val cipher = Cipher.getInstance("AES/GCM/NoPadding")
      cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(keyBytes, "AES"), GCMParameterSpec(128, iv))
      cipher.updateAAD(aad.toByteArray(Charsets.UTF_8))
      val plain = cipher.doFinal(combined)

      promise.resolve(Base64.encodeToString(plain, Base64.NO_WRAP))
    } catch (_: Throwable) {
      promise.reject("DECRYPTION_OR_INTEGRITY_FAILED", "AES-256-GCM authentication failed.")
    } finally {
      keyBytes?.fill(0)
    }
  }

  private fun readKeySecurityLevel(secretKey: SecretKey): Pair<String, Boolean> {
    val factory = SecretKeyFactory.getInstance(secretKey.algorithm, "AndroidKeyStore")
    val keyInfo = factory.getKeySpec(secretKey, KeyInfo::class.java) as KeyInfo
    return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
      when (keyInfo.securityLevel) {
        KeyProperties.SECURITY_LEVEL_STRONGBOX -> "STRONGBOX" to true
        KeyProperties.SECURITY_LEVEL_TRUSTED_ENVIRONMENT -> "TRUSTED_ENVIRONMENT" to true
        KeyProperties.SECURITY_LEVEL_SOFTWARE -> "SOFTWARE" to false
        else -> "UNKNOWN" to false
      }
    } else {
      @Suppress("DEPRECATION")
      val insideHw = keyInfo.isInsideSecureHardware
      (if (insideHw) "TRUSTED_ENVIRONMENT" else "SOFTWARE") to insideHw
    }
  }

  @ReactMethod
  fun inspectHardwareKeystoreCapabilities(promise: Promise) {
    try {
      val pm = reactCtx.packageManager
      val hasHwKeystore = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
        pm.hasSystemFeature(PackageManager.FEATURE_HARDWARE_KEYSTORE)
      } else {
        true
      }
      val hasStrongBox = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
        pm.hasSystemFeature(PackageManager.FEATURE_STRONGBOX_KEYSTORE)
      } else {
        false
      }

      val ks = KeyStore.getInstance("AndroidKeyStore")
      ks.load(null)
      val probeAlias = "tp.security.v1.hw_probe_key"
      val existedBefore = ks.containsAlias(probeAlias)
      val probeKey: SecretKey = if (existedBefore) {
        ks.getKey(probeAlias, null) as SecretKey
      } else {
        val kg = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        val builder = KeyGenParameterSpec.Builder(
          probeAlias,
          KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
        )
          .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
          .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
          .setKeySize(256)
        var strongBoxKey: SecretKey? = null
        if (hasStrongBox && Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
          try {
            builder.setIsStrongBoxBacked(true)
            kg.init(builder.build())
            strongBoxKey = kg.generateKey()
          } catch (_: Throwable) {
            strongBoxKey = null
          }
        }
        strongBoxKey ?: run {
          val fallbackBuilder = KeyGenParameterSpec.Builder(
            probeAlias,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
          )
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
          kg.init(fallbackBuilder.build())
          kg.generateKey()
        }
      }
      val (probeLevel, probeInsideHw) = readKeySecurityLevel(probeKey)

      var ssCount = 0
      var ssLevel = "NONE_YET"
      var ssInsideHw = false
      val aliases = ks.aliases()
      while (aliases.hasMoreElements()) {
        val alias = aliases.nextElement()
        if (alias != probeAlias && (alias.contains("key_v1") || alias.contains("AES"))) {
          ssCount += 1
          try {
            val entryKey = ks.getKey(alias, null)
            if (entryKey is SecretKey) {
              val (lvl, hw) = readKeySecurityLevel(entryKey)
              ssLevel = lvl
              ssInsideHw = hw
            }
          } catch (_: Throwable) {
            // Skip non-SecretKey entries (e.g. legacy RSA PrivateKey).
          }
        }
      }

      val windowFlags = currentActivity?.window?.attributes?.flags ?: 0
      val flagSecureOn = (windowFlags and WindowManager.LayoutParams.FLAG_SECURE) != 0
      val bootCount = try {
        Settings.Global.getInt(reactCtx.contentResolver, Settings.Global.BOOT_COUNT, -1)
      } catch (_: Throwable) {
        -1
      }

      val result = Arguments.createMap().apply {
        putInt("apiLevel", Build.VERSION.SDK_INT)
        putInt("deviceBootCount", bootCount)
        putBoolean("hasHardwareKeystoreFeature", hasHwKeystore)
        putBoolean("hasStrongBoxFeature", hasStrongBox)
        putString("probeKeyAlias", probeAlias)
        putBoolean("probeKeyExistedBeforeCall", existedBefore)
        putString("probeSecurityLevel", probeLevel)
        putBoolean("probeInsideSecureHardware", probeInsideHw)
        putInt("secureStoreKeyAliasCount", ssCount)
        putString("secureStoreKeySecurityLevel", ssLevel)
        putBoolean("secureStoreKeyInsideSecureHardware", ssInsideHw)
        putBoolean("flagSecureEnabledOnWindow", flagSecureOn)
      }
      promise.resolve(result)
    } catch (_: Throwable) {
      promise.reject("KEYSTORE_INSPECT_ERROR", "Hardware keystore capability inspection failed.")
    }
  }
}
`;
}

function buildTravelPartnerCryptoPackageKt(packageName) {
  return `package ${packageName}

import com.facebook.react.ReactPackage
import com.facebook.react.bridge.NativeModule
import com.facebook.react.bridge.ReactApplicationContext
import com.facebook.react.uimanager.ViewManager

class TravelPartnerCryptoPackage : ReactPackage {
  override fun createNativeModules(reactContext: ReactApplicationContext): List<NativeModule> =
    listOf(TravelPartnerCryptoModule(reactContext))

  override fun createViewManagers(reactContext: ReactApplicationContext): List<ViewManager<*, *>> =
    emptyList()
}
`;
}

function injectCryptoPackageIntoMainApplication(contents) {
  if (contents.includes("TravelPartnerCryptoPackage()")) {
    return contents;
  }
  const returnPackagesRe = /(\n\s*return packages\b)/;
  const applyRe = /(PackageList\(this\)\.packages\.apply\s*\{)/;
  if (returnPackagesRe.test(contents)) {
    return contents.replace(
      returnPackagesRe,
      "\n            packages.add(TravelPartnerCryptoPackage())$1"
    );
  }
  if (applyRe.test(contents)) {
    return contents.replace(applyRe, "$1\n              add(TravelPartnerCryptoPackage())");
  }
  throw new Error("Could not locate PackageList(this).packages in MainApplication.kt");
}

function buildTravelPartnerHttpCachePolicyKt(androidPackage) {
  return `package ${androidPackage}

import android.app.Application
import com.facebook.react.modules.network.OkHttpClientProvider
import java.io.File

/** API offline state belongs only to the encrypted store, never an HTTP response cache. */
object TravelPartnerHttpCachePolicy {
  fun install(application: Application) {
    // Public application configuration of the locked RN client, not a vendor patch.
    OkHttpClientProvider.setOkHttpClientFactory {
      OkHttpClientProvider.createClientBuilder().cache(null).build()
    }
    removeLegacyCache(File(application.cacheDir.canonicalFile, "http-cache"))
  }

  private fun removeLegacyCache(root: File) {
    // Fail before JS/network bootstrap if legacy plaintext cannot be removed safely.
    fun remove(entry: File) {
      check(entry.canonicalFile == entry.absoluteFile &&
        (entry == root || entry.path.startsWith(root.path + File.separator))) {
        "Unsafe legacy HTTP cache path"
      }
      if (!entry.exists()) return
      if (entry.isDirectory) {
        val children = checkNotNull(entry.listFiles()) { "Legacy HTTP cache is inaccessible" }
        children.forEach { remove(it) }
      }
      check(entry.delete() || !entry.exists()) { "Legacy HTTP cache could not be removed" }
    }
    remove(root)
  }
}
`;
}

function injectHttpCachePolicyIntoMainApplication(contents) {
  if (contents.includes("TravelPartnerHttpCachePolicy.install(this)")) return contents;
  const onCreate = /override\s+fun\s+onCreate\(\)\s*\{\s*super\.onCreate\(\)/;
  if (!onCreate.test(contents)) {
    throw new Error("Could not locate Application.onCreate before network bootstrap");
  }
  return contents.replace(onCreate, "$&\n    TravelPartnerHttpCachePolicy.install(this)");
}

function withAndroidSecurityHardening(config, options = {}) {
  assertSafePublicAuthEnv(process.env);
  const allowDebugLoopbackCleartext = resolveAllowDebugLoopbackCleartext(options, process.env);
  const androidPackage =
    (config.android && typeof config.android.package === "string" && config.android.package) ||
    "com.travelpartner.mobile";

  // 1. Enable native SQLCipher in expo-sqlite (`expo.sqlite.useSQLCipher=true` in gradle.properties).
  config = withGradleProperties(config, (modConfig) => {
    modConfig.modResults = AndroidConfig.BuildProperties.updateAndroidBuildProperty(
      modConfig.modResults,
      "expo.sqlite.useSQLCipher",
      "true"
    );
    return modConfig;
  });

  // 2. Enforce strict AndroidManifest backup exclusion and always bind networkSecurityConfig
  //    to `@xml/tp_network_security_config` (strict no-cleartext in main/release).
  config = withAndroidManifest(config, (modConfig) => {
    const mainApp = AndroidConfig.Manifest.getMainApplicationOrThrow(modConfig.modResults);
    mainApp.$["android:allowBackup"] = "false";
    mainApp.$["android:fullBackupContent"] = "@xml/tp_backup_rules";
    mainApp.$["android:dataExtractionRules"] = "@xml/tp_data_extraction_rules";
    mainApp.$["android:networkSecurityConfig"] = "@xml/tp_network_security_config";
    delete mainApp.$["android:usesCleartextTraffic"];
    return modConfig;
  });

  // 3. Write XML security resources, debug-only loopback overlay (gated to local env),
  //    scrub debug manifest global cleartext, and emit TravelPartnerCryptoModule.kt.
  config = withDangerousMod(config, [
    "android",
    async (modConfig) => {
      const androidRoot = modConfig.modRequest.platformProjectRoot;
      const mainXmlDir = path.join(androidRoot, "app", "src", "main", "res", "xml");
      fs.mkdirSync(mainXmlDir, { recursive: true });
      fs.writeFileSync(path.join(mainXmlDir, "tp_backup_rules.xml"), TP_BACKUP_RULES_XML, "utf-8");
      fs.writeFileSync(
        path.join(mainXmlDir, "tp_data_extraction_rules.xml"),
        TP_DATA_EXTRACTION_RULES_XML,
        "utf-8"
      );
      fs.writeFileSync(
        path.join(mainXmlDir, "tp_network_security_config.xml"),
        TP_RELEASE_NETWORK_SECURITY_CONFIG_XML,
        "utf-8"
      );

      const debugXmlDir = path.join(androidRoot, "app", "src", "debug", "res", "xml");
      const debugNetCfgPath = path.join(debugXmlDir, "tp_network_security_config.xml");
      if (allowDebugLoopbackCleartext) {
        fs.mkdirSync(debugXmlDir, { recursive: true });
        fs.writeFileSync(debugNetCfgPath, TP_DEBUG_NETWORK_SECURITY_CONFIG_XML, "utf-8");
      } else if (fs.existsSync(debugNetCfgPath)) {
        fs.unlinkSync(debugNetCfgPath);
      }

      // Strip Expo/RN template debug manifest global `usesCleartextTraffic="true"` so cleartext
      // is never allowed globally even in debug builds.
      const debugManifestPath = path.join(androidRoot, "app", "src", "debug", "AndroidManifest.xml");
      if (fs.existsSync(debugManifestPath)) {
        const debugManifest = fs.readFileSync(debugManifestPath, "utf-8");
        const scrubbed = debugManifest
          .replace(/\s+android:usesCleartextTraffic="true"/g, "")
          .replace(/\s+tools:replace="android:usesCleartextTraffic"/g, "");
        if (scrubbed !== debugManifest) {
          fs.writeFileSync(debugManifestPath, scrubbed, "utf-8");
        }
      }

      const pkgSegments = androidPackage.split(".").filter(Boolean);
      const pkgDir = path.join(androidRoot, "app", "src", "main", "java", ...pkgSegments);
      fs.mkdirSync(pkgDir, { recursive: true });
      fs.writeFileSync(
        path.join(pkgDir, "TravelPartnerCryptoModule.kt"),
        buildTravelPartnerCryptoModuleKt(androidPackage),
        "utf-8"
      );
      fs.writeFileSync(
        path.join(pkgDir, "TravelPartnerCryptoPackage.kt"),
        buildTravelPartnerCryptoPackageKt(androidPackage),
        "utf-8"
      );
      fs.writeFileSync(
        path.join(pkgDir, "TravelPartnerHttpCachePolicy.kt"),
        buildTravelPartnerHttpCachePolicyKt(androidPackage),
        "utf-8"
      );
      return modConfig;
    },
  ]);

  // 4. Enforce FLAG_SECURE and RN 0.76 live fontScale Fabric cache invalidation in MainActivity.kt.
  config = withMainActivity(config, (modConfig) => {
    modConfig.modResults.contents = injectSecurityIntoMainActivity(modConfig.modResults.contents);
    return modConfig;
  });

  // 5. Register production TravelPartnerCryptoPackage in MainApplication.kt.
  config = withMainApplication(config, (modConfig) => {
    modConfig.modResults.contents = injectCryptoPackageIntoMainApplication(
      modConfig.modResults.contents
    );
    modConfig.modResults.contents = injectHttpCachePolicyIntoMainApplication(
      modConfig.modResults.contents
    );
    return modConfig;
  });

  return config;
}

module.exports = withAndroidSecurityHardening;
module.exports.TP_BACKUP_RULES_XML = TP_BACKUP_RULES_XML;
module.exports.TP_DATA_EXTRACTION_RULES_XML = TP_DATA_EXTRACTION_RULES_XML;
module.exports.TP_RELEASE_NETWORK_SECURITY_CONFIG_XML = TP_RELEASE_NETWORK_SECURITY_CONFIG_XML;
module.exports.TP_DEBUG_NETWORK_SECURITY_CONFIG_XML = TP_DEBUG_NETWORK_SECURITY_CONFIG_XML;
module.exports.buildTravelPartnerCryptoModuleKt = buildTravelPartnerCryptoModuleKt;
module.exports.buildTravelPartnerCryptoPackageKt = buildTravelPartnerCryptoPackageKt;
module.exports.injectSecurityIntoMainActivity = injectSecurityIntoMainActivity;
module.exports.injectCryptoPackageIntoMainApplication = injectCryptoPackageIntoMainApplication;
module.exports.resolveAllowDebugLoopbackCleartext = resolveAllowDebugLoopbackCleartext;
module.exports.buildTravelPartnerHttpCachePolicyKt = buildTravelPartnerHttpCachePolicyKt;
module.exports.injectHttpCachePolicyIntoMainApplication = injectHttpCachePolicyIntoMainApplication;
