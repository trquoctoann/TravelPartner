"""Index the bounded B6 SDK submission; never publish raw/private/binary artifacts."""
from pathlib import Path
import datetime as dt
import hashlib
import json
import os
import re
import subprocess

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / ".local/b6-sdk-20261218"
ENGINEERING = ROOT / "engineering"
APPLICATION_SOURCE = "db8bfb5bf7369495d875e5f56db56f146c1985a3"
ARCHITECT = "ac2d9d9b20e1b2e70d82f6a03a1a33a65d3ea49b"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def normalized(data):
    try:
        return data.decode("utf8").replace("\r\n", "\n").encode(), "UTF-8 LF"
    except UnicodeDecodeError:
        return data, "Binary unchanged"


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def read(relative):
    return json.loads((RAW / relative).read_text(encoding="utf-8-sig"))


def reference(path):
    return {"path": path.relative_to(ROOT).as_posix(), "bytes": path.stat().st_size,
            "sha256": digest(path.read_bytes())}


def main():
    if not (RAW / "final-device-restoration.json").is_file() or not (RAW / "final-host-restoration.json").is_file():
        raise RuntimeError("Complete current-window restoration receipts before indexing")
    if read("final-device-restoration.json")["settings_match"] is not True or read("final-host-restoration.json")["host_restored"] is not True:
        raise RuntimeError("Restoration is incomplete")
    head = git("rev-parse", "HEAD").decode().strip()
    git("merge-base", "--is-ancestor", ARCHITECT, "HEAD")
    paths = git("ls-files", "-z").decode().split("\0")
    own_tool = "tools/b6-android-probe/create_sdk_manifest.py"
    if own_tool not in paths:
        paths.append(own_tool)
    inputs = []
    for relative in sorted(set(paths)):
        if not relative or relative.startswith(("engineering/", "docs/", ".local/", ".vscode/")):
            continue
        data, policy = normalized((ROOT / relative).read_bytes())
        if relative.startswith("apps/mobile/"):
            committed, _ = normalized(git("show", APPLICATION_SOURCE + ":" + relative))
            if committed != data:
                raise RuntimeError("Application/native build source changed since final APK: " + relative)
        inputs.append({"path": relative, "normalization": policy, "sha256": digest(data)})
    authorities = ["r1-2-b6-remediation-review-2026-12-18.md", "r1-2-b6-sdk-lifetime-decision-2026-12-18.md",
                   "r1-2-b6-sdk-continuation-prompt.md", "adr/009-process-local-draft-continuity.md",
                   "r1-2-b6-implementation-prompt.md", "r1-2-b6-acceptance-checklist.md"]
    artifacts = []
    for variant, summary_name in [("product-standard-01", "build-summary.json"),
                                  ("product-standalone-01", "build-summary-standalone-offline.json")]:
        folder = RAW / variant
        summary = read(variant + "/" + summary_name)
        apk = Path(summary["apk_path"])
        if digest(apk.read_bytes()) != summary["apk_sha256"] or apk.stat().st_size != summary["apk_bytes"]:
            raise RuntimeError("Final APK drift: " + variant)
        guards = read(variant + "/compiled-sdk-guards.json")
        if guards["apk_sha256"] != summary["apk_sha256"]:
            raise RuntimeError("Compiled guard receipt belongs to another APK")
        artifacts.append({"variant": variant, "build_head": summary["git_head"],
                          "application_source": APPLICATION_SOURCE, "apk_bytes": summary["apk_bytes"],
                          "apk_sha256": summary["apk_sha256"], "tracked_tree_clean_at_build": summary["tracked_worktree_clean"],
                          "summary": reference(folder / summary_name),
                          "locked_sdk_inputs": reference(folder / "locked-sdk-source-inputs.json"),
                          "native_resolution": reference(folder / "gradle-native-resolution.json"),
                          "compiled_guards": reference(folder / "compiled-sdk-guards.json"),
                          "class_sha256": {row["class"]: row["class_sha256"] for row in guards["guards"]},
                          "hermes_unchanged_sha256": guards["hermes_unchanged_sha256"],
                          "installed_update_proof": reference(RAW / "native-sdk-update.json")})
    status = "PARTIALLY VERIFIED — B6 BLOCKED; no independent acceptance or release"
    pending = git("diff", "HEAD", "--name-only", "--", "tools", "apps/mobile", ".github", ".gitattributes").decode().splitlines()
    if own_tool not in pending:
        pending.append(own_tool)
    source = {"generated_at_utc": dt.datetime.now(dt.UTC).isoformat(), "status": status,
              "architect_entry": ARCHITECT, "application_source_commit": APPLICATION_SOURCE,
              "build_head": APPLICATION_SOURCE, "source_snapshot_base_head": head,
              "snapshot_policy": "Content hashes describe the current owned source tree. Later publication commit is reported separately; no self-referential commit hash.",
              "owned_source_changes_after_snapshot_base": sorted(pending),
              "application_inputs_equal_final_build_commit": True,
              "approved_vendor_changes_only": ["Expo2.2.3 enclosing JNI monitor", "RN0.76.9 atomic exact-object cache ownership"],
              "authorities": [reference(ENGINEERING / p) for p in authorities],
              "vendor_source_integrity": reference(RAW / "native-vendor-source-integrity.json"),
              "artifacts": artifacts, "files": inputs}
    (ENGINEERING / "r1-2-b6-sdk-source-manifest.json").write_text(json.dumps(source, indent=2) + "\n", encoding="utf8")
    excluded = {"pnpm9", "frozen-install-proof", "patch-react-native", "patch-expo-core"}
    receipts = []
    # Prune dependency/source-copy trees before traversal; never inspect their private/binary bodies.
    for directory, directories, names in os.walk(RAW):
        directories[:] = [name for name in directories if name not in excluded]
        for name in names:
            path = Path(directory) / name
            if path.suffix not in {".json", ".jsonl", ".log", ".txt", ".py", ".ps1"} or any(part in name.lower() for part in [".private", ".env", "credential", "secret"]):
                continue
            receipts.append(reference(path))
    receipts.sort(key=lambda row: row["path"])
    original = re.findall(r"^\| B6-([A-Z0-9-]+-\d+) \|", (ENGINEERING / "r1-2-b6-acceptance-checklist.md").read_text(encoding="utf8"), re.MULTILINE)
    matrix = (ENGINEERING / "r1-2-b6-sdk-remediation-matrix.md").read_text(encoding="utf8")
    mapped = re.findall(r"^\| ([A-Z0-9-]+-\d+) \|", matrix, re.MULTILINE)
    if len(original) != 36 or set(original) != set(mapped):
        raise RuntimeError("Original36-row matrix reconciliation is incomplete")
    if any("| C%02d |" % n not in matrix for n in range(1, 18)):
        raise RuntimeError("C01–C17 reconciliation is incomplete")
    verification = {"generated_at_utc": dt.datetime.now(dt.UTC).isoformat(), "status": status,
                    "application_source_commit": APPLICATION_SOURCE, "source_snapshot_base_head": head,
                    "normalization": "Raw byte hashes; no private files, keys, vendor caches or binaries published. APK/native artifact identities are separate.",
                    "original_36_rows": original, "C01_C17_reconciled": True,
                    "final_checks": {"jest": {"suites": 37, "tests": 401, "passed": 401, "seconds": 196.145,
                                               "receipt": reference(RAW / "jest-full-01.log")},
                                     "types": reference(RAW / "typecheck-01.log"), "api": reference(RAW / "api-drift-01.log"),
                                     "config": reference(RAW / "expo-config-01.json"), "Hermes": reference(RAW / "hermes-bundle-01.log")},
                    "native_fatal": "native-fonts60-settled-073232429490/native-failure-summary.json",
                    "timing": "native-today-sdk-final-074106942391/summary.json",
                    "receipt_count": len(receipts), "receipts": receipts,
                    "historical_manifests_unchanged": [reference(ENGINEERING / p) for p in [
                        "r1-2-b6-source-manifest.json", "r1-2-b6-verification-manifest.json",
                        "r1-2-b6-remediation-source-manifest.json", "r1-2-b6-remediation-verification-manifest.json"]],
                    "publication_CI": "Verify the exact final publication HEAD separately; earlier3c05b5e Linux native/host/backend results remain exact-source receipts, not physical acceptance."}
    (ENGINEERING / "r1-2-b6-sdk-verification-manifest.json").write_text(json.dumps(verification, indent=2) + "\n", encoding="utf8")
    print(json.dumps({"source_files": len(inputs), "receipts": len(receipts), "original_rows": len(original), "status": status}))


if __name__ == "__main__":
    main()
