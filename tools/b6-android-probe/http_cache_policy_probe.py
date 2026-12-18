"""Host JVM transport/legacy-cleanup proof; not an Android execution receipt."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parents[2]
target = (root / sys.argv[1]).resolve()
assert target.is_relative_to((root / ".local").resolve())
target.mkdir(parents=True, exist_ok=False)
cache = Path.home() / ".gradle/caches/modules-2/files-2.1"


def jar(group, name, version):
    return next((cache / group / name / version).rglob("*.jar"))


stdlib = jar("org.jetbrains.kotlin", "kotlin-stdlib", "1.9.25")
compiler = [jar("org.jetbrains.kotlin", "kotlin-compiler-embeddable", "1.9.25"),
            stdlib, jar("org.jetbrains.kotlin", "kotlin-script-runtime", "1.9.25"),
            jar("org.jetbrains.kotlin", "kotlin-reflect", "1.6.10"),
            jar("org.jetbrains.intellij.deps", "trove4j", "1.0.20200330"),
            jar("org.jetbrains", "annotations", "13.0")]
runtime = [stdlib, jar("com.squareup.okhttp3", "okhttp", "4.9.2"),
           jar("com.squareup.okio", "okio", "2.9.0")]
policy = subprocess.check_output([
    "node", "-e",
    "process.stdout.write(require('./apps/mobile/plugins/withAndroidSecurityHardening.cjs')"
    ".buildTravelPartnerHttpCachePolicyKt('com.travelpartner.mobile'))",
], cwd=root, text=True, encoding="utf-8")
(target / "TravelPartnerHttpCachePolicy.kt").write_text(policy, encoding="utf-8")
network = root / "apps/mobile/node_modules/react-native/ReactAndroid/src/main/java/com/facebook/react/modules/network"
source_files = [network / "OkHttpClientProvider.java", network / "OkHttpClientFactory.java"]
stubs = {
    "Context.java": "package android.content; public class Context { private final java.io.File dir; public Context(java.io.File d){dir=d;} public java.io.File getCacheDir(){return dir;} }",
    "Application.java": "package android.app; public class Application extends android.content.Context { public Application(java.io.File d){super(d);} }",
    "Nullable.java": "package androidx.annotation; public @interface Nullable {}",
    "ReactCookieJarContainer.java": "package com.facebook.react.modules.network; public class ReactCookieJarContainer implements okhttp3.CookieJar { public void saveFromResponse(okhttp3.HttpUrl u,java.util.List<okhttp3.Cookie> c){} public java.util.List<okhttp3.Cookie> loadForRequest(okhttp3.HttpUrl u){return java.util.Collections.emptyList();} }",
}
for name, text in stubs.items():
    (target / name).write_text(text, encoding="utf-8")
harness = r'''package com.travelpartner.mobile
import android.app.Application
import android.content.Context
import com.facebook.react.modules.network.OkHttpClientProvider
import com.sun.net.httpserver.HttpServer
import java.io.File
import java.net.InetSocketAddress
import okhttp3.Request

fun main(args:Array<String>) {
 val dir=File(args[0]).apply { mkdirs() }
 val encrypted=File(dir,"SQLite/retained.db").apply { parentFile.mkdirs();writeText("encrypted-sentinel") }
 val other=File(dir,"unrelated-cache").apply { writeText("retained") }
 val canary="B6-HTTP-CANARY-NON-PII"
 val server=HttpServer.create(InetSocketAddress("127.0.0.1",0),0)
 server.createContext("/api/v1/sync/changes") { e ->
   val data=canary.toByteArray();e.responseHeaders.add("Content-Type","application/json")
   e.sendResponseHeaders(200,data.size.toLong());e.responseBody.use { it.write(data) }
 }
 server.start()
 val request=Request.Builder().url("http://127.0.0.1:${server.address.port}/api/v1/sync/changes").build()
 try {
  val original=OkHttpClientProvider.createClient(Context(dir))
  original.newCall(request).execute().use { check(it.body!!.string()==canary) }
  original.cache!!.flush()
  check(File(dir,"http-cache").walkTopDown().filter { it.isFile }.any { it.readText().contains(canary) })
  original.cache!!.close()
  println("original_locked_provider_plaintext_cache=true")
  TravelPartnerHttpCachePolicy.install(Application(dir))
  check(!File(dir,"http-cache").exists())
  repeat(2) {
   val client=OkHttpClientProvider.createClient(Context(dir));check(client.cache==null)
   client.newCall(request).execute().use { check(it.body!!.string()==canary) }
  }
  check(!File(dir,"http-cache").exists())
  TravelPartnerHttpCachePolicy.install(Application(dir))
  check(encrypted.readText()=="encrypted-sentinel" && other.readText()=="retained")
  println("policy_legacy_removed=true;new_responses_not_cached=true;siblings_retained=true;repeat_install=true")
 } finally { server.stop(0) }
}
'''
(target / "Probe.kt").write_text(harness, encoding="utf-8")
classes = target / "classes"
classes.mkdir()
classpath = os.pathsep.join(map(str, runtime))
with (target / "compile.log").open("xb") as log:
    subprocess.run(["javac", "-cp", classpath, "-d", str(classes),
                    *map(str, source_files), *map(str, target.glob("*.java"))],
                   stdout=log, stderr=subprocess.STDOUT, check=True)
    subprocess.run(["java", "-cp", os.pathsep.join(map(str, compiler)),
                    "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler", "-no-stdlib", "-no-reflect",
                    "-jvm-target", "17", "-classpath", os.pathsep.join([classpath, str(classes), str(compiler[-1])]),
                    "-d", str(classes), *map(str, target.glob("*.kt"))],
                   stdout=log, stderr=subprocess.STDOUT, check=True)
result = subprocess.run(["java", "--add-modules=jdk.httpserver", "-cp",
                         os.pathsep.join([str(classes), classpath]),
                         "com.travelpartner.mobile.ProbeKt", str(target / "sandbox")],
                        capture_output=True, text=True, timeout=30, check=True)
(target / "run.log").write_text(result.stdout + result.stderr, encoding="utf-8")
receipt = {"okhttp_version": "4.9.2", "okio_version": "2.9.0", "scope": "Host JVM: actual generated Kotlin policy and locked RN provider/OkHttp; minimal Android context/cookie stubs, not Android bootstrap/Keystore proof",
           "policy_sha256": hashlib.sha256(policy.encode()).hexdigest(),
           "locked_source_hashes": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in source_files},
           "results": result.stdout.splitlines()}
(target / "result.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
print(json.dumps(receipt))
