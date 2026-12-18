"use strict";
const fs = require("node:fs");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

function verifyNativeToolchain({ sdkDir, javaHome, pins, env = process.env }) {
  if (!["win32", "linux"].includes(process.platform)) {
    throw new Error("Locked SDK source builds are supported on Windows and Linux only");
  }
  for (const key of ["REACT_NATIVE_DOWNLOADS_DIR", "REACT_NATIVE_DEPENDENCIES", "REACT_NATIVE_BOOST_PATH", "REACT_NATIVE_OVERRIDE_HERMES_DIR", "CMAKE_VERSION"]) {
    if (env[key]) throw new Error(`Unsupported locked native source override: ${key}`);
  }
  const exe = process.platform === "win32" ? ".exe" : "";
  const java = spawnSync(path.join(javaHome, "bin", "java" + exe), ["-version"], { encoding: "utf8" });
  const javaVersion = (java.stderr ?? "") + (java.stdout ?? "");
  if (java.status !== 0 || !new RegExp(`version "${pins.java_major}\\.`).test(javaVersion)) {
    throw new Error(`Locked SDK build requires JDK ${pins.java_major}`);
  }
  const ndkProperties = fs.readFileSync(path.join(sdkDir, "ndk", pins.ndk, "source.properties"), "utf8");
  if (!ndkProperties.includes(`Pkg.Revision = ${pins.ndk}`)) throw new Error("Locked NDK revision mismatch");
  const cmakePath = path.join(sdkDir, "cmake", pins.cmake, "bin", "cmake" + exe);
  const cmakeProperties = fs.readFileSync(path.join(sdkDir, "cmake", pins.cmake, "source.properties"), "utf8");
  const cmake = spawnSync(cmakePath, ["--version"], { encoding: "utf8" });
  // Android's official SDK build includes a git suffix (3.22.1-g37088a8-dirty).
  const cmakeBanner = new RegExp(`^cmake version ${pins.cmake.replace(/\./g, "\\.")}(?:-[\\w.-]+)?\\r?\\n`);
  if (!cmakeProperties.includes(`Pkg.Revision = ${pins.cmake}`) || cmake.status !== 0 || !cmakeBanner.test(cmake.stdout ?? "")) {
    throw new Error("Locked CMake version mismatch");
  }
  return { platform: process.platform, architecture: process.arch, node: process.version,
    java: javaVersion.trim(), ndk: ndkProperties.trim(), cmake: cmake.stdout.trim(), cmake_package: cmakeProperties.trim(),
    sdk_dir: sdkDir, java_home: javaHome };
}
module.exports = { verifyNativeToolchain };
