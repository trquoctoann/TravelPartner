/** ADR-009 process-local RAM bridge; preserves the existing Fabric font-cache reload. */
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const { withDangerousMod, withMainActivity, withMainApplication } = require("expo/config-plugins");
function injectActivity(source) {
  const from = 'host.reload("System fontScale changed")';
  const to = 'TravelPartnerDraftCheckpoint.requestFontReload(this, host)';
  if (source.includes(to)) return source;
  if (!source.includes(from)) throw new Error("The accepted font reload hook is missing; refusing an unsafe replacement.");
  return source.replace(from, to);
}
function injectApplication(source) {
  if (source.includes("TravelPartnerDraftPackage()")) return source;
  if (/\n\s*return packages\b/.test(source)) return source.replace(/(\n\s*return packages\b)/, "\n            packages.add(TravelPartnerDraftPackage())$1");
  if (/PackageList\(this\)\.packages\.apply\s*\{/.test(source)) return source.replace(/(PackageList\(this\)\.packages\.apply\s*\{)/, "$1\n        add(TravelPartnerDraftPackage())");
  throw new Error("Cannot register the process-local draft bridge.");
}
function withAndroidDraftCheckpoint(config) {
  config = withMainActivity(config, c => { c.modResults.contents = injectActivity(c.modResults.contents); return c; });
  config = withMainApplication(config, c => { c.modResults.contents = injectApplication(c.modResults.contents); return c; });
  return withDangerousMod(config, ["android", async c => {
    const pkg = c.android?.package;
    if (!pkg || !/^[A-Za-z][\w]*(\.[A-Za-z][\w]*)+$/.test(pkg)) throw new Error("Invalid Android application package.");
    const target = path.join(c.modRequest.platformProjectRoot, "app/src/main/java", ...pkg.split("."));
    fs.mkdirSync(target, { recursive: true });
    for (const name of ["TravelPartnerDraftCheckpoint.kt", "TravelPartnerDraftModule.kt"]) {
      const template = fs.readFileSync(path.join(__dirname, "../native/drafts", name), "utf8");
      fs.writeFileSync(path.join(target, name), template.replace("__PACKAGE__", pkg));
    }
    return c;
  }]);
}
module.exports = withAndroidDraftCheckpoint;
module.exports.injectActivity = injectActivity;
module.exports.injectApplication = injectApplication;
