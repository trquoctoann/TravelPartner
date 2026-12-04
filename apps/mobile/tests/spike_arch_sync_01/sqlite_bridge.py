"""Real SQLite 3 JSON-RPC worker for mobile ARCH-01/SYNC-01 tests (stdlib sqlite3 only)."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import sys
import time
from typing import Any


def _write_response(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _row_to_dict(cursor: sqlite3.Cursor, row: tuple[Any, ...]) -> dict[str, Any]:
    cols = [desc[0] for desc in (cursor.description or ())]
    return dict(zip(cols, row, strict=True))


def main() -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    if len(sys.argv) != 2:
        sys.stderr.write("Usage: sqlite_bridge.py <db_path>\n")
        return 2

    db_path = sys.argv[1]
    conn = sqlite3.connect(db_path, isolation_level=None, timeout=10.0)
    try:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = FULL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")

        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            req_id: Any = None
            try:
                req = json.loads(line)
                req_id = req.get("id")
                op = req.get("op")
                sql = req.get("sql", "")
                params = req.get("params", [])

                if op == "exec":
                    # Run semicolon-separated DDL statements without implicit executescript commit
                    # side-effects when used outside transactions.
                    conn.executescript(sql)
                    _write_response({"id": req_id, "ok": True, "result": None})
                elif op == "run":
                    cur = conn.execute(sql, params)
                    _write_response(
                        {
                            "id": req_id,
                            "ok": True,
                            "result": {
                                "changes": cur.rowcount,
                                "lastInsertRowId": cur.lastrowid,
                            },
                        }
                    )
                elif op == "first":
                    cur = conn.execute(sql, params)
                    row = cur.fetchone()
                    _write_response(
                        {
                            "id": req_id,
                            "ok": True,
                            "result": _row_to_dict(cur, row) if row is not None else None,
                        }
                    )
                elif op == "all":
                    cur = conn.execute(sql, params)
                    rows = [_row_to_dict(cur, row) for row in cur.fetchall()]
                    _write_response({"id": req_id, "ok": True, "result": rows})
                elif op == "begin":
                    conn.execute("BEGIN IMMEDIATE;")
                    _write_response({"id": req_id, "ok": True, "result": None})
                elif op == "commit":
                    conn.execute("COMMIT;")
                    _write_response({"id": req_id, "ok": True, "result": None})
                elif op == "rollback":
                    if conn.in_transaction:
                        conn.execute("ROLLBACK;")
                    _write_response({"id": req_id, "ok": True, "result": None})
                elif op == "hang_after_uncommitted_write":
                    # Start an explicit transaction, flush an uncommitted row into WAL/journal,
                    # acknowledge to the parent test, and block until killed with SIGKILL.
                    conn.execute("BEGIN IMMEDIATE;")
                    conn.execute(sql, params)
                    _write_response(
                        {
                            "id": req_id,
                            "ok": True,
                            "result": {"pid": os.getpid(), "state": "uncommitted_waiting_for_kill"},
                        }
                    )
                    # Wait indefinitely until OS kills this process (never commits!).
                    while True:
                        time.sleep(60)
                elif op == "close":
                    conn.close()
                    _write_response({"id": req_id, "ok": True, "result": None})
                    return 0
                else:
                    _write_response(
                        {"id": req_id, "ok": False, "error": f"Unsupported bridge op: {op!r}"}
                    )
            except (sqlite3.Error, ValueError, KeyError, TypeError) as exc:
                _write_response(
                    {"id": req_id, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
                )
    finally:
        with contextlib.suppress(sqlite3.Error):
            conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
