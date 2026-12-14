"""Fast Stage A verification tests for R1.2-B2 migration 0009, ORM metadata, and UUIDv5 keys."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID

from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory

import travel_partner.modules.accounts.infrastructure.models
import travel_partner.modules.execution.infrastructure.models
import travel_partner.modules.exploration.infrastructure.models
import travel_partner.modules.finance.infrastructure.models
import travel_partner.modules.itinerary.infrastructure.models
import travel_partner.modules.places.infrastructure.models
import travel_partner.modules.sync.infrastructure.models
import travel_partner.modules.trips.infrastructure.models  # noqa: F401
from travel_partner.modules.itinerary.domain.records import (
    deterministic_booking_uuid,
    deterministic_schedule_item_uuid,
)
from travel_partner.platform.models import Base
from travel_partner.platform.schema_manifest import load_schema_manifest

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def test_migration_0009_chains_from_0008_and_matches_schema_manifest() -> None:
    alembic_cfg = AlembicConfig(str(BACKEND_ROOT / "alembic.ini"))
    script_dir = ScriptDirectory.from_config(alembic_cfg)
    heads = script_dir.get_heads()
    assert heads == ["20261214_0010"]

    rev = script_dir.get_revision("20261214_0009")
    assert rev is not None
    assert rev.down_revision == "20261209_0008"

    manifest = load_schema_manifest()
    assert manifest.minimum_revision == "20261214_0010"
    assert "20261214_0010" in manifest.compatible_revisions


def test_orm_metadata_contains_all_b2_tables_and_additive_columns() -> None:
    expected_tables = {
        "bookings",
        "schedule_items",
        "trip_lodgings",
        "checklist_items",
        "budget_booking_commitments",
    }
    assert expected_tables.issubset(set(Base.metadata.tables.keys()))

    assert "transport_settings_json" in Base.metadata.tables["trip_legs"].columns
    place_cols = set(Base.metadata.tables["places"].columns.keys())
    assert {
        "requires_advance_booking",
        "advance_booking_lead_days",
        "suggested_duration_minutes",
        "peak_hours_json",
    }.issubset(place_cols)


def test_deterministic_uuidv5_backfill_identities() -> None:
    plan_a = UUID("11111111-1111-4111-8111-111111111111")
    plan_b = UUID("22222222-2222-4222-8222-222222222222")

    bk_1 = deterministic_booking_uuid(plan_a, "bk-hotel")
    bk_1_repeat = deterministic_booking_uuid(plan_a, "bk-hotel")
    bk_other_plan = deterministic_booking_uuid(plan_b, "bk-hotel")
    item_same_key = deterministic_schedule_item_uuid(plan_a, "bk-hotel")

    assert bk_1.version == 5
    assert item_same_key.version == 5
    assert bk_1 == bk_1_repeat
    assert bk_1 != bk_other_plan
    assert bk_1 != item_same_key


def test_migration_0009_offline_sql_generation_succeeds_with_rls_and_least_privilege() -> None:
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("TP_") and not k.upper().startswith("PG")
    }
    clean_env["TP_DB_MIGRATOR_URL"] = (
        "postgresql+psycopg://tp_migrator:offline@127.0.0.1:5432/travel_partner_test"
    )
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "20261209_0008:20261214_0009", "--sql"],
        cwd=BACKEND_ROOT,
        env=clean_env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    sql_out = proc.stdout
    for tbl in (
        "bookings",
        "schedule_items",
        "trip_lodgings",
        "checklist_items",
        "budget_booking_commitments",
    ):
        assert f"CREATE TABLE {tbl}" in sql_out
        assert f"ALTER TABLE public.{tbl} ENABLE ROW LEVEL SECURITY;" in sql_out
        assert f"GRANT SELECT, INSERT, UPDATE ON TABLE public.{tbl} TO tp_app;" in sql_out
        assert f"GRANT DELETE ON TABLE public.{tbl} TO tp_app" not in sql_out
        assert f"REVOKE ALL ON TABLE public.{tbl} FROM tp_worker;" in sql_out

    down_proc = subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "20261214_0009:20261209_0008", "--sql"],
        cwd=BACKEND_ROOT,
        env=clean_env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert down_proc.returncode == 0, down_proc.stderr
    assert "DROP TABLE budget_booking_commitments" in down_proc.stdout
    assert "DROP TABLE bookings" in down_proc.stdout
