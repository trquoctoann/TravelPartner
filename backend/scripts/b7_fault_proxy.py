"""Dev-only loopback HTTP fault-injection proxy for R1.1-B7-B Category 5 verification.

Strictly lives under `backend/scripts/` (outside `backend/src/` and excluded from production
Docker builds) and enforces loopback-only listen and upstream hosts (`127.0.0.1`, `localhost`,
`::1`).

Supports four deterministic phases (controlled via `--phase-file` or `POST /_proxy/phase`):
  - `PASSTHROUGH`: forward every request unmodified to upstream FastAPI.
  - `SEED_AND_DROP_FINALIZE_ACK`: forward non-finalize requests normally; on the first
    `POST /api/v1/sync/commands` with `command_type == "trip.finalize_route"`, first seed
    `filler_count` (default `48`) `sync_changes` rows on an auxiliary filler trip via upstream,
    then forward `trip.finalize_route` so upstream commits rows #49..#51 (`trip`, `trip_plan`,
    `trip_budget`), automatically arm `HOLD_PAGE_2` (updating `--phase-file` if configured so
    automatic client retries cannot bypass the Page 1 / Page 2 barrier or replay the finalize
    command before manual operator inspection), and return HTTP `503` to simulate a lost ACK.
  - `HOLD_PAGE_2`: pass the first `GET /api/v1/sync/changes` (`limit=50`, returning rows
    #1..#50 with `has_more=true`), return HTTP `503` on the second and subsequent page requests
    so `pullOnce()` halts deterministically at the exact Page 1 / Page 2 split, and hold
    `POST /api/v1/sync/commands` with HTTP `503` while `finalize_committed` is true so retries
    cannot clear the pending finalize operation prematurely.
  - `ALLOW_410_AND_SNAPSHOT_HOLD_PUSH`: forward `GET /api/v1/sync/changes` (`410` then
    post-snapshot `200` catch-up) and `GET /api/v1/sync/snapshot` (`200`), while returning
    HTTP `503` on `POST /api/v1/sync/commands` to hold deferred replay deterministically.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
VALID_PHASES: frozenset[str] = frozenset(
    {
        "PASSTHROUGH",
        "SEED_AND_DROP_FINALIZE_ACK",
        "HOLD_PAGE_2",
        "ALLOW_410_AND_SNAPSHOT_HOLD_PUSH",
    }
)
_HOP_BY_HOP_HEADERS: frozenset[str] = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)
_MAX_RECORDED_EVENTS = 200
_DEFAULT_FILLER_COUNT = 48
_SEEDER_DEVICE_ID = "b7-fault-proxy-seeder"


def _assert_loopback_host(host: str, *, label: str) -> str:
    normalized = host.strip().strip("[]").lower()
    if normalized not in LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing non-loopback {label} host {host!r}; "
            "b7_fault_proxy.py binds and forwards strictly on loopback."
        )
    return host.strip()


def validate_upstream_url(raw_url: str) -> str:
    parsed = urlparse(raw_url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"Invalid upstream URL: {raw_url!r}.")
    _assert_loopback_host(parsed.hostname, label="upstream")
    return raw_url.strip().rstrip("/")


def normalize_phase(raw_phase: str) -> str:
    cleaned = raw_phase.strip().upper()
    if cleaned not in VALID_PHASES:
        allowed = ", ".join(sorted(VALID_PHASES))
        raise ValueError(f"Unsupported proxy phase {raw_phase!r}; expected one of: {allowed}.")
    return cleaned


@dataclass
class FaultProxyState:
    """Mutable non-PII state tracking deterministic Category 5 fault injection."""

    upstream_url: str
    phase: str = "PASSTHROUGH"
    phase_file: Path | None = None
    filler_count: int = _DEFAULT_FILLER_COUNT
    filler_trip_id: str | None = None
    filler_version: int = 0
    filler_changes_seeded: int = 0
    finalize_committed: bool = False
    finalize_operation_id: str | None = None
    auto_armed_pull_barrier: bool = False
    page_pull_count_in_hold_phase: int = 0
    page1_next_cursor: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def set_phase(self, new_phase: str, *, persist_file: bool = True) -> str:
        normalized = normalize_phase(new_phase)
        if normalized != self.phase:
            self.phase = normalized
            if normalized == "HOLD_PAGE_2":
                self.page_pull_count_in_hold_phase = 0
            if normalized == "SEED_AND_DROP_FINALIZE_ACK":
                # Keep filler_trip_id if already seeded; reset only if starting fresh via reset.
                pass
        if persist_file and self.phase_file is not None:
            self.phase_file.parent.mkdir(parents=True, exist_ok=True)
            self.phase_file.write_text(normalized + "\n", encoding="utf-8")
        return normalized

    def refresh_phase_from_file(self) -> str:
        if self.phase_file is not None and self.phase_file.is_file():
            raw = self.phase_file.read_text(encoding="utf-8").strip()
            if raw:
                normalized = normalize_phase(raw)
                if normalized != self.phase:
                    self.set_phase(normalized, persist_file=False)
        return self.phase

    def record_event(
        self,
        *,
        method: str,
        path: str,
        upstream_status: int | None,
        client_status: int,
        note: str,
    ) -> None:
        self.events.append(
            {
                "at_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "phase": self.phase,
                "method": method,
                "path": path,
                "upstream_status": upstream_status,
                "client_status": client_status,
                "note": note,
            }
        )
        if len(self.events) > _MAX_RECORDED_EVENTS:
            self.events = self.events[-_MAX_RECORDED_EVENTS:]

    def snapshot(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "upstream_url": self.upstream_url,
            "filler_count": self.filler_count,
            "filler_trip_id": self.filler_trip_id,
            "filler_version": self.filler_version,
            "filler_changes_seeded": self.filler_changes_seeded,
            "finalize_committed": self.finalize_committed,
            "finalize_operation_id": self.finalize_operation_id,
            "auto_armed_pull_barrier": self.auto_armed_pull_barrier,
            "page_pull_count_in_hold_phase": self.page_pull_count_in_hold_phase,
            "page1_next_cursor": self.page1_next_cursor,
            "events": list(self.events),
        }


def _problem_503(code: str, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=503,
        media_type="application/problem+json",
        headers={"Retry-After": "1"},
        content={
            "type": "about:blank",
            "title": "Service Unavailable",
            "status": 503,
            "code": code,
            "detail": detail,
        },
    )


def _filter_forward_headers(headers: Any) -> dict[str, str]:
    filtered: dict[str, str] = {}
    for key, value in headers.items():
        if key.lower() not in _HOP_BY_HOP_HEADERS:
            filtered[key] = value
    return filtered


async def _seed_filler_changes(
    client: httpx.AsyncClient,
    *,
    state: FaultProxyState,
    auth_header: str,
) -> None:
    if state.filler_count < 1:
        return
    if state.filler_changes_seeded >= state.filler_count:
        return

    filler_trip_id = state.filler_trip_id or str(uuid4())
    state.filler_trip_id = filler_trip_id
    headers = {
        "Authorization": auth_header,
        "Content-Type": "application/json",
    }

    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    if state.filler_version == 0:
        create_body = {
            "operation_id": str(uuid4()),
            "device_id": _SEEDER_DEVICE_ID,
            "sync_protocol_version": 2,
            "command_type": "trip.create",
            "entity_id": filler_trip_id,
            "client_created_at": now_iso,
            "payload": {
                "title": "B7 Page Boundary Filler",
                "destination_summary": "Filler",
            },
        }
        create_resp = await client.post("/api/v1/sync/commands", json=create_body, headers=headers)
        if create_resp.status_code not in {200, 201}:
            raise RuntimeError(
                f"Filler trip.create failed upstream with HTTP {create_resp.status_code}."
            )
        state.filler_version = 1
        state.filler_changes_seeded = 1

    while state.filler_changes_seeded < state.filler_count:
        step = state.filler_changes_seeded
        update_body = {
            "operation_id": str(uuid4()),
            "device_id": _SEEDER_DEVICE_ID,
            "sync_protocol_version": 2,
            "command_type": "trip.update",
            "entity_id": filler_trip_id,
            "base_version": state.filler_version,
            "client_created_at": now_iso,
            "payload": {
                "notes": f"b7-page-boundary-filler-{step}",
            },
        }
        upd_resp = await client.post("/api/v1/sync/commands", json=update_body, headers=headers)
        if upd_resp.status_code != 200:
            raise RuntimeError(
                f"Filler trip.update #{step} failed upstream with HTTP {upd_resp.status_code}."
            )
        state.filler_version += 1
        state.filler_changes_seeded += 1


def create_fault_proxy_app(
    *,
    upstream_url: str,
    phase_file: Path | None = None,
    initial_phase: str = "PASSTHROUGH",
    filler_count: int = _DEFAULT_FILLER_COUNT,
    upstream_transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[FastAPI, FaultProxyState]:
    """Create the loopback fault-injection FastAPI proxy app (testable with ASGI transport)."""
    validated_upstream = validate_upstream_url(upstream_url)
    if filler_count < 0 or filler_count > 200:
        raise ValueError("filler_count must be between 0 and 200.")

    state = FaultProxyState(
        upstream_url=validated_upstream,
        phase=normalize_phase(initial_phase),
        phase_file=phase_file,
        filler_count=filler_count,
    )
    if phase_file is not None and phase_file.is_file():
        state.refresh_phase_from_file()

    app = FastAPI(title="TravelPartner B7 Fault Proxy (Dev Only)", docs_url=None, redoc_url=None)

    def _build_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=state.upstream_url,
            transport=upstream_transport,
            timeout=httpx.Timeout(30.0),
        )

    @app.get("/_proxy/state")
    async def get_proxy_state() -> JSONResponse:
        state.refresh_phase_from_file()
        return JSONResponse(status_code=200, content=state.snapshot())

    @app.post("/_proxy/phase")
    async def set_proxy_phase(request: Request) -> JSONResponse:
        body = await request.json()
        raw_phase = str(body.get("phase", ""))
        try:
            updated = state.set_phase(raw_phase, persist_file=True)
        except ValueError as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})
        if body.get("reset_counters"):
            state.filler_trip_id = None
            state.filler_version = 0
            state.filler_changes_seeded = 0
            state.finalize_committed = False
            state.finalize_operation_id = None
            state.auto_armed_pull_barrier = False
            state.page_pull_count_in_hold_phase = 0
            state.page1_next_cursor = None
            state.events.clear()
        return JSONResponse(status_code=200, content={"phase": updated, "state": state.snapshot()})

    @app.post("/_proxy/cleanup-filler")
    async def cleanup_filler(request: Request) -> JSONResponse:
        auth_header = request.headers.get("authorization")
        if not auth_header:
            return JSONResponse(
                status_code=400,
                content={"detail": "Authorization Bearer header is required to delete filler."},
            )
        if state.filler_trip_id is None or state.filler_version < 1:
            return JSONResponse(
                status_code=200,
                content={"deleted": False, "detail": "No filler trip recorded in proxy state."},
            )
        now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        del_body = {
            "operation_id": str(uuid4()),
            "device_id": _SEEDER_DEVICE_ID,
            "sync_protocol_version": 2,
            "command_type": "trip.delete",
            "entity_id": state.filler_trip_id,
            "base_version": state.filler_version,
            "client_created_at": now_iso,
            "payload": {},
        }
        async with _build_client() as client:
            resp = await client.post(
                "/api/v1/sync/commands",
                json=del_body,
                headers={"Authorization": auth_header, "Content-Type": "application/json"},
            )
        state.record_event(
            method="POST",
            path="/_proxy/cleanup-filler",
            upstream_status=resp.status_code,
            client_status=resp.status_code,
            note="soft_deleted_filler_trip" if resp.status_code == 200 else "filler_delete_failed",
        )
        if resp.status_code == 200:
            deleted_id = state.filler_trip_id
            state.filler_trip_id = None
            state.filler_version = 0
            state.filler_changes_seeded = 0
            return JSONResponse(
                status_code=200,
                content={"deleted": True, "filler_trip_id": deleted_id},
            )
        return JSONResponse(
            status_code=resp.status_code,
            content={"deleted": False, "upstream_status": resp.status_code},
        )

    @app.api_route(
        "/{full_path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    )
    async def proxy_all(full_path: str, request: Request) -> Response:
        rel_path = "/" + full_path.lstrip("/")
        query = request.url.query
        target = f"{rel_path}?{query}" if query else rel_path
        method = request.method.upper()
        body_bytes = await request.body()
        forward_headers = _filter_forward_headers(request.headers)

        async with state._lock:
            phase = state.refresh_phase_from_file()

            # Phase: SEED_AND_DROP_FINALIZE_ACK
            if (
                phase == "SEED_AND_DROP_FINALIZE_ACK"
                and method == "POST"
                and rel_path == "/api/v1/sync/commands"
            ):
                try:
                    parsed_body = json.loads(body_bytes.decode("utf-8"))
                except UnicodeDecodeError, json.JSONDecodeError:
                    parsed_body = {}
                if parsed_body.get("command_type") == "trip.finalize_route":
                    if state.finalize_committed:
                        state.record_event(
                            method=method,
                            path=rel_path,
                            upstream_status=None,
                            client_status=503,
                            note="held_duplicate_finalize_while_in_drop_phase",
                        )
                        return _problem_503(
                            "PROXY_INJECTED_LOST_ACK",
                            "Proxy intentionally holding finalize retry while in drop phase.",
                        )
                    auth_header = request.headers.get("authorization", "")
                    if not auth_header:
                        return _problem_503(
                            "PROXY_MISSING_AUTH",
                            "Authorization header required for deterministic filler seeding.",
                        )
                    async with _build_client() as client:
                        await _seed_filler_changes(client, state=state, auth_header=auth_header)
                        upstream_resp = await client.request(
                            method,
                            target,
                            content=body_bytes,
                            headers=forward_headers,
                        )
                    if upstream_resp.status_code not in {200, 201}:
                        state.record_event(
                            method=method,
                            path=rel_path,
                            upstream_status=upstream_resp.status_code,
                            client_status=upstream_resp.status_code,
                            note="finalize_upstream_rejected_passthrough",
                        )
                        return Response(
                            content=upstream_resp.content,
                            status_code=upstream_resp.status_code,
                            headers=_filter_forward_headers(upstream_resp.headers),
                        )
                    state.finalize_committed = True
                    op_id = parsed_body.get("operation_id")
                    state.finalize_operation_id = str(op_id) if op_id is not None else None
                    # Immediately arm the Page 1 / Page 2 pull & push barrier so automatic
                    # client retries after the 503 cannot consume all 51 changes or clear
                    # the pending finalize op before the operator inspects SQL.
                    state.set_phase("HOLD_PAGE_2", persist_file=True)
                    state.auto_armed_pull_barrier = True
                    state.record_event(
                        method=method,
                        path=rel_path,
                        upstream_status=upstream_resp.status_code,
                        client_status=503,
                        note=(
                            f"seeded_{state.filler_changes_seeded}_and_dropped_finalize_ack_"
                            "armed_hold_page_2"
                        ),
                    )
                    return _problem_503(
                        "PROXY_INJECTED_LOST_ACK",
                        "Upstream committed finalize after filler seeding; ACK intentionally "
                        "dropped and HOLD_PAGE_2 barrier automatically armed by b7_fault_proxy.",
                    )

            # Pull & push barrier: active in HOLD_PAGE_2 and also defensively whenever
            # finalize_committed is already true in SEED_AND_DROP_FINALIZE_ACK.
            in_pull_barrier = phase == "HOLD_PAGE_2" or (
                phase == "SEED_AND_DROP_FINALIZE_ACK" and state.finalize_committed
            )
            if (
                in_pull_barrier
                and state.finalize_committed
                and method == "POST"
                and rel_path == "/api/v1/sync/commands"
            ):
                state.record_event(
                    method=method,
                    path=rel_path,
                    upstream_status=None,
                    client_status=503,
                    note="held_push_while_pull_barrier_active",
                )
                return _problem_503(
                    "PROXY_INJECTED_LOST_ACK",
                    "Push intentionally held while Category 5 pull barrier is active.",
                )

            # Phase: HOLD_PAGE_2 (or post-drop SEED_AND_DROP_FINALIZE_ACK barrier)
            if in_pull_barrier and method == "GET" and rel_path == "/api/v1/sync/changes":
                state.page_pull_count_in_hold_phase += 1
                if state.page_pull_count_in_hold_phase >= 2:
                    state.record_event(
                        method=method,
                        path=rel_path,
                        upstream_status=None,
                        client_status=503,
                        note="held_page_2_sync_changes",
                    )
                    return _problem_503(
                        "PROXY_INJECTED_PAGE2_HOLD",
                        "Page 2 intentionally held by b7_fault_proxy after Page 1 committed.",
                    )
                async with _build_client() as client:
                    upstream_resp = await client.request(
                        method,
                        target,
                        content=body_bytes,
                        headers=forward_headers,
                    )
                if upstream_resp.status_code == 200:
                    try:
                        payload = upstream_resp.json()
                        next_cur = payload.get("next_cursor")
                        if isinstance(next_cur, str):
                            state.page1_next_cursor = next_cur
                    except ValueError:
                        pass
                state.record_event(
                    method=method,
                    path=rel_path,
                    upstream_status=upstream_resp.status_code,
                    client_status=upstream_resp.status_code,
                    note="passed_page_1_sync_changes",
                )
                return Response(
                    content=upstream_resp.content,
                    status_code=upstream_resp.status_code,
                    headers=_filter_forward_headers(upstream_resp.headers),
                )

            # Phase: ALLOW_410_AND_SNAPSHOT_HOLD_PUSH
            if (
                phase == "ALLOW_410_AND_SNAPSHOT_HOLD_PUSH"
                and method == "POST"
                and rel_path == "/api/v1/sync/commands"
            ):
                state.record_event(
                    method=method,
                    path=rel_path,
                    upstream_status=None,
                    client_status=503,
                    note="held_deferred_replay_push",
                )
                return _problem_503(
                    "PROXY_INJECTED_DEFERRED_REPLAY_HOLD",
                    "Push replay intentionally held after 410 snapshot recovery.",
                )

            # Default passthrough forwarding
            async with _build_client() as client:
                upstream_resp = await client.request(
                    method,
                    target,
                    content=body_bytes,
                    headers=forward_headers,
                )
            state.record_event(
                method=method,
                path=rel_path,
                upstream_status=upstream_resp.status_code,
                client_status=upstream_resp.status_code,
                note="passthrough",
            )
            return Response(
                content=upstream_resp.content,
                status_code=upstream_resp.status_code,
                headers=_filter_forward_headers(upstream_resp.headers),
            )

    return app, state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Loopback HTTP fault-injection proxy for R1.1-B7-B Category 5 verification."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (127.0.0.1).")
    parser.add_argument("--port", type=int, default=8000, help="Proxy listen port (default 8000).")
    parser.add_argument(
        "--upstream",
        default="http://127.0.0.1:8010",
        help="Upstream loopback FastAPI URL (default http://127.0.0.1:8010).",
    )
    parser.add_argument(
        "--phase-file",
        type=Path,
        default=None,
        help="Optional phase control file (re-read live on each request).",
    )
    parser.add_argument(
        "--initial-phase",
        default="PASSTHROUGH",
        choices=sorted(VALID_PHASES),
        help="Initial proxy phase (default PASSTHROUGH).",
    )
    parser.add_argument(
        "--filler-count",
        type=int,
        default=_DEFAULT_FILLER_COUNT,
        help="Number of filler sync_changes rows to seed before finalize (default 48).",
    )
    args = parser.parse_args(argv)

    bind_host = _assert_loopback_host(args.host, label="listen")
    validate_upstream_url(args.upstream)

    app, _ = create_fault_proxy_app(
        upstream_url=args.upstream,
        phase_file=args.phase_file,
        initial_phase=args.initial_phase,
        filler_count=args.filler_count,
    )
    uvicorn.run(app, host=bind_host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
