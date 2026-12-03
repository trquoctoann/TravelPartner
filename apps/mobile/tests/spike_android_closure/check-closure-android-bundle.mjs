/**
 * Isolated Metro Android bundle check for the physical Android closure harness.
 *
 * Usage:
 *   node apps/mobile/tests/spike_android_closure/check-closure-android-bundle.mjs
 *
 * Runs Metro with Expo's real Android config (`@expo/metro-config`) targeting
 * `tests/spike_android_closure/nativeHarnessEntry.ts` (platform=android, dev=false) into a
 * temporary file, verifying the native closure harness and all of its shared imports bundle
 * cleanly for Android without any `node:*` built-in imports and without touching production
 * `apps/mobile/app/`, `apps/mobile/src/`, or the production Android JS bundle.
 */

import fsSync from "node:fs";
import fs from "node:fs/promises";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const MOBILE_ROOT = fsSync.realpathSync.native(path.resolve(__dirname, "../.."));
const HARNESS_ENTRY = fsSync.realpathSync.native(path.join(__dirname, "nativeHarnessEntry.ts"));
const requireFromMobile = createRequire(path.join(MOBILE_ROOT, "package.json"));

async function main() {
  const Metro = requireFromMobile("metro");
  const { getDefaultConfig } = requireFromMobile("@expo/metro-config");

  const tempDir = await fs.mkdtemp(path.join(os.tmpdir(), "tp-closure-harness-bundle-"));
  const bundleOutPath = path.join(tempDir, "nativeHarnessEntry.android.bundle.js");

  try {
    process.chdir(MOBILE_ROOT);
    const config = getDefaultConfig(MOBILE_ROOT);
    config.projectRoot = MOBILE_ROOT;
    config.watchFolders = [MOBILE_ROOT];
    config.reporter = { update() {} };
    const result = await Metro.runBuild(config, {
      entry: `./${path.relative(MOBILE_ROOT, HARNESS_ENTRY).replace(/\\/g, "/")}`,
      platform: "android",
      dev: false,
      minify: false,
      out: bundleOutPath,
    });

    const code =
      typeof result?.code === "string"
        ? result.code
        : await fs.readFile(bundleOutPath, "utf-8");

    if (!code || code.length < 1000) {
      throw new Error(`Bundled native closure harness output is unexpectedly small (${code.length} bytes).`);
    }

    // Confirm key native closure harness symbols are genuinely present in the Android bundle.
    for (const symbol of [
      "ExpoSecureStoreKeyVault",
      "ExpoSqlCipherAdapter",
      "ExpoEncryptedFileVault",
      "SyncStore",
      "redactMobileLogPayload",
      "sha256HexPure",
      "computeAdaptiveClosureLayout",
      "insertSoftBreakOpportunities",
    ]) {
      if (!code.includes(symbol)) {
        throw new Error(`Expected symbol ${symbol} missing from Android closure harness bundle.`);
      }
    }

    // Confirm zero Node.js built-in require/import statements leaked into the Android bundle.
    const forbiddenNodeImport = /require\(\s*["']node:[^"']+["']\s*\)/.exec(code);
    if (forbiddenNodeImport) {
      throw new Error(
        `Android closure harness bundle still references a Node built-in: ${forbiddenNodeImport[0]}`
      );
    }

    console.log(
      `Isolated Android closure harness Metro bundle succeeded (${code.length} bytes, platform=android, 0 node:* built-ins).`
    );
  } finally {
    await fs.rm(tempDir, { recursive: true, force: true });
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
