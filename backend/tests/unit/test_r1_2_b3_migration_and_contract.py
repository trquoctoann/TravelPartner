"""Fast Stage A verification tests for R1.2-B3 migration 0010, ORM metadata, and contract."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory

from travel_partner.platform.models import Base, TzdbAuditCheckpointModel
from travel_partner.platform.schema_manifest import load_schema_manifest
from travel_partner.platform.worker_db import WORKER_DB_FUNCTIONS

BACKEND_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_ROOT.parent


def test_migration_0011_chains_from_0010_and_matches_schema_manifest() -> None:
    alembic_cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
    script_dir = ScriptDirectory.from_config(alembic_cfg)
    assert script_dir.get_heads() == ["20261215_0011"]

    rev10 = script_dir.get_revision("20261214_0010")
    assert rev10 is not None
    assert rev10.down_revision == "20261214_0009"

    rev11 = script_dir.get_revision("20261215_0011")
    assert rev11 is not None
    assert rev11.down_revision == "20261214_0010"

    manifest = load_schema_manifest()
    assert manifest.minimum_revision == "20261215_0011"
    assert "20261215_0011" in manifest.compatible_revisions
    assert len(WORKER_DB_FUNCTIONS) == 5


def test_orm_metadata_includes_tzdb_audit_checkpoints() -> None:
    assert "tzdb_audit_checkpoints" in Base.metadata.tables
    tbl = Base.metadata.tables["tzdb_audit_checkpoints"]
    assert set(tbl.columns.keys()) == {
        "plan_id",
        "plan_revision",
        "audited_tzdb_version",
        "trip_id",
        "finding_count",
        "outcome",
        "audited_at",
    }
    assert TzdbAuditCheckpointModel.__tablename__ == "tzdb_audit_checkpoints"


def test_migration_0010_offline_sql_preserves_candidate_1_five_function_boundary() -> None:
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("TP_") and not k.upper().startswith("PG")
    }
    clean_env["TP_DB_MIGRATOR_URL"] = (
        "postgresql+psycopg://tp_migrator:offline@127.0.0.1:5432/travel_partner_test"
    )
    up_proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "20261214_0009:20261214_0010", "--sql"],
        cwd=BACKEND_ROOT,
        env=clean_env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert up_proc.returncode == 0, up_proc.stderr
    sql_out = up_proc.stdout
    assert "CREATE TABLE tzdb_audit_checkpoints" in sql_out
    assert "REVOKE ALL ON TABLE public.tzdb_audit_checkpoints FROM PUBLIC, tp_app;" in sql_out
    assert "GRANT SELECT, INSERT ON TABLE public.tzdb_audit_checkpoints TO tp_worker;" in sql_out
    assert "CREATE FUNCTION public.worker_apply_trip_lifecycle_transition" in sql_out
    assert "CREATE OR REPLACE FUNCTION public.worker_list_plans_for_tzdb_audit" in sql_out
    assert "SET search_path = pg_catalog, public" in sql_out
    assert "GRANT EXECUTE ON FUNCTION public.worker_apply_trip_lifecycle_transition" in sql_out
    assert "GRANT EXECUTE ON FUNCTION public.worker_list_plans_for_tzdb_audit" in sql_out

    down_proc = subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "20261214_0010:20261214_0009", "--sql"],
        cwd=BACKEND_ROOT,
        env=clean_env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert down_proc.returncode == 0, down_proc.stderr
    assert "DROP TABLE tzdb_audit_checkpoints" in down_proc.stdout

    up11_proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "20261214_0010:20261215_0011", "--sql"],
        cwd=BACKEND_ROOT,
        env=clean_env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert up11_proc.returncode == 0, up11_proc.stderr
    sql11 = up11_proc.stdout
    assert "CREATE OR REPLACE FUNCTION public.worker_list_plans_for_tzdb_audit" in sql11
    assert "FOR SHARE OF t;" in sql11
    assert "FOR SHARE OF p;" in sql11
    assert sql11.index("FOR SHARE OF t;") < sql11.index("FOR SHARE OF p;")
    assert "ORDER BY cand.trip_id ASC" in sql11
    assert "SET search_path = pg_catalog, public" in sql11
    assert "GRANT EXECUTE ON FUNCTION public.worker_list_plans_for_tzdb_audit" in sql11

    down11_proc = subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "20261215_0011:20261214_0010", "--sql"],
        cwd=BACKEND_ROOT,
        env=clean_env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert down11_proc.returncode == 0, down11_proc.stderr
    assert (
        "CREATE OR REPLACE FUNCTION public.worker_list_plans_for_tzdb_audit" in down11_proc.stdout
    )


def test_sync_v3_contract_documents_all_b3_commands_and_previews() -> None:
    contract = (REPO_ROOT / "engineering" / "sync-v3-contract.md").read_text(encoding="utf-8")
    for required_token in (
        "trip.activate",
        "trip.complete",
        "trip.cancel",
        "trip.archive",
        "trip.restore",
        "trip.update_boundaries",
        "trip.settings.update",
        "POST /api/v1/trips/{trip_id}/cancel/preview",
        "POST /api/v1/trips/{trip_id}/boundaries/preview",
        "previous_status",
        "alert_settings",
        "DEFERRED_OUTBOX_EVENT_TYPES",
        "tzdb_audit_checkpoints",
    ):
        assert required_token in contract, f"Missing {required_token} in sync-v3-contract.md"
