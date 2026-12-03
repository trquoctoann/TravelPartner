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
  withDangerousMod,
  withGradleProperties,
  withMainActivity,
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

function injectFlagSecureIntoMainActivity(contents) {
  let updated = contents;
  if (!updated.includes("import android.view.WindowManager")) {
    updated = updated.replace(
      /^(package\s+[^\r\n]+\r?\n)/m,
      "$1\nimport android.view.WindowManager\n"
    );
  }
  const flagLine =
    "    window.setFlags(WindowManager.LayoutParams.FLAG_SECURE, WindowManager.LayoutParams.FLAG_SECURE)";
  if (!updated.includes("WindowManager.LayoutParams.FLAG_SECURE")) {
    const superOnCreateRe = /(super\.onCreate\([^\r\n]*\))/;
    if (superOnCreateRe.test(updated)) {
      updated = updated.replace(superOnCreateRe, `$1\n${flagLine}`);
    } else {
      throw new Error("Could not locate super.onCreate(...) in MainActivity to inject FLAG_SECURE.");
    }
  }
  return updated;
}

function withAndroidClosureSecurity(config, options = {}) {
  const allowDebugLoopbackCleartext = options.allowDebugLoopbackCleartext ?? true;

  // 1. Enable native SQLCipher in expo-sqlite (`expo.sqlite.useSQLCipher=true` in gradle.properties).
  config = withGradleProperties(config, (modConfig) => {
    modConfig.modResults = AndroidConfig.BuildProperties.updateAndroidBuildProperty(
      modConfig.modResults,
      "expo.sqlite.useSQLCipher",
      "true"
    );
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

  return config;
}

module.exports = withAndroidClosureSecurity;
module.exports.TP_BACKUP_RULES_XML = TP_BACKUP_RULES_XML;
module.exports.TP_DATA_EXTRACTION_RULES_XML = TP_DATA_EXTRACTION_RULES_XML;
module.exports.TP_DEBUG_NETWORK_SECURITY_CONFIG_XML = TP_DEBUG_NETWORK_SECURITY_CONFIG_XML;
module.exports.injectFlagSecureIntoMainActivity = injectFlagSecureIntoMainActivity;
