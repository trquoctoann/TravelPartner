/**
 * Isolated Expo Config Plugin for the Physical Android Closure Batch
 * (`ARCH-01` + `OFFSEC-01` + `DOC-00`).
 *
 * Applied ONLY during isolated native closure builds — never registered in production
 * `apps/mobile/app.json` until physical-device verification passes and ADRs are accepted.
 *
 * Enforces:
 * 1. Native SQLCipher in `expo-sqlite` (`expo.sqlite.useSQLCipher=true` in `gradle.properties`).
 * 2. Strict OS backup exclusion (`android:allowBackup="false"`, `tp_backup_rules.xml`, and
 *    Android 12+ `tp_data_extraction_rules.xml` disabling cloud backup and device transfer),
 *    disabling `expo-secure-store`'s default backup rules so they do not conflict.
 * 3. Debug-only loopback `networkSecurityConfig` permitting cleartext HTTP strictly for
 *    `127.0.0.1` / `localhost` (`adb reverse tcp:8000`) while denying cleartext globally.
 * 4. `WindowManager.LayoutParams.FLAG_SECURE` in `MainActivity.kt` to prevent OS app-switcher
 *    thumbnail leaks and screen capture on sensitive Vault screens.
 */

"use strict";

const fs = require("node:fs");
const path = require("node:path");
const {
  AndroidConfig,
  withAndroidManifest,
  withAppBuildGradle,
  withDangerousMod,
  withGradleProperties,
  withMainActivity,
  withMainApplication,
} = require("expo/config-plugins");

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

const TP_DEBUG_NETWORK_SECURITY_CONFIG_XML = `<?xml version="1.0" encoding="utf-8"?>
<network-security-config>
    <base-config cleartextTrafficPermitted="false" />
    <domain-config cleartextTrafficPermitted="true">
        <domain includeSubdomains="false">127.0.0.1</domain>
        <domain includeSubdomains="false">localhost</domain>
    </domain-config>
</network-security-config>
`;

function ensureKotlinImport(contents, importStmt) {
  if (contents.includes(importStmt)) {
    return contents;
  }
  return contents.replace(/^(package\s+[^\r\n]+\r?\n)/m, `$1${importStmt}\n`);
}

function injectFlagSecureIntoMainActivity(contents) {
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

const CLOSURE_CRYPTO_MODULE_KT = `package com.travelpartner.mobile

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

class ClosureCryptoModule(
  private val reactCtx: ReactApplicationContext
) : ReactContextBaseJavaModule(reactCtx) {

  private val secureRandom = SecureRandom()

  override fun getName(): String = "ClosureCrypto"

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
    } catch (err: Throwable) {
      promise.reject("CRYPTO_ERROR", err.message)
    }
  }

  @ReactMethod
  fun encryptAes256GcmBase64(keyB64: String, plaintextB64: String, aad: String, promise: Promise) {
    try {
      val keyBytes = Base64.decode(keyB64, Base64.DEFAULT)
      val plainBytes = Base64.decode(plaintextB64, Base64.DEFAULT)
      val iv = ByteArray(12)
      secureRandom.nextBytes(iv)

      val cipher = Cipher.getInstance("AES/GCM/NoPadding")
      cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(keyBytes, "AES"), GCMParameterSpec(128, iv))
      cipher.updateAAD(aad.toByteArray(Charsets.UTF_8))
      val out = cipher.doFinal(plainBytes)

      // Wire format parity with NodeHostAeadCipher: [0x01][12B IV][16B tag][ciphertext]
      val tagOffset = out.size - 16
      val ciphertext = out.copyOfRange(0, tagOffset)
      val tag = out.copyOfRange(tagOffset, out.size)
      val envelope = ByteArray(1 + 12 + 16 + ciphertext.size)
      envelope[0] = 0x01
      System.arraycopy(iv, 0, envelope, 1, 12)
      System.arraycopy(tag, 0, envelope, 13, 16)
      System.arraycopy(ciphertext, 0, envelope, 29, ciphertext.size)
      keyBytes.fill(0)
      plainBytes.fill(0)

      promise.resolve(Base64.encodeToString(envelope, Base64.NO_WRAP))
    } catch (err: Throwable) {
      promise.reject("CRYPTO_ERROR", "AES-256-GCM encryption failed.")
    }
  }

  @ReactMethod
  fun decryptAes256GcmBase64(keyB64: String, envelopeB64: String, aad: String, promise: Promise) {
    try {
      val keyBytes = Base64.decode(keyB64, Base64.DEFAULT)
      val envelope = Base64.decode(envelopeB64, Base64.DEFAULT)
      if (envelope.size < 29 || envelope[0] != 0x01.toByte()) {
        keyBytes.fill(0)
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
      keyBytes.fill(0)

      promise.resolve(Base64.encodeToString(plain, Base64.NO_WRAP))
    } catch (err: Throwable) {
      promise.reject("DECRYPTION_OR_INTEGRITY_FAILED", "AES-256-GCM authentication failed.")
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
      val probeAlias = "tp.closure.v1.hw_probe_key"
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

      // Also inspect actual expo-secure-store key entries stored inside AndroidKeyStore.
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
    } catch (err: Throwable) {
      promise.reject("KEYSTORE_INSPECT_ERROR", err.message)
    }
  }
}
`;

const CLOSURE_CRYPTO_PACKAGE_KT = `package com.travelpartner.mobile

import com.facebook.react.ReactPackage
import com.facebook.react.bridge.NativeModule
import com.facebook.react.bridge.ReactApplicationContext
import com.facebook.react.uimanager.ViewManager

class ClosureCryptoPackage : ReactPackage {
  override fun createNativeModules(reactContext: ReactApplicationContext): List<NativeModule> =
    listOf(ClosureCryptoModule(reactContext))

  override fun createViewManagers(reactContext: ReactApplicationContext): List<ViewManager<*, *>> =
    emptyList()
}
`;

function injectClosurePackageIntoMainApplication(contents) {
  let updated = contents;
  if (!updated.includes("ClosureCryptoPackage()")) {
    const returnPackagesRe = /(\n\s*return packages\b)/;
    const applyRe = /(PackageList\(this\)\.packages\.apply\s*\{)/;
    if (returnPackagesRe.test(updated)) {
      updated = updated.replace(
        returnPackagesRe,
        "\n            packages.add(ClosureCryptoPackage())$1"
      );
    } else if (applyRe.test(updated)) {
      updated = updated.replace(applyRe, "$1\n              add(ClosureCryptoPackage())");
    } else {
      throw new Error("Could not locate PackageList(this).packages in MainApplication.kt");
    }
  }
  // Force embedded `assets/index.android.bundle` boot without Metro while keeping debuggable=true.
  updated = updated.replace(
    /override fun getUseDeveloperSupport\(\): Boolean = BuildConfig\.DEBUG/,
    "override fun getUseDeveloperSupport(): Boolean = false"
  );
  return updated;
}

function patchAppBuildGradleForEmbeddedClosure(contents, entryFileRelPath) {
  let updated = contents;
  if (!updated.includes("debuggableVariants = []")) {
    const reactBlockRe = /(react\s*\{)/;
    if (!reactBlockRe.test(updated)) {
      throw new Error("Could not locate react { block in android/app/build.gradle");
    }
    updated = updated.replace(
      reactBlockRe,
      `$1\n    // Isolated closure APK: embed JS bundle inside debuggable APK for Wi-Fi-off cold starts.\n    debuggableVariants = []`
    );
  }
  const entryLine = `    entryFile = file("${entryFileRelPath}")`;
  if (/entryFile\s*=/.test(updated)) {
    updated = updated.replace(/^\s*entryFile\s*=.*$/m, entryLine);
  } else {
    updated = updated.replace(/(react\s*\{)/, `$1\n${entryLine}`);
  }
  return updated;
}

function withAndroidClosureSecurity(config, options = {}) {
  const allowDebugLoopbackCleartext = options.allowDebugLoopbackCleartext ?? true;
  const embedClosureApp = options.embedClosureApp ?? false;
  const abiFilter = options.abiFilter ?? null;
  const closureEntryRelPath =
    options.closureEntryRelPath ?? "../../tests/spike_android_closure/closureAppEntry.ts";

  // 1. Enable native SQLCipher in expo-sqlite (`expo.sqlite.useSQLCipher=true` in gradle.properties).
  config = withGradleProperties(config, (modConfig) => {
    modConfig.modResults = AndroidConfig.BuildProperties.updateAndroidBuildProperty(
      modConfig.modResults,
      "expo.sqlite.useSQLCipher",
      "true"
    );
    if (abiFilter) {
      modConfig.modResults = AndroidConfig.BuildProperties.updateAndroidBuildProperty(
        modConfig.modResults,
        "reactNativeArchitectures",
        abiFilter
      );
    }
    return modConfig;
  });

  // 2. Enforce strict AndroidManifest backup exclusion (superseding expo-secure-store defaults)
  //    and debug-only loopback network config.
  config = withAndroidManifest(config, (modConfig) => {
    const mainApp = AndroidConfig.Manifest.getMainApplicationOrThrow(modConfig.modResults);
    mainApp.$["android:allowBackup"] = "false";
    mainApp.$["android:fullBackupContent"] = "@xml/tp_backup_rules";
    mainApp.$["android:dataExtractionRules"] = "@xml/tp_data_extraction_rules";
    delete mainApp.$["android:usesCleartextTraffic"];
    if (allowDebugLoopbackCleartext) {
      mainApp.$["android:networkSecurityConfig"] = "@xml/tp_debug_network_security_config";
    } else {
      delete mainApp.$["android:networkSecurityConfig"];
    }
    return modConfig;
  });

  // 4. Write backup exclusion XML and debug-only loopback network security config resources.
  config = withDangerousMod(config, [
    "android",
    async (modConfig) => {
      const xmlDir = path.join(
        modConfig.modRequest.platformProjectRoot,
        "app",
        "src",
        "main",
        "res",
        "xml"
      );
      fs.mkdirSync(xmlDir, { recursive: true });
      fs.writeFileSync(path.join(xmlDir, "tp_backup_rules.xml"), TP_BACKUP_RULES_XML, "utf-8");
      fs.writeFileSync(
        path.join(xmlDir, "tp_data_extraction_rules.xml"),
        TP_DATA_EXTRACTION_RULES_XML,
        "utf-8"
      );
      if (allowDebugLoopbackCleartext) {
        fs.writeFileSync(
          path.join(xmlDir, "tp_debug_network_security_config.xml"),
          TP_DEBUG_NETWORK_SECURITY_CONFIG_XML,
          "utf-8"
        );
      }
      // Also strip Expo/RN template's debug-manifest global `usesCleartextTraffic="true"` so
      // loopback cleartext is permitted ONLY via `tp_debug_network_security_config.xml`.
      const debugManifestPath = path.join(
        modConfig.modRequest.platformProjectRoot,
        "app",
        "src",
        "debug",
        "AndroidManifest.xml"
      );
      if (fs.existsSync(debugManifestPath)) {
        const debugManifest = fs.readFileSync(debugManifestPath, "utf-8");
        const scrubbed = debugManifest
          .replace(/\s+android:usesCleartextTraffic="true"/g, "")
          .replace(/\s+tools:replace="android:usesCleartextTraffic"/g, "");
        if (scrubbed !== debugManifest) {
          fs.writeFileSync(debugManifestPath, scrubbed, "utf-8");
        }
      }
      if (embedClosureApp) {
        const pkgDir = path.join(
          modConfig.modRequest.platformProjectRoot,
          "app",
          "src",
          "main",
          "java",
          "com",
          "travelpartner",
          "mobile"
        );
        fs.mkdirSync(pkgDir, { recursive: true });
        fs.writeFileSync(
          path.join(pkgDir, "ClosureCryptoModule.kt"),
          CLOSURE_CRYPTO_MODULE_KT,
          "utf-8"
        );
        fs.writeFileSync(
          path.join(pkgDir, "ClosureCryptoPackage.kt"),
          CLOSURE_CRYPTO_PACKAGE_KT,
          "utf-8"
        );
      }
      return modConfig;
    },
  ]);

  // 5. Enforce FLAG_SECURE in MainActivity.kt for app-switcher thumbnail and screen privacy.
  config = withMainActivity(config, (modConfig) => {
    modConfig.modResults.contents = injectFlagSecureIntoMainActivity(
      modConfig.modResults.contents
    );
    return modConfig;
  });

  if (embedClosureApp) {
    config = withMainApplication(config, (modConfig) => {
      modConfig.modResults.contents = injectClosurePackageIntoMainApplication(
        modConfig.modResults.contents
      );
      return modConfig;
    });

    config = withAppBuildGradle(config, (modConfig) => {
      modConfig.modResults.contents = patchAppBuildGradleForEmbeddedClosure(
        modConfig.modResults.contents,
        closureEntryRelPath
      );
      return modConfig;
    });
  }

  return config;
}

module.exports = withAndroidClosureSecurity;
module.exports.TP_BACKUP_RULES_XML = TP_BACKUP_RULES_XML;
module.exports.TP_DATA_EXTRACTION_RULES_XML = TP_DATA_EXTRACTION_RULES_XML;
module.exports.TP_DEBUG_NETWORK_SECURITY_CONFIG_XML = TP_DEBUG_NETWORK_SECURITY_CONFIG_XML;
module.exports.injectFlagSecureIntoMainActivity = injectFlagSecureIntoMainActivity;
