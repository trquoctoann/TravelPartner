import { spawnSync } from "node:child_process";
import fs from "node:fs/promises";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const MOBILE_ROOT = path.resolve(__dirname, "..");
const require = createRequire(import.meta.url);
const { assertSafePublicAuthEnv } = require("./validate-public-auth-env.cjs");

async function main() {
  assertSafePublicAuthEnv(process.env, { requireInNonLocal: true });
  const outputDir = await fs.mkdtemp(path.join(os.tmpdir(), "tp-android-bundle-"));
  const expoCliPath = path.join(MOBILE_ROOT, "node_modules", "expo", "bin", "cli");

  try {
    const result = spawnSync(
      process.execPath,
      [expoCliPath, "export", "--platform", "android", "--output-dir", outputDir],
      {
        cwd: MOBILE_ROOT,
        stdio: "inherit",
        env: {
          ...process.env,
          EXPO_NO_TELEMETRY: "1",
        },
      }
    );

    if (result.error) {
      throw result.error;
    }
    if (result.status !== 0) {
      // Throw instead of calling process.exit() inside try so finally always cleans up outputDir.
      throw new Error(`Expo Android export failed with exit code ${result.status ?? 1}.`);
    }

    const metadataPath = path.join(outputDir, "metadata.json");
    const metadataRaw = await fs.readFile(metadataPath, "utf-8");
    const metadata = JSON.parse(metadataRaw);
    const androidBundleRel = metadata?.fileMetadata?.android?.bundle;
    if (typeof androidBundleRel !== "string" || !androidBundleRel) {
      throw new Error(`Android bundle entry missing from ${metadataPath}`);
    }
    const bundleStat = await fs.stat(path.join(outputDir, androidBundleRel));
    if (bundleStat.size <= 0) {
      throw new Error(`Android bundle is empty: ${androidBundleRel}`);
    }
    console.log(
      `Android JS bundle export succeeded (${androidBundleRel}, ${bundleStat.size} bytes).`
    );
  } finally {
    await fs.rm(outputDir, { recursive: true, force: true });
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
