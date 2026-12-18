import fs from "node:fs";
import os from "node:os";
import path from "node:path";
const { verifyLockedSdk } = require("../scripts/verify-locked-sdk.cjs");
const { injectSourceBuild } = require("../plugins/withLockedSdkSourceBuild.cjs");

describe("approved locked SDK source integration", () => {
  it("accepts the actual patched sources and rejects an unpatched source, version or patch drift", () => {
    const mobile = path.resolve(__dirname, "..");
    const verified = verifyLockedSdk();
    expect(verified.packages.map((p: { version: string }) => p.version)).toEqual(["0.76.9", "2.2.3"]);
    const temp = fs.mkdtempSync(path.join(os.tmpdir(), "tp-sdk-guard-test-"));
    try {
      const copied = new Set<string>(["patches/locked-sdk-guards.json"]);
      for (const pkg of verified.packages) {
        copied.add(pkg.patch); copied.add(`node_modules/${pkg.name}/package.json`);
        for (const file of pkg.files) copied.add(`node_modules/${pkg.name}/${file.path}`);
      }
      for (const rel of Object.keys(verified.react_native_build_source_sha256)) copied.add(`node_modules/react-native/${rel}`);
      for (const rel of copied) {
        const destination = path.join(temp, rel); fs.mkdirSync(path.dirname(destination), { recursive: true });
        fs.copyFileSync(path.join(mobile, rel), destination);
      }
      expect(() => verifyLockedSdk(temp)).not.toThrow();
      const source = path.join(temp, "node_modules/react-native", verified.packages[0].files[0].path);
      const original = fs.readFileSync(source); fs.appendFileSync(source, "\n// unexpected source\n");
      expect(() => verifyLockedSdk(temp)).toThrow("source drift"); fs.writeFileSync(source, original);
      const packagePath = path.join(temp, "node_modules/react-native/package.json");
      const packageOriginal = fs.readFileSync(packagePath); fs.writeFileSync(packagePath, JSON.stringify({ version: "0.77.0" }));
      expect(() => verifyLockedSdk(temp)).toThrow("version"); fs.writeFileSync(packagePath, packageOriginal);
      fs.appendFileSync(path.join(temp, verified.packages[0].patch), "\n// drift\n");
      expect(() => verifyLockedSdk(temp)).toThrow("Unexpected SDK patch");
    } finally { fs.rmSync(temp, { recursive: true, force: true }); }
  });
  it("reproduces the exact source substitution after clean prebuild and rejects changed settings", () => {
    const initial = "include ':app'\n"; const once = injectSourceBuild(initial);
    expect(once).toContain("project(':packages:react-native:ReactAndroid')");
    expect(once).not.toContain("substitute(module('com.facebook.react:hermes-android'))");
    expect(injectSourceBuild(once)).toBe(once);
    expect(() => injectSourceBuild(once.replace("react-android", "wrong-react-android"))).toThrow("settings drift");
  });
});
