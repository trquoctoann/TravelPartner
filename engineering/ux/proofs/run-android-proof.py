"""Native synthetic proof runner. Requires an explicitly supplied current ADB endpoint."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ADB = "D:/Android/Sdk/platform-tools/adb.exe"
PACKAGE = "com.travelpartner.dux02proof"
REMOTE_XML = "/sdcard/dux02-proof-window.xml"
parser = argparse.ArgumentParser()
parser.add_argument("--device", required=True)
parser.add_argument("--smoke", action="store_true")
parser.add_argument("--appearance", choices=["light", "dark"], default="light")
parser.add_argument("--interaction", action="store_true")
parser.add_argument("--font-scale", choices=["1.0", "1.45", "2.0"], default="1.0")
parser.add_argument("--viewport", choices=["full", "360"], default="full")
parser.add_argument("--modes", nargs="+", choices=["ready", "busy", "unavailable", "invalid", "offline", "conflict", "locked"])
parser.add_argument("--bounded", action="store_true", help="One install: seven normal states, large-font samples, dark/focus/pressed sample")
parser.add_argument("--focus-pair", action="store_true", help="One install: ready/keyboard/pressed regression in both appearances")
args = parser.parse_args()
assert re.fullmatch(r"[\w.:-]+", args.device), "Invalid explicit ADB target"
folder = ROOT / ".local/dux02-android" / datetime.now(UTC).strftime("run-%Y%m%dT%H%M%SZ")
folder.mkdir(parents=True)


def adb(*command: str, check: bool = True, binary: bool = False, timeout: int = 30):
    for attempt in range(3):
        result = subprocess.run([ADB, "-s", args.device, *command], capture_output=True, timeout=timeout)
        transient = any(value in result.stderr for value in [b"(10055)", b"daemon still not running"])
        if not transient or attempt == 2:
            break
        time.sleep(.75)
        subprocess.run([ADB, "connect", args.device], capture_output=True, timeout=15)
    if check and result.returncode:
        raise RuntimeError("ADB command failed: " + command[0] + " " + result.stderr.decode(errors="replace").replace(args.device, "[device]"))
    return result.stdout if binary else result.stdout.decode("utf-8", errors="replace").strip()


def shell(*command: str, **kwargs):
    return adb("shell", *command, **kwargs)


def foreground():
    # Android/OEM dumps vary in casing and may expose a transient empty resumed
    # field. Require the focused native window to belong to this proof; retry
    # briefly instead of mistaking that transient for an application transition.
    for _ in range(4):
        windows = shell("dumpsys", "window", "windows")
        focus = [line for line in windows.splitlines() if "mcurrentfocus" in line.lower()]
        if any(PACKAGE in line for line in focus):
            return
        activity = shell("dumpsys", "activity", "activities")
        resumed = [line for line in activity.splitlines() if "resumedactivity" in line.lower()]
        if not focus and any(PACKAGE in line for line in resumed):
            return
        time.sleep(.3)
    report["foreground_probe"] = {
        "proof_activity_listed": PACKAGE in activity,
        "proof_resumed": any(PACKAGE in line for line in resumed),
        "focus_field_present": bool(focus),
        "proof_focus": any(PACKAGE in line for line in focus),
        "own_resumed_lines": [line.strip() for line in resumed if PACKAGE in line],
    }
    raise AssertionError("Proof is not foreground; refusing to capture another app")


def dump():
    foreground()
    shell("uiautomator", "dump", REMOTE_XML, timeout=20)
    raw = shell("cat", REMOTE_XML)
    return ET.fromstring(raw)


def bounds(node):
    return tuple(map(int, re.findall(r"\d+", node.attrib.get("bounds", ""))))


def node(tree, *, desc=None, resource=None):
    for item in tree.iter("node"):
        a = item.attrib
        if (desc is not None and a.get("content-desc") == desc) or (resource is not None and a.get("resource-id", "").split("/")[-1] == resource):
            b = bounds(item)
            if len(b) == 4 and b[2] > b[0] and b[3] > b[1]:
                return item
    return None


def tap(item):
    x1, y1, x2, y2 = bounds(item)
    shell("input", "tap", str((x1+x2)//2), str((y1+y2)//2))
    time.sleep(.25)


def swipe(up: bool):
    shell("input", "swipe", "610", "2200" if up else "700", "610", "700" if up else "2200", "220")
    time.sleep(.15)


def top():
    for _ in range(3):
        swipe(False)


def find(*, desc=None, resource=None, scroll=False):
    for _ in range(5 if scroll else 1):
        tree = dump()
        match = node(tree, desc=desc, resource=resource)
        if match is not None:
            return match
        if scroll:
            swipe(True)
    raise AssertionError(f"Native target unavailable: {desc or resource}")


def metrics(tree):
    for item in tree.iter("node"):
        text = item.attrib.get("content-desc", "")
        if text.startswith("DUX02_METRICS "):
            return json.loads(text.removeprefix("DUX02_METRICS "))
    raise AssertionError("Native runtime diagnostics missing")


def capture(name):
    tree = dump()
    (folder / (name + ".xml")).write_bytes(ET.tostring(tree, encoding="utf-8"))
    png = adb("exec-out", "screencap", "-p", binary=True)
    assert png.startswith(b"\x89PNG"), "Screenshot capture failed"
    (folder / (name + ".png")).write_bytes(png)
    return tree


subprocess.run([ADB, "connect", args.device], capture_output=True, timeout=15)
for attempt in range(10):
    if adb("get-state", check=False) == "device":
        break
    time.sleep(.5)
else:
    raise RuntimeError("Explicit current ADB device did not become online")
original_scale = shell("settings", "get", "system", "font_scale")
before = {
    "model": shell("getprop", "ro.product.model"),
    "android": shell("getprop", "ro.build.version.release"),
    "api": shell("getprop", "ro.build.version.sdk"),
    "font_scale": original_scale,
    "size": shell("wm", "size"), "density": shell("wm", "density"),
    "production_package": shell("pm", "path", "com.travelpartner.mobile", check=False),
}
assert not shell("pm", "path", PACKAGE, check=False), "A pre-existing proof app must not be overwritten"
build = json.loads((ROOT / ".local/dux02-android/latest-build.json").read_text())
apk = Path(build["apk"])
assert apk.resolve().is_relative_to((ROOT / ".local/dux02-android").resolve())
assert hashlib.sha256(apk.read_bytes()).hexdigest() == build["sha256"]
assert build["package"] == PACKAGE
results = []
installed = False
scale_changed = False
report = {"before": before, "build_sha256": build["sha256"], "appearance": args.appearance, "cases": results, "interactions": []}
try:
    install = adb("install", str(apk), timeout=90)
    assert "Success" in install, "Proof APK installation not confirmed"
    installed = True
    contexts = [(args.font_scale, args.viewport, args.appearance)] if args.smoke else [(s,v,args.appearance) for s,v in [("1.0", "full"), ("1.0", "360"), ("1.45", "full"), ("1.45", "360"), ("2.0", "full")]]
    if args.bounded:
        contexts = [("1.0", "full", "light"), ("1.45", "360", "light"), ("2.0", "360", "light"), ("1.0", "full", "dark")]
    if args.focus_pair:
        contexts = [("1.0", "full", "light"), ("1.0", "full", "dark")]
    for context_index, (scale, viewport, appearance) in enumerate(contexts):
        shell("settings", "put", "system", "font_scale", scale)
        scale_changed = True
        shell("am", "force-stop", PACKAGE)
        shell("am", "start", "-n", PACKAGE + "/.MainActivity")
        time.sleep(3)
        top()
        if viewport == "360":
            tap(find(desc="Toggle proof width"))
        if appearance == "dark":
            tap(find(desc="Toggle proof appearance"))
        context = f"font-{scale}-width-{viewport}" + ("-dark" if appearance == "dark" else "")
        baseline_tree = capture(context + "-ready-top")
        baseline = metrics(baseline_tree)
        assert baseline["mode"] == "ready" and baseline["fontFamily"] == "sans-serif"
        modes = args.modes or (["ready"] if args.smoke else ["ready", "busy", "unavailable", "invalid", "offline", "conflict", "locked"])
        if args.bounded:
            modes = (["ready", "busy", "unavailable", "invalid", "offline", "conflict", "locked"] if context_index == 0 else ["ready"] if appearance == "dark" else ["ready", "busy", "conflict"])
        if args.focus_pair:
            modes = ["ready"]
        for mode in modes:
            top()
            if mode != "ready":
                tap(find(desc="Proof state " + mode))
            time.sleep(.4)
            name = context + "-" + mode
            tree = capture(name + "-top")
            native = metrics(tree)
            assert native["mode"] == mode, (context, mode, native["mode"])
            result = {"context": context, "requested_scale": float(scale), "mode": mode, "runtime": native}
            if mode != "locked":
                button = node(tree, resource="save")
                assert button is not None, "Primary action must be visible"
                b = bounds(button)
                result["primary_bounds_px"] = b
                result["primary_height_dp"] = round((b[3]-b[1])/native["pixelRatio"], 2)
                assert result["primary_height_dp"] >= 48, "Primary native target too small"
                if mode in ("busy", "unavailable"):
                    assert button.attrib.get("enabled") == "false", "Blocked action must be native-disabled"
                    old_writes = native["writes"]
                    tap(button); tap(button)
                    assert metrics(dump())["writes"] == old_writes, "Disabled/busy action executed"
                for key, lines in native["observations"].items():
                    box = native["observations"].get(key.removesuffix(":lines") + ":box") if key.endswith(":lines") else None
                    if box:
                        assert all(line["width"] <= box["width"] + 1 for line in lines), (context, mode, key, "text exceeds native width")
            else:
                assert node(tree, resource="trip-name") is None, "Locked proof exposed form"
                assert node(tree, resource="unlock") is not None
            swipe(True)
            lower = capture(name + "-lower")
            if mode == "unavailable":
                tap(find(desc="Planning day 1, Tokyo", scroll=True)); top()
                assert metrics(dump())["mode"] == "ready", "Day selection did not restore eligibility"
            if mode == "invalid":
                top(); tap(find(resource="trip-name", scroll=True))
                shell("input", "text", "Kyoto"); shell("input", "keyevent", "4"); top()
                assert metrics(dump())["mode"] == "ready", "Valid input did not clear error"
            if mode == "conflict":
                top(); tap(find(resource="review"))
                assert metrics(dump())["mode"] == "conflict", "Keep draft silently cleared conflict"
            if mode == "ready":
                top()
                primary = find(resource="save", scroll=True)
                tap(primary); tap(primary)
                top()
                activated = metrics(dump())
                assert activated["mode"] == "busy" and activated["writes"] == native["writes"] + 1, "Ready action did not start exactly one save"
                result["ready_repeat_press"] = "one save only"
                tap(find(desc="Proof state ready"))
            results.append(result)
            (folder / "results.json").write_text(json.dumps(report, indent=2))
            print(json.dumps({"context": context, "mode": mode, "actual_font_scale": native["fontScale"], "result": "PASS"}), flush=True)
        if args.interaction or args.focus_pair or (args.bounded and appearance == "dark"):
            top()
            focus_trace = []
            for _ in range(18):
                shell("input", "keyevent", "61")
                current = dump()
                focused = [n for n in current.iter("node") if n.attrib.get("focused") == "true"]
                focus_trace.extend(n.attrib.get("resource-id", "") for n in focused)
                if any(n.attrib.get("resource-id") == "save" for n in focused):
                    break
            else:
                raise AssertionError("Primary action not reachable with native Tab focus")
            capture(context + "-focus")
            primary = find(resource="save")
            old_writes = metrics(dump())["writes"]
            shell("input", "keyevent", "66")
            top()
            assert metrics(dump())["writes"] == old_writes + 1, "Focused Enter did not activate primary"
            tap(find(desc="Proof state ready"))
            primary = find(resource="save")
            x1, y1, x2, y2 = bounds(primary)
            x, y = str((x1+x2)//2), str((y1+y2)//2)
            foreground()
            hold = subprocess.Popen([ADB, "-s", args.device, "shell", "input", "swipe", x, y, x, y, "2500"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                time.sleep(.5)
                png = adb("exec-out", "screencap", "-p", binary=True)
                assert png.startswith(b"\x89PNG")
                (folder / (context + "-pressed.png")).write_bytes(png)
            finally:
                hold.communicate(timeout=10)
            assert hold.returncode == 0
            report["interaction"] = {"appearance": appearance, "native_tab_focus": "PASS", "enter_activation": "PASS", "pressed_capture": context + "-pressed.png", "primary_bounds_px": bounds(primary), "focus_trace": focus_trace}
            report["interactions"].append(report["interaction"])
            print(json.dumps({"interaction": "PASS", "appearance": appearance}), flush=True)
    report["status"] = "PASS"
except Exception as exc:
    report["status"] = "FAILED"
    report["error"] = str(exc).replace(args.device, "[current-device]")
    print(json.dumps({"status": "FAILED", "error": report["error"]}), flush=True)
    raise
finally:
    cleanup_errors = []
    cleanup_commands = []
    if scale_changed:
        cleanup_commands.append(("settings", "put", "system", "font_scale", original_scale))
    if installed:
        cleanup_commands.extend([("rm", "-f", REMOTE_XML), ("input", "keyevent", "3")])
    for command in cleanup_commands:
        try:
            shell(*command)
        except Exception:
            cleanup_errors.append(" ".join(command[:2]))
    if installed:
        try:
            adb("uninstall", PACKAGE, timeout=30)
        except Exception:
            cleanup_errors.append("uninstall proof")
    report["after"] = {"font_scale": shell("settings", "get", "system", "font_scale"), "size": shell("wm", "size"), "density": shell("wm", "density"), "proof_installed": bool(shell("pm", "path", PACKAGE, check=False)), "production_package_unchanged": shell("pm", "path", "com.travelpartner.mobile", check=False) == before["production_package"], "cleanup_errors": cleanup_errors}
    (folder / "results.json").write_text(json.dumps(report, indent=2))
    print("NATIVE_PROOF_REPORT " + str(folder / "results.json"), flush=True)
    assert report["after"]["font_scale"] == original_scale, "Font scale restoration failed"
    assert not report["after"]["proof_installed"] and not cleanup_errors, "Proof cleanup incomplete"
