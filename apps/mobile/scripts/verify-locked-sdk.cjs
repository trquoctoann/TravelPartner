"use strict";
const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const root = path.resolve(__dirname, "..");
const hash = bytes => crypto.createHash("sha256").update(bytes).digest("hex");

function verifyLockedSdk(mobileRoot = root) {
  const manifestPath = path.join(mobileRoot, "patches/locked-sdk-guards.json");
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  if (manifest.schema_version !== 1) throw new Error("Unsupported locked SDK guard schema");
  for (const pkg of manifest.packages) {
    const installed = path.join(mobileRoot, "node_modules", pkg.name);
    if (JSON.parse(fs.readFileSync(path.join(installed, "package.json"), "utf8")).version !== pkg.version) {
      throw new Error(`Unexpected locked SDK version: ${pkg.name}`);
    }
    const patch = fs.readFileSync(path.join(mobileRoot, pkg.patch), "utf8").replace(/\r\n/g, "\n");
    if (hash(patch) !== pkg.patch_sha256_lf) throw new Error(`Unexpected SDK patch: ${pkg.patch}`);
    for (const file of pkg.files) {
      if (hash(fs.readFileSync(path.join(installed, file.path))) !== file.patched_sha256) {
        throw new Error(`SDK guard missing or source drift: ${pkg.name}/${file.path}. Run the frozen pnpm install; do not emit an APK.`);
      }
    }
  }
  for (const [relative, expected] of Object.entries(manifest.react_native_build_source_sha256)) {
    if (hash(fs.readFileSync(path.join(mobileRoot, "node_modules/react-native", relative))) !== expected) {
      throw new Error(`Locked React Android build definition drift: ${relative}`);
    }
  }
  return { manifest_sha256: hash(fs.readFileSync(manifestPath)), ...manifest };
}
module.exports = { verifyLockedSdk };
if (require.main === module) {
  const result = verifyLockedSdk();
  console.log(`Verified ${result.packages.length} locked SDK patches and source-build definitions.`);
}
