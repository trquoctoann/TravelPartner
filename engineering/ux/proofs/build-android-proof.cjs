/** Build an isolated synthetic Expo/RN APK; never prebuild or replace the production app. */
const fs = require("node:fs");
const path = require("node:path");
const cp = require("node:child_process");
const crypto = require("node:crypto");
const repo = path.resolve(__dirname, "../../..");
const accepted = "05c6435ae074e9264faecb04546e5e4ea59f5b19";
const packageId = "com.travelpartner.dux02proof";
const sdk = "D:\\Android\\Sdk";
const java = "C:\\Program Files\\Java\\jdk-17";
const stamp = new Date().toISOString().replace(/[:.]/g, "-");
const output = path.join(repo, ".local", "dux02-android", `build-${stamp}`);
let index = 0;
while (fs.existsSync(path.join(repo,".local",`d2p${index || ""}`))) index += 1;
// Short workspace-owned path avoids Windows CMake/Ninja's 260-character object limit.
const project = path.join(repo,".local",`d2p${index || ""}`);
const mobile = path.join(project, "apps", "mobile");
fs.mkdirSync(output, { recursive: true });
fs.mkdirSync(project, { recursive: true });
function run(command, args, cwd = repo, env = process.env) {
  console.log(command === process.execPath ? `node ${args[0]}` : `${path.basename(command)} ${args.join(" ")}`);
  const result = cp.spawnSync(command, args, { cwd, env, stdio:"inherit", shell:command.endsWith(".bat") });
  if (result.status !== 0) throw new Error(`Proof build command failed: ${path.basename(command)}`);
}
run("git", ["archive", "--format=tar", `--output=${path.join(output,"tracked.tar")}`, accepted,
  "apps/mobile"]);
run("tar", ["-xf", path.join(output,"tracked.tar"), "-C", project]);
for (const [link, target] of [[path.join(mobile,"node_modules"),path.join(repo,"apps/mobile/node_modules")],
  [path.join(project,"node_modules"),path.join(repo,"node_modules")]]) {
  if (fs.existsSync(target)) fs.symlinkSync(target, link, "junction");
}
const proofFolder = path.join(project,"engineering/ux/proofs");
fs.mkdirSync(proofFolder,{recursive:true});
fs.copyFileSync(path.join(__dirname,"Dux02AndroidProof.tsx"),path.join(proofFolder,"Dux02AndroidProof.tsx"));
fs.copyFileSync(path.join(__dirname,"../dux-02-tokens.json"),path.join(project,"engineering/ux/dux-02-tokens.json"));
const app = JSON.parse(fs.readFileSync(path.join(mobile,"app.json"),"utf8"));
app.expo.name="DUX02 Proof"; app.expo.slug="travelpartner-dux02-proof";
app.expo.scheme="travelpartner-dux02-proof"; app.expo.android.package=packageId;
app.expo.android.allowBackup=false;
// This separate synthetic app contains no account/storage/network integration. Screenshot
// capture is intentional; the production security plugin and FLAG_SECURE remain untouched.
app.expo.plugins=[]; app.expo.experiments={typedRoutes:false};
fs.writeFileSync(path.join(mobile,"app.json"),JSON.stringify(app,null,2));
const pkg = JSON.parse(fs.readFileSync(path.join(mobile,"package.json"),"utf8"));
pkg.main="index.dux02.js";
fs.writeFileSync(path.join(mobile,"package.json"),JSON.stringify(pkg,null,2));
fs.writeFileSync(path.join(mobile,"index.dux02.js"),
  'import { registerRootComponent } from "expo";\nimport App from "../../engineering/ux/proofs/Dux02AndroidProof";\nregisterRootComponent(App);\n');
fs.writeFileSync(path.join(mobile,"babel.config.js"),
  'module.exports=function(api){api.cache(true);return {presets:["babel-preset-expo"]};};\n');
fs.writeFileSync(path.join(mobile,"metro.config.js"),
  'const {getDefaultConfig}=require("expo/metro-config");const path=require("node:path");\n'+
  'const config=getDefaultConfig(__dirname);config.watchFolders=[path.resolve(__dirname,"../.."),'+JSON.stringify(path.join(repo,"apps/mobile/node_modules"))+'];\n'+
  'config.resolver.nodeModulesPaths=[path.resolve(__dirname,"node_modules"),path.resolve(__dirname,"../../node_modules")];\nmodule.exports=config;\n');
const env=Object.fromEntries(Object.entries(process.env).filter(([key])=>!key.startsWith("EXPO_")&&!key.startsWith("TP_")&&!key.startsWith("AWS_")));
Object.assign(env,{ANDROID_HOME:sdk,ANDROID_SDK_ROOT:sdk,JAVA_HOME:java,EXPO_NO_TELEMETRY:"1",EXPO_NO_DOTENV:"1",NODE_ENV:"production",CI:"1",PATH:`${path.join(java,"bin")};${process.env.PATH}`});
run(process.execPath,[path.join(mobile,"node_modules/expo/bin/cli"),"prebuild","--platform","android","--no-install"],mobile,env);
const native=path.join(mobile,"android");
const gradleFile=path.join(native,"app/build.gradle");
let gradle=fs.readFileSync(gradleFile,"utf8");
gradle=gradle.replace(/(react\s*\{)/,"$1\n    debuggableVariants = []");
// Metro can watch source outside apps/mobile; Gradle must track it too.
gradle+='\ntasks.matching { it.name == "createBundleDebugJsAndAssets" }.configureEach {\n'+
  '    inputs.dir(file('+JSON.stringify(path.join(project,"engineering/ux").replace(/\\/g,"/"))+'))\n}\n';
fs.writeFileSync(gradleFile,gradle);
const main=path.join(native,"app/src/main/java/com/travelpartner/dux02proof/MainApplication.kt");
let kotlin=fs.readFileSync(main,"utf8");
kotlin=kotlin.replace(/override fun getUseDeveloperSupport\(\): Boolean\s*=\s*BuildConfig\.DEBUG/,"override fun getUseDeveloperSupport(): Boolean = false");
fs.writeFileSync(main,kotlin);
const activity=path.join(native,"app/src/main/java/com/travelpartner/dux02proof/MainActivity.kt");
let activitySource=fs.readFileSync(activity,"utf8");
activitySource=activitySource.replace("super.onCreate(null)","super.onCreate(null)\n    window.addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)");
fs.writeFileSync(activity,activitySource);
run(path.join(native,"gradlew.bat"),[":app:assembleDebug","--offline","--no-daemon","-PreactNativeArchitectures=arm64-v8a"],native,env);
const apk=path.join(output,"dux02-proof.apk");
fs.copyFileSync(path.join(native,"app/build/outputs/apk/debug/app-debug.apk"),apk);
const summary={package:packageId,accepted_native_source:accepted,created_at:new Date().toISOString(),apk,
  project,
  bytes:fs.statSync(apk).size,sha256:crypto.createHash("sha256").update(fs.readFileSync(apk)).digest("hex"),
  proof_source_sha256:crypto.createHash("sha256").update(fs.readFileSync(path.join(__dirname,"Dux02AndroidProof.tsx"))).digest("hex"),
  notes:["Synthetic separate package; no account/sync/storage integration", "Original production app/native directory unchanged", "Screenshot-enabled test app is not production security evidence"]};
fs.writeFileSync(path.join(output,"build-summary.json"),JSON.stringify(summary,null,2));
fs.writeFileSync(path.join(repo,".local/dux02-android/latest-build.json"),JSON.stringify(summary,null,2));
console.log(JSON.stringify(summary,null,2));
