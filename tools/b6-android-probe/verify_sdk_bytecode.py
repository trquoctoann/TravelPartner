"""Fail-closed verification of consumed AAR classes and actual APK instruction guards."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import zipfile

if not __debug__:
    raise RuntimeError("SDK bytecode verification requires Python assertions enabled")

parser = argparse.ArgumentParser()
for argument in ["mobile", "apk", "output", "sdk"]:
    parser.add_argument("--" + argument, type=Path, required=True)
args = parser.parse_args()
root = Path(__file__).resolve().parents[2]
assert args.output.resolve().is_relative_to((root / ".local").resolve())
manifest = json.loads((args.mobile / "patches/locked-sdk-guards.json").read_text(encoding="utf8"))
resolution = json.loads((args.output / "gradle-native-resolution.json").read_text(encoding="utf8"))
assert resolution["react_source_components"], "No React Android source component consumed"
artifacts = resolution["artifacts"]
react = next(row for row in artifacts if "ReactAndroid" in row["id"])
expo = next(row for row in artifacts if "expo-modules-core" in row["id"])
hermes = next(row for row in artifacts if "hermes-android:0.76.9" in row["id"])
assert hermes["sha256"] == manifest["toolchain"]["hermes_debug_aar_sha256"], "Hermes bytes changed"
classes = args.output / "consumed-classes"
classes.mkdir(exist_ok=False)
targets = {
    "com.facebook.react.views.text.TextLayoutManager": react,
    "com.facebook.react.views.textinput.ReactEditText": react,
    "expo.modules.kotlin.jni.JNIDeallocator$destructorThread$1": expo,
}
receipts = []


def javap_method(disassembly, signature):
    match = re.search(r"^  " + re.escape(signature) + r"\n([\s\S]*?)(?=^  \S|^})", disassembly, re.MULTILINE)
    assert match, "Compiled method missing: " + signature
    return match.group(1)


def dex_method(disassembly, signature):
    match = re.search(r"^\.method[^\n]* " + re.escape(signature) + r"\n([\s\S]*?)^\.end method", disassembly, re.MULTILINE)
    assert match, "DEX method missing: " + signature
    return match.group(1)


def verify_jvm_outer_monitor(disassembly):
    stack, local = [], {0: "collector-thread"}
    for line in javap_method(disassembly, "public void run();").splitlines():
        match = re.match(r"\s*\d+: (\S+)(.*)", line)
        if not match:
            continue
        op, tail = match.groups()
        if op.startswith("aload"):
            index = int(op.split("_")[1]) if "_" in op else int(tail.split()[0])
            stack.append(local.get(index, "unknown"))
        elif op.startswith("astore"):
            index = int(op.split("_")[1]) if "_" in op else int(tail.split()[0])
            local[index] = stack.pop() if stack else "unknown"
        elif op == "getfield":
            receiver = stack.pop() if stack else "unknown"
            stack.append("outer" if receiver == "collector-thread" and "this$0:Lexpo/modules/kotlin/jni/JNIDeallocator;" in tail else "unknown")
        elif op.startswith("invoke"):
            stack = ["unknown"]
        elif op == "monitorenter":
            assert stack and stack.pop() == "outer", "Compiled collector monitor is not enclosing JNIDeallocator"
            return
    raise AssertionError("Compiled collector monitor missing")


def verify_dex_outer_monitor(disassembly):
    registers = {"p0": "collector-thread"}
    for line in dex_method(disassembly, "run()V").splitlines():
        match = re.match(r"\s*iget-object ([vp]\d+), ([vp]\d+), (.*)", line)
        if match:
            target, receiver, field = match.groups()
            registers[target] = "outer" if registers.get(receiver) == "collector-thread" and field.endswith("->this$0:Lexpo/modules/kotlin/jni/JNIDeallocator;") else "unknown"
        else:
            match = re.match(r"\s*monitor-enter ([vp]\d+)", line)
            if match:
                assert registers.get(match[1]) == "outer", "DEX collector monitor is not enclosing JNIDeallocator"
                return
            match = re.match(r"\s*(?:move-result(?:-object)?|const(?:/\d+)?|new-instance) ([vp]\d+)", line)
            if match:
                registers[match[1]] = "unknown"
    raise AssertionError("DEX collector monitor missing")


def command(argv):
    result = subprocess.run(argv, capture_output=True, text=True, encoding="utf8", timeout=120)
    if result.returncode:
        raise RuntimeError(result.stderr[-2500:])
    return result.stdout


for name, row in targets.items():
    aar = Path(row["file"])
    assert hashlib.sha256(aar.read_bytes()).hexdigest() == row["sha256"]
    with zipfile.ZipFile(aar) as archive:
        jar = classes / ("react.jar" if row == react else "expo.jar")
        if not jar.exists():
            jar.write_bytes(archive.read("classes.jar"))
    entry = name.replace(".", "/") + ".class"
    with zipfile.ZipFile(jar) as archive:
        class_bytes = archive.read(entry)
    component = "ReactAndroid" if row == react else "expo-modules-core"
    runtime = next(candidate for candidate in resolution["consumed_runtime_class_jars"] if component in candidate["id"])
    runtime_path = Path(runtime["file"])
    assert hashlib.sha256(runtime_path.read_bytes()).hexdigest() == runtime["sha256"]
    with zipfile.ZipFile(runtime_path) as archive:
        assert archive.read(entry) == class_bytes, "AAR does not match consumed runtime class: " + name
    compiled = (args.mobile / "node_modules/react-native/ReactAndroid/build/intermediates/javac/debug/compileDebugJavaWithJavac/classes"
                if row == react else args.mobile / "node_modules/expo-modules-core/android/build/tmp/kotlin-classes/debug") / entry
    assert compiled.read_bytes() == class_bytes, "AAR does not match source compiler output: " + name
    bytecode = command(["javap", "-classpath", str(jar), "-p", "-c", "-s", name])
    (args.output / (name + ".javap.txt")).write_text(bytecode, encoding="utf8")
    if name.endswith("TextLayoutManager"):
        owned = javap_method(bytecode, "public static void deleteCachedSpannableForTag(int, android.text.Spannable);")
        identity = javap_method(bytecode, "private static android.text.Spannable lambda$deleteCachedSpannableForTag$0(android.text.Spannable, java.lang.Integer, android.text.Spannable);")
        legacy = javap_method(bytecode, "public static void deleteCachedSpannableForTag(int);")
        assert "ifnull" in owned and "ConcurrentHashMap.computeIfPresent" in owned
        assert re.search(r"aload_2[\s\S]*aload_0[\s\S]*if_acmpne[\s\S]*aconst_null[\s\S]*aload_2[\s\S]*areturn", identity)
        assert "equals" not in identity and "ConcurrentHashMap.remove" in legacy
    elif name.endswith("ReactEditText"):
        finalizer = re.search(r"  protected void finalize\(\);([\s\S]*?)(?=\n  (?:public|private|protected|static)|\n})", bytecode)
        assert finalizer, "Compiled finalizer missing"
        finalizer = finalizer.group(1)
        assert "mLastCachedSpannable" in finalizer
        assert "TextLayoutManager.deleteCachedSpannableForTag:(ILandroid/text/Spannable;)V" in finalizer
        publication = javap_method(bytecode, "private void updateCachedSpannable();")
        assert re.search(r"putfield[^\n]*mLastCachedSpannable[\s\S]*TextLayoutManager.setCachedSpannableForTag", publication)
    else:
        verify_jvm_outer_monitor(bytecode)
    analyzer = args.sdk / "cmdline-tools/latest/bin" / ("apkanalyzer.bat" if os.name == "nt" else "apkanalyzer")
    argv = [str(analyzer), "dex", "code", "--class", name, str(args.apk)]
    dex = command((["cmd", "/c"] if os.name == "nt" else []) + argv)
    (args.output / (name + ".dex.txt")).write_text(dex, encoding="utf8")
    if name.endswith("TextLayoutManager"):
        owned = dex_method(dex, "deleteCachedSpannableForTag(ILandroid/text/Spannable;)V")
        identity = dex_method(dex, "lambda$deleteCachedSpannableForTag$0(Landroid/text/Spannable;Ljava/lang/Integer;Landroid/text/Spannable;)Landroid/text/Spannable;")
        assert "if-eqz p1" in owned and "->computeIfPresent" in owned
        assert re.search(r"if-ne p2, p0,[\s\S]*const/4 v\d+, 0x0[\s\S]*move-object v\d+, p2[\s\S]*return-object", identity)
        assert "equals" not in identity
        assert "->remove" in dex_method(dex, "deleteCachedSpannableForTag(I)V")
    elif name.endswith("ReactEditText"):
        finalizer = dex_method(dex, "finalize()V")
        assert re.search(r"iget-object[^\n]*mLastCachedSpannable[\s\S]*->deleteCachedSpannableForTag\(ILandroid/text/Spannable;\)V", finalizer)
        publication = dex_method(dex, "updateCachedSpannable()V")
        assert re.search(r"iput-object[^\n]*mLastCachedSpannable[\s\S]*->setCachedSpannableForTag", publication)
    else:
        verify_dex_outer_monitor(dex)
    receipts.append({"class": name, "source_built_aar": row, "consumed_runtime_jar": runtime,
                     "source_compiler_output": str(compiled), "class_sha256": hashlib.sha256(class_bytes).hexdigest(),
                     "dex_disassembly_sha256": hashlib.sha256(dex.encode()).hexdigest()})
result = {"scope": "Actual resolved source-built AAR classes and final APK DEX instruction checks",
          "apk_sha256": hashlib.sha256(args.apk.read_bytes()).hexdigest(), "guards": receipts,
          "hermes_unchanged_sha256": hermes["sha256"]}
(args.output / "compiled-sdk-guards.json").write_text(json.dumps(result, indent=2), encoding="utf8")
print("Verified consumed compiled SDK guards and final APK DEX; Hermes bytes unchanged.")
