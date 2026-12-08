"""Unit tests for the dev-only R1.1-B7-B Category 5 loopback fault-injection proxy."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

REPO_ROOT = Path(__file__).resolve().parents[3]
PROXY_SCRIPT = REPO_ROOT / "backend" / "scripts" / "b7_fault_proxy.py"


def _load_proxy_module() -> Any:
    spec = importlib.util.spec_from_file_location("b7_fault_proxy", PROXY_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["b7_fault_proxy"] = module
    spec.loader.exec_module(module)
    return module


def test_b7_fault_proxy_rejects_non_loopback_hosts_and_invalid_phases() -> None:
    mod = _load_proxy_module()
    with pytest.raises(ValueError, match="non-loopback"):
        mod.validate_upstream_url("http://192.168.1.50:8010")
    with pytest.raises(ValueError, match="non-loopback"):
        mod.validate_upstream_url("https://example.com")
    with pytest.raises(ValueError, match="Unsupported proxy phase"):
        mod.normalize_phase("INVALID_PHASE")


async def test_b7_fault_proxy_deterministic_four_phase_sequence_and_cleanup(
    tmp_path: Path,
) -> None:
    mod = _load_proxy_module()

    upstream_commands: list[dict[str, Any]] = []
    upstream_changes_calls: list[str] = []
    return_410_on_changes = False

    upstream = FastAPI()

    @upstream.post("/api/v1/sync/commands")
    async def upstream_cmd(request: Request) -> JSONResponse:
        body = await request.json()
        upstream_commands.append(body)
        status = 201 if body["command_type"] == "trip.create" else 200
        return JSONResponse(
            status_code=status,
            content={"operation_id": body["operation_id"], "replayed": False, "version": 1},
        )

    @upstream.get("/api/v1/sync/changes")
    async def upstream_changes(cursor: str = "v2:0:0") -> JSONResponse:
        upstream_changes_calls.append(cursor)
        if return_410_on_changes:
            return JSONResponse(status_code=410, content={"code": "SYNC_CURSOR_EXPIRED"})
        return JSONResponse(
            status_code=200,
            content={"changes": [], "next_cursor": "v2:100:50", "has_more": True},
        )

    @upstream.get("/api/v1/sync/snapshot")
    async def upstream_snapshot() -> JSONResponse:
        return JSONResponse(
            status_code=200,
            content={"protocol_version": 2, "snapshot_cursor": "v2:100:51"},
        )

    phase_file = tmp_path / "proxy_phase.txt"
    phase_file.write_text("SEED_AND_DROP_FINALIZE_ACK\n", encoding="utf-8")

    proxy_app, state = mod.create_fault_proxy_app(
        upstream_url="http://127.0.0.1:8010",
        phase_file=phase_file,
        filler_count=4,
        upstream_transport=httpx.ASGITransport(app=upstream),
    )

    transport = httpx.ASGITransport(app=proxy_app)
    headers = {"Authorization": "Bearer synthetic-test-token"}
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        # Phase 1: SEED_AND_DROP_FINALIZE_ACK seeds 4 filler changes, commits finalize upstream,
        # and returns 503 to client.
        r_fin = await client.post(
            "/api/v1/sync/commands",
            json={
                "operation_id": "op-fin-1",
                "command_type": "trip.finalize_route",
                "entity_id": "trip-1",
            },
            headers=headers,
        )
        assert r_fin.status_code == 503
        assert r_fin.json()["code"] == "PROXY_INJECTED_LOST_ACK"
        assert state.filler_changes_seeded == 4
        assert state.finalize_committed is True
        assert state.auto_armed_pull_barrier is True
        assert state.phase == "HOLD_PAGE_2"
        assert phase_file.read_text(encoding="utf-8").strip() == "HOLD_PAGE_2"
        assert [c["command_type"] for c in upstream_commands] == [
            "trip.create",
            "trip.update",
            "trip.update",
            "trip.update",
            "trip.finalize_route",
        ]
        # Verify base_version sequence 1, 2, 3 on filler updates.
        assert [c["base_version"] for c in upstream_commands[1:4]] == [1, 2, 3]

        # Automatic client retry BEFORE manual operator phase switch:
        # 1) Retried finalize push stays held with 503 so pending op is never cleared early.
        r_auto_push = await client.post(
            "/api/v1/sync/commands",
            json={
                "operation_id": "op-fin-1",
                "command_type": "trip.finalize_route",
                "entity_id": "trip-1",
            },
            headers=headers,
        )
        assert r_auto_push.status_code == 503
        assert r_auto_push.json()["code"] == "PROXY_INJECTED_LOST_ACK"
        # 2) Incremental pull passes Page 1 and immediately blocks Page 2 with 503.
        r_p1 = await client.get("/api/v1/sync/changes?protocol_version=2&cursor=v2:0:0")
        assert r_p1.status_code == 200
        assert state.page1_next_cursor == "v2:100:50"
        r_p2 = await client.get("/api/v1/sync/changes?protocol_version=2&cursor=v2:100:50")
        assert r_p2.status_code == 503
        assert r_p2.json()["code"] == "PROXY_INJECTED_PAGE2_HOLD"
        # Redundant manual write of HOLD_PAGE_2 keeps Page 2 locked.
        phase_file.write_text("HOLD_PAGE_2\n", encoding="utf-8")
        r_p2_again = await client.get("/api/v1/sync/changes?protocol_version=2&cursor=v2:100:50")
        assert r_p2_again.status_code == 503
        assert r_p2_again.json()["code"] == "PROXY_INJECTED_PAGE2_HOLD"

        # Phase 3: ALLOW_410_AND_SNAPSHOT_HOLD_PUSH passes 410 + snapshot and holds push replay.
        return_410_on_changes = True
        r_set = await client.post(
            "/_proxy/phase",
            json={"phase": "ALLOW_410_AND_SNAPSHOT_HOLD_PUSH"},
        )
        assert r_set.status_code == 200
        r_410 = await client.get("/api/v1/sync/changes?protocol_version=2&cursor=v2:100:50")
        assert r_410.status_code == 410
        r_snap = await client.get("/api/v1/sync/snapshot?protocol_version=2")
        assert r_snap.status_code == 200
        r_push_held = await client.post(
            "/api/v1/sync/commands",
            json={"operation_id": "op-fin-1", "command_type": "trip.finalize_route"},
            headers=headers,
        )
        assert r_push_held.status_code == 503
        assert r_push_held.json()["code"] == "PROXY_INJECTED_DEFERRED_REPLAY_HOLD"

        # Phase 4: PASSTHROUGH allows replay cleanly.
        phase_file.write_text("PASSTHROUGH\n", encoding="utf-8")
        r_replay = await client.post(
            "/api/v1/sync/commands",
            json={"operation_id": "op-fin-1", "command_type": "trip.finalize_route"},
            headers=headers,
        )
        assert r_replay.status_code == 200

        # State endpoint must never expose Authorization headers or Bearer tokens.
        r_state = await client.get("/_proxy/state")
        assert r_state.status_code == 200
        assert "synthetic-test-token" not in r_state.text

        # Cleanup endpoint soft-deletes the seeded filler trip cleanly.
        r_clean = await client.post("/_proxy/cleanup-filler", headers=headers)
        assert r_clean.status_code == 200
        assert r_clean.json()["deleted"] is True
        assert upstream_commands[-1]["command_type"] == "trip.delete"
        assert upstream_commands[-1]["base_version"] == 4
