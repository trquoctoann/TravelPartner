"""Operator-only native semantic driver. Raw observations always stay under ignored .local/."""

from __future__ import annotations

import base64
import datetime as dt
import json
from pathlib import Path
import subprocess
import time
from typing import Any


class NativeDriver:
    def __init__(self, *, serial: str, adb: str, output: Path, redact_content: bool = False,
                 settle_snapshots: bool = True) -> None:
        local = Path(__file__).resolve().parents[2] / ".local"
        self.output = output.resolve()
        if not self.output.is_relative_to(local.resolve()):
            raise ValueError("Raw output must be under repository .local/")
        self.output.mkdir(parents=True, exist_ok=True)
        self.serial, self.adb, self.sequence = serial, adb, 0
        self.redact_content = redact_content
        self.settle_snapshots = settle_snapshots

    def shell(self, *args: str) -> str:
        result = subprocess.run(
            [self.adb, "-s", self.serial, "shell", *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
        )
        if result.returncode:
            raise RuntimeError("ADB action failed; inspect the current device/transport")
        return result.stdout

    def run(self, actions: list[dict[str, Any]], label: str) -> list[dict[str, Any]]:
        self.sequence += 1
        encoded = base64.b64encode(json.dumps(actions, ensure_ascii=False).encode()).decode()
        raw = self.shell("am", "instrument", "-w", "-e", "plan", encoded,"-e","redactContent",str(self.redact_content).lower(),
                         "com.travelpartner.b6probe/com.travelpartner.b6probe.Probe")
        name = f"{dt.datetime.now(dt.UTC).strftime('%Y%m%dT%H%M%S%f')}-{self.sequence:04}-{label}.txt"
        path = self.output / name
        with path.open("x", encoding="utf-8") as receipt:
            receipt.write(raw)
        for line in raw.splitlines():
            if line.startswith("INSTRUMENTATION_RESULT: result="):
                return json.loads(line.split("result=", 1)[1])
        raise AssertionError(f"Native observation failed: {path.name}; partial results retained")

    def nodes(self, label: str = "snapshot") -> list[dict[str, Any]]:
        result = self.run([{"action": "dump", "settle": self.settle_snapshots}], label)[0]
        if result.get("root_package") != "com.travelpartner.mobile":
            raise AssertionError("Product is not the active accessible window; wake/unlock normally")
        return result["nodes"]

    @staticmethod
    def by_id(nodes: list[dict[str, Any]], identity: str) -> dict[str, Any] | None:
        return next((node for node in nodes if node["id"] == identity and node["visible"]), None)

    def ensure(self, identity: str, *, scroll_limit: int = 10) -> dict[str, Any]:
        for attempt in range(scroll_limit + 1):
            nodes = self.nodes("find")
            node = self.by_id(nodes, identity)
            if node is not None:
                return node
            if attempt == scroll_limit:
                break
            target = next((row for row in nodes if row["id"] == identity), None)
            viewport = next((row for row in nodes
                             if row["class"] == "android.widget.ScrollView" and row["visible"]), None)
            backward = bool(target and viewport and
                            (int(target["bounds"].split()[1]) < int(viewport["bounds"].split()[1]) or
                             int(target["bounds"].split()[3]) <= int(viewport["bounds"].split()[1])))
            self.run([{"action": "scroll", "class": "android.widget.ScrollView",
                       "backward": backward}], "scroll-to-target")
        raise AssertionError(f"Visible target absent after bounded scrolling: {identity}")

    def set_text(self, identity: str, value: str) -> None:
        self.ensure(identity)
        self.run([{"action": "setText", "id": identity, "value": value}], "edit-field")

    def tap(self, identity: str) -> None:
        if not self.ensure(identity)["enabled"]:
            raise AssertionError(f"Target disabled: {identity}")
        self.run([{"action": "tap", "id": identity}], "touch-target")

    def wait_id(self, identity: str) -> None:
        self.run([{"action": "wait", "id": identity}], "wait-destination")

    def open_route(self, uri: str, ready_id: str) -> None:
        self.run([{"action": "open", "uri": uri, "ready": {"id": ready_id, "enabled": True}}], "open-route")

    def wait_changed_text(self, identity: str, before: str, *, timeout: float = 20) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            node = self.by_id(self.nodes("wait-new-receipt"), identity)
            key = "text_sha256" if self.redact_content else "text"
            if node is not None and node[key] != before:
                return node[key]
        raise AssertionError("No new receipt; an initially empty/loading projection is not success")

    def sync(self) -> list[dict[str, Any]]:
        deadline = time.monotonic() + 20
        before_node = None
        while time.monotonic() < deadline:
            nodes = self.nodes("wait-sync-idle")
            button = self.by_id(nodes, "sync-details-sync-now-button")
            before_node = self.by_id(nodes, "sync-details-last-synced")
            if button is not None and button["enabled"] and before_node is not None:
                break
        else:
            raise AssertionError("Current sync did not settle; competing presses remain forbidden")
        self.tap("sync-details-sync-now-button")
        self.wait_changed_text("sync-details-last-synced", before_node["text_sha256" if self.redact_content else "text"])
        return self.nodes("new-sync-result")

    def verify_text(self, identity: str, expected: str) -> dict[str, Any]:
        import hashlib
        self.ensure(identity)
        return self.run([{"action": "verify", "id": identity,
                          "sha256": hashlib.sha256(expected.encode()).hexdigest()}], "verify-digest")[0]

    def back(self) -> None:
        self.shell("input", "keyevent", "KEYCODE_BACK")
