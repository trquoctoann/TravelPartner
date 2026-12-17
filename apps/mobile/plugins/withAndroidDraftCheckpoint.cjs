/** ADR-009 process-local RAM bridge; preserves the existing Fabric font-cache reload. */
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const { AndroidConfig, withAndroidManifest, withDangerousMod, withMainActivity, withMainApplication } = require("expo/config-plugins");
const {injectSecurityIntoMainActivity}=require("./withAndroidSecurityHardening.cjs");
function injectActivity(source) {
  const from = 'host.reload("System fontScale changed")';
  const to = 'TravelPartnerDraftCheckpoint.requestFontReload(this, host)';
  if (!source.includes(to)&&!source.includes(from)) throw new Error("The accepted font reload hook is missing; refusing an unsafe replacement.");
  let result=source.includes(to)?source:source.replace(from, to);
  if(!result.includes("TravelPartnerDraftCheckpoint.bindActivity(this)")) {
    const secure="window.setFlags(WindowManager.LayoutParams.FLAG_SECURE, WindowManager.LayoutParams.FLAG_SECURE)";
    if(!result.includes(secure))throw new Error("Cannot bind the draft editor before the secure Activity exists.");
    result=result.replace(secure,secure+"\n    TravelPartnerDraftCheckpoint.bindActivity(this)");
  }
  return result;
}
function injectApplication(source) {
  if (source.includes("TravelPartnerDraftPackage()")) return source;
  if (/\n\s*return packages\b/.test(source)) return source.replace(/(\n\s*return packages\b)/, "\n            packages.add(TravelPartnerDraftPackage())$1");
  if (/PackageList\(this\)\.packages\.apply\s*\{/.test(source)) return source.replace(/(PackageList\(this\)\.packages\.apply\s*\{)/, "$1\n        add(TravelPartnerDraftPackage())");
  throw new Error("Cannot register the process-local draft bridge.");
}
function withAndroidDraftCheckpoint(config) {
  config = withAndroidManifest(config, c => {
    const activity = AndroidConfig.Manifest.getMainActivityOrThrow(c.modResults);
    retainEditorForFontCapture(activity);
    return c;
  });
  // Expo composes native mods in reverse registration order. Apply the accepted idempotent
  // hardening helper before wrapping its hook; the security plugin may run after this mod.
  config = withMainActivity(config, c => { c.modResults.contents = injectComposedActivity(c.modResults.contents); return c; });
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
function injectComposedActivity(source){return injectActivity(injectSecurityIntoMainActivity(source));}
module.exports.injectComposedActivity=injectComposedActivity;
function retainEditorForFontCapture(activity) {
  // Deliver font changes to the accepted onConfigurationChanged hook before destroying
  // the editable native view. The hook still performs the acknowledged Hermes reload.
  const changes = new Set(String(activity.$["android:configChanges"] || "").split("|").filter(Boolean));
  changes.add("fontScale");
  activity.$["android:configChanges"] = [...changes].join("|");
  return activity;
}
module.exports.retainEditorForFontCapture=retainEditorForFontCapture;
