import fs from "node:fs";
import path from "node:path";
const security=require("../plugins/withAndroidSecurityHardening.cjs");
const draft=require("../plugins/withAndroidDraftCheckpoint.cjs");
const config=require("../app.json");
describe("ADR-009 production native wiring",()=>{
  it("wraps the accepted actual font-cache reload once, preserving display metrics and secure window hooks",()=>{
    const source=security.injectSecurityIntoMainActivity("package com.travelpartner.mobile\nclass MainActivity {\n override fun onCreate(savedInstanceState: Bundle?) { super.onCreate(null) }\n}\n");
    const result=draft.injectActivity(source);
    expect(result).toContain("DisplayMetricsHolder.initDisplayMetrics(this)");
    expect(result).toContain("WindowManager.LayoutParams.FLAG_SECURE");
    expect(result).toContain("TravelPartnerDraftCheckpoint.requestFontReload(this, host)");
    expect(result.indexOf("TravelPartnerDraftCheckpoint.bindActivity(this)")).toBeGreaterThan(result.indexOf("WindowManager.LayoutParams.FLAG_SECURE"));
    expect(draft.injectActivity(result)).toBe(result);
    expect(()=>draft.injectActivity("class MainActivity {}" )).toThrow(/accepted font reload hook/);
  });
  it("registers after accepted security and clock plugins and keeps the holder process-owned without persistence APIs",()=>{
    const plugins=config.expo.plugins;
    expect(plugins.indexOf("./plugins/withAndroidDraftCheckpoint.cjs")).toBeGreaterThan(plugins.indexOf("./plugins/withAndroidBootClockBridge.cjs"));
    const holder=fs.readFileSync(path.join(__dirname,"../native/drafts/TravelPartnerDraftCheckpoint.kt"),"utf8");
    expect(holder).toContain("object TravelPartnerDraftCheckpoint");
    expect(holder).toContain('reload("System fontScale changed")');
    expect(holder).not.toMatch(/SharedPreferences|FileOutputStream|SavedStateHandle|SecureStore|SQLite|putExtra\(/);
  });
  it("composes from the raw Activity when Expo executes this mod before the registered security mod",()=>{
    const raw="package com.travelpartner.mobile\nclass MainActivity {\n override fun onCreate(savedInstanceState: Bundle?) { super.onCreate(null) }\n}\n";
    const result=draft.injectComposedActivity(raw);
    expect(result).toContain("TravelPartnerDraftCheckpoint.requestFontReload(this, host)");
    expect(security.injectSecurityIntoMainActivity(result)).toBe(result);
    expect(draft.injectComposedActivity(result)).toBe(result);
  });
  it("retains the live editor until the font-change capture barrier without removing existing configuration handling",()=>{
    const activity={$:{"android:configChanges":"keyboard|keyboardHidden|orientation|screenSize|uiMode"}};
    draft.retainEditorForFontCapture(activity);
    expect(activity.$["android:configChanges"].split("|")).toEqual(["keyboard","keyboardHidden","orientation","screenSize","uiMode","fontScale"]);
    const once=activity.$["android:configChanges"];
    draft.retainEditorForFontCapture(activity);
    expect(activity.$["android:configChanges"]).toBe(once);
  });
});
