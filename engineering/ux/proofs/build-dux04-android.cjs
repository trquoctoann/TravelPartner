/** Build an isolated synthetic Expo/RN APK; never prebuild or replace the production app. */
const fs = require("node:fs");
const path = require("node:path");
const cp = require("node:child_process");
const crypto = require("node:crypto");
const repo = path.resolve(__dirname, "../../..");
const accepted = "05c6435ae074e9264faecb04546e5e4ea59f5b19";
const packageId = "com.travelpartner.dux04proof";
const sdk = "D:\\Android\\Sdk";
const java = "C:\\Program Files\\Java\\jdk-17";
if (process.argv.includes('--rebuild')) {
  const pointer=path.join(repo,'.local/dux04-android/latest-build.json');
  const prior=JSON.parse(fs.readFileSync(pointer,'utf8'));
  const proofRoot=path.resolve(prior.project);
  if (path.dirname(proofRoot)!==path.join(repo,'.local') || !/^d4p\d*$/.test(path.basename(proofRoot)) || prior.package!==packageId) throw new Error('Refuse an unverified rebuild directory');
  const current=path.join(__dirname,'Dux04AndroidProof.tsx');
  const copied=path.join(proofRoot,'engineering/ux/proofs/Dux04AndroidProof.tsx');
  fs.copyFileSync(current,copied);
  const rebuildEnv=Object.fromEntries(Object.entries(process.env).filter(([key])=>!key.startsWith('EXPO_')&&!key.startsWith('TP_')&&!key.startsWith('AWS_')));
  Object.assign(rebuildEnv,{ANDROID_HOME:sdk,ANDROID_SDK_ROOT:sdk,JAVA_HOME:java,EXPO_NO_TELEMETRY:'1',EXPO_NO_DOTENV:'1',NODE_ENV:'production',CI:'1',PATH:`${path.join(java,'bin')};${process.env.PATH}`});
  const native=path.join(proofRoot,'apps/mobile/android');
  run(path.join(native,'gradlew.bat'),[':app:assembleDebug','--offline','--no-daemon','-PreactNativeArchitectures=arm64-v8a'],native,rebuildEnv);
  if (!fs.readFileSync(current).equals(fs.readFileSync(copied))) throw new Error('Proof source changed during rebuild');
  const target=path.join(repo,'.local/dux04-android',`rebuild-${Date.now()}`);fs.mkdirSync(target,{recursive:true});
  const apk=path.join(target,'dux04-proof.apk');fs.copyFileSync(path.join(native,'app/build/outputs/apk/debug/app-debug.apk'),apk);
  const summary={...prior,apk,created_at:new Date().toISOString(),bytes:fs.statSync(apk).size,sha256:crypto.createHash('sha256').update(fs.readFileSync(apk)).digest('hex'),proof_source_sha256:crypto.createHash('sha256').update(fs.readFileSync(copied)).digest('hex'),notes:['Synthetic separate package; diagnostics only in its private sandbox','Original production/native directories unchanged','Not authentication/sync/security or first-time-user evidence']};
  fs.writeFileSync(path.join(target,'build-summary.json'),JSON.stringify(summary,null,2));fs.writeFileSync(pointer,JSON.stringify(summary,null,2));console.log(JSON.stringify(summary,null,2));process.exit(0);
}
const designSource = "44d743cc82f2492a5a93ba46d2348b86d10ce70e";
const stamp = new Date().toISOString().replace(/[:.]/g, "-");
const output = path.join(repo, ".local", "dux04-android", `build-${stamp}`);
let index = 0;
while (fs.existsSync(path.join(repo,".local",`d4p${index || ""}`))) index += 1;
// Short workspace-owned path avoids Windows CMake/Ninja's 260-character object limit.
const project = path.join(repo,".local",`d4p${index || ""}`);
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
fs.copyFileSync(path.join(__dirname,"Dux04AndroidProof.tsx"),path.join(proofFolder,"Dux04AndroidProof.tsx"));
fs.copyFileSync(path.join(__dirname,"../dux-02-tokens.json"),path.join(project,"engineering/ux/dux-02-tokens.json"));
fs.copyFileSync(path.join(__dirname,"../prototypes/japan-concept-photo.jpg"),path.join(proofFolder,"japan-concept-photo.jpg"));
const app = JSON.parse(fs.readFileSync(path.join(mobile,"app.json"),"utf8"));
app.expo.name="DUX04 Proof"; app.expo.slug="travelpartner-dux04-proof";
app.expo.scheme="travelpartner-dux04-proof"; app.expo.android.package=packageId;
app.expo.android.allowBackup=false;
// This separate synthetic app contains no account/storage/network integration. Screenshot
// capture is intentional; the production security plugin and FLAG_SECURE remain untouched.
app.expo.plugins=[]; app.expo.experiments={typedRoutes:false};
fs.writeFileSync(path.join(mobile,"app.json"),JSON.stringify(app,null,2));
const pkg = JSON.parse(fs.readFileSync(path.join(mobile,"package.json"),"utf8"));
pkg.main="index.dux04.js";
fs.writeFileSync(path.join(mobile,"package.json"),JSON.stringify(pkg,null,2));
fs.writeFileSync(path.join(mobile,"index.dux04.js"),
  'import { registerRootComponent } from "expo";\nimport App from "../../engineering/ux/proofs/Dux04AndroidProof";\nregisterRootComponent(App);\n');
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
const main=path.join(native,"app/src/main/java/com/travelpartner/dux04proof/MainApplication.kt");
let kotlin=fs.readFileSync(main,"utf8");
kotlin=kotlin.replace(/override fun getUseDeveloperSupport\(\): Boolean\s*=\s*BuildConfig\.DEBUG/,"override fun getUseDeveloperSupport(): Boolean = false");
fs.writeFileSync(main,kotlin);
const activity=path.join(native,"app/src/main/java/com/travelpartner/dux04proof/MainActivity.kt");
let activitySource=fs.readFileSync(activity,"utf8");
activitySource=activitySource.replace("super.onCreate(null)","super.onCreate(null)\n    window.addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)");
fs.writeFileSync(activity,activitySource);
run(path.join(native,"gradlew.bat"),[":app:assembleDebug","--offline","--no-daemon","-PreactNativeArchitectures=arm64-v8a"],native,env);
const apk=path.join(output,"dux04-proof.apk");
fs.copyFileSync(path.join(native,"app/build/outputs/apk/debug/app-debug.apk"),apk);
const summary={package:packageId,accepted_native_source:accepted,design_source:designSource,created_at:new Date().toISOString(),apk,
  project,
  bytes:fs.statSync(apk).size,sha256:crypto.createHash("sha256").update(fs.readFileSync(apk)).digest("hex"),
  proof_source_sha256:crypto.createHash("sha256").update(fs.readFileSync(path.join(__dirname,"Dux04AndroidProof.tsx"))).digest("hex"),
  notes:["Synthetic separate package; no account/sync/storage integration", "Original production app/native directory unchanged", "Screenshot-enabled test app is not production security evidence"]};
fs.writeFileSync(path.join(output,"build-summary.json"),JSON.stringify(summary,null,2));
fs.writeFileSync(path.join(repo,".local/dux04-android/latest-build.json"),JSON.stringify(summary,null,2));
console.log(JSON.stringify(summary,null,2));
