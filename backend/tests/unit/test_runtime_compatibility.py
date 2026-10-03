import sys
from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import Column, Integer, MetaData, Table

from travel_partner.core.clock import FixedClock, SystemUtcClock
from travel_partner.platform.database import build_alembic_include_filters


def test_python_runtime_is_cpython_314_standard_gil() -> None:
    assert sys.version_info[:2] == (3, 14)
    assert sys.implementation.name == "cpython"
    # CPython 3.14 exposes _is_gil_enabled(); Batch A requires the standard GIL build.
    assert sys._is_gil_enabled() is True


def test_system_utc_clock_returns_aware_utc() -> None:
    now = SystemUtcClock().now()
    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)


def test_fixed_clock_enforces_utc_and_advances() -> None:
    start = datetime(2026, 9, 20, 10, 0, tzinfo=UTC)
    clock = FixedClock(start)

    assert clock.now() == start
    assert clock.advance(timedelta(minutes=5)) == start + timedelta(minutes=5)
    assert clock.now() == start + timedelta(minutes=5)


def test_fixed_clock_rejects_naive_or_non_utc_datetime() -> None:
    with pytest.raises(ValueError, match="UTC"):
        FixedClock(datetime(2026, 9, 20, 10, 0))

    bangkok = timezone(timedelta(hours=7))
    with pytest.raises(ValueError, match="UTC"):
        FixedClock(datetime(2026, 9, 20, 10, 0, tzinfo=bangkok))


def test_integration_db_safety_guard_rejects_dev_and_remote_targets() -> None:
    from tests.integration.conftest import (
        assert_no_unsafe_pg_env_overrides,
        assert_safe_test_database_url,
    )

    assert_safe_test_database_url(
        "postgresql+psycopg://tp_app:pw@127.0.0.1:5432/travel_partner_test"
    )
    assert_safe_test_database_url("postgresql+psycopg://tp_app:pw@localhost:5432/test")
    assert_safe_test_database_url(
        "postgresql+psycopg://tp_app:pw@[::1]:5432/travel_partner_test?sslmode=disable&connect_timeout=5"
    )

    with pytest.raises(ValueError, match="non-test database"):
        assert_safe_test_database_url(
            "postgresql+psycopg://tp_app:pw@127.0.0.1:5432/travel_partner"
        )

    with pytest.raises(ValueError, match="non-local host"):
        assert_safe_test_database_url(
            "postgresql+psycopg://tp_app:pw@db.staging.internal:5432/travel_partner_test"
        )

    assert_safe_test_database_url(
        "postgresql+psycopg://tp_app:pw@db.ci.internal:5432/travel_partner_test",
        allow_remote=True,
    )

    assert_no_unsafe_pg_env_overrides({"PATH": "/usr/bin", "PGHOSTADDR": ""})
    for forbidden_env in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
        with pytest.raises(ValueError, match=forbidden_env):
            assert_no_unsafe_pg_env_overrides({forbidden_env: "prod"})


@pytest.mark.parametrize(
    ("unsafe_url", "match"),
    [
        (
            "postgresql+psycopg://tp_app:pw@127.0.0.1:5432/travel_partner_test"
            "?dbname=travel_partner&host=example.invalid",
            "connection-target query parameter",
        ),
        (
            "postgresql+psycopg://tp_app:pw@127.0.0.1:5432/travel_partner_test?dbname=travel_partner",
            "connection-target query parameter",
        ),
        (
            "postgresql+psycopg://tp_app:pw@127.0.0.1:5432/travel_partner_test?DBNAME=travel_partner",
            "connection-target query parameter",
        ),
        (
            "postgresql+psycopg://tp_app:pw@127.0.0.1:5432/travel_partner_test?host=example.invalid",
            "connection-target query parameter",
        ),
        (
            "postgresql+psycopg://tp_app:pw@127.0.0.1:5432/travel_partner_test?hostaddr=198.51.100.10",
            "connection-target query parameter",
        ),
        (
            "postgresql+psycopg://tp_app:pw@127.0.0.1:5432/travel_partner_test?service=prod",
            "connection-target query parameter",
        ),
        (
            "postgresql+psycopg://tp_app:pw@127.0.0.1:5432/travel_partner_test"
            "?servicefile=/tmp/pg_service.conf",
            "connection-target query parameter",
        ),
        (
            "postgresql+psycopg://tp_app:pw@127.0.0.1:5432/travel_partner_test"
            "?conninfo=host%3Dexample.invalid%20dbname%3Dtravel_partner",
            "connection-target query parameter",
        ),
        (
            "postgresql+psycopg://tp_app:pw@127.0.0.1:5432/travel_partner_test"
            "?dbname=travel_partner_test&dbname=travel_partner",
            "connection-target query parameter",
        ),
        (
            "postgresql+psycopg://tp_app:pw@127.0.0.1,example.invalid:5432/travel_partner_test",
            "ambiguous or empty host",
        ),
        (
            "postgresql+psycopg://tp_app:pw@127.0.0.1:5432/"
            "postgresql%3A%2F%2Fexample.invalid%2Ftravel_partner_test",
            "non-test database",
        ),
    ],
)
def test_integration_db_safety_guard_rejects_query_and_target_overrides(
    unsafe_url: str,
    match: str,
) -> None:
    from tests.integration.conftest import assert_safe_test_database_url

    with pytest.raises(ValueError, match=match):
        assert_safe_test_database_url(unsafe_url)


def test_alembic_filters_preserve_ordinary_app_tables_and_exclude_extension_relations() -> None:
    # Simulate a PostGIS + postgis_topology database where an ordinary `public.layer` table
    # shadows `topology.layer` in search_path while `topology.topology` remains visible.
    ext_relations: frozenset[tuple[str | None, str]] = frozenset(
        {
            ("public", "spatial_ref_sys"),
            (None, "spatial_ref_sys"),
            ("topology", "topology"),
            (None, "topology"),
            ("topology", "layer"),
        }
    )
    include_name, include_object = build_alembic_include_filters(ext_relations)

    assert include_name("public", "schema", {}) is True
    assert include_name("topology", "schema", {}) is False
    assert include_name("layer", "table", {"schema_name": None}) is True
    assert include_name("layer", "table", {"schema_name": "public"}) is True
    assert include_name("layer", "table", {"schema_name": "topology"}) is False
    assert include_name("topology", "table", {"schema_name": None}) is False
    assert include_name("spatial_ref_sys", "table", {"schema_name": None}) is False
    assert include_name("spatial_ref_sys", "table", {"schema_name": "public"}) is False
    assert include_name("alembic_version", "table", {"schema_name": None}) is False
    assert include_name("alembic_version", "table", {"schema_name": "public"}) is False

    meta = MetaData()
    default_layer = Table("layer", meta, Column("id", Integer, primary_key=True))
    public_layer = Table(
        "layer", MetaData(), Column("id", Integer, primary_key=True), schema="public"
    )
    topo_layer = Table(
        "layer", MetaData(), Column("id", Integer, primary_key=True), schema="topology"
    )
    srs_table = Table("spatial_ref_sys", MetaData(), Column("srid", Integer, primary_key=True))

    assert include_object(default_layer, "layer", "table", True, None) is True
    assert include_object(public_layer, "layer", "table", True, None) is True
    assert include_object(topo_layer, "layer", "table", True, None) is False
    assert include_object(srs_table, "spatial_ref_sys", "table", True, None) is False

    # Offline fallback filters must remain schema-qualified and never hide `public.layer`.
    offline_include_name, offline_include_object = build_alembic_include_filters()
    assert offline_include_name("layer", "table", {"schema_name": None}) is True
    assert offline_include_name("layer", "table", {"schema_name": "public"}) is True
    assert offline_include_name("layer", "table", {"schema_name": "topology"}) is False
    assert offline_include_name("spatial_ref_sys", "table", {"schema_name": "public"}) is False
    assert offline_include_object(public_layer, "layer", "table", True, None) is True
    assert offline_include_object(topo_layer, "layer", "table", True, None) is False
