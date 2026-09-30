from __future__ import annotations

import asyncio
import sys
from uuid import uuid4

import psycopg
import pytest
from sqlalchemy import Column, Integer, MetaData, Table, insert, select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import create_async_engine

pytestmark = pytest.mark.integration


async def test_sqlalchemy_async_psycopg_postgis_compatibility(app_db_url: str) -> None:
    if sys.platform == "win32":
        assert isinstance(asyncio.get_running_loop(), asyncio.SelectorEventLoop)

    engine = create_async_engine(app_db_url, echo=False, pool_pre_ping=True)
    try:
        async with engine.connect() as conn:
            pg_version = await conn.scalar(text("SHOW server_version"))
            postgis_version = await conn.scalar(text("SELECT PostGIS_Version()"))
            spatial_check = await conn.scalar(
                text(
                    "SELECT ST_Intersects("
                    "ST_GeogFromText('SRID=4326;POINT(106.7009 10.7769)'), "
                    "ST_GeogFromText('SRID=4326;POINT(106.7009 10.7769)')"
                    ")"
                )
            )
    finally:
        await engine.dispose()

    assert isinstance(pg_version, str) and pg_version.startswith("17.")
    assert isinstance(postgis_version, str) and postgis_version.startswith("3.")
    assert spatial_check is True


async def test_separate_migrator_and_app_roles_enforce_least_privilege(
    app_db_url: str,
    migrator_db_url: str,
) -> None:
    app_engine = create_async_engine(app_db_url, echo=False)
    migrator_engine = create_async_engine(migrator_db_url, echo=False)
    scratch_name = f"_role_check_{uuid4().hex[:12]}"
    metadata = MetaData()
    scratch_table = Table(
        scratch_name,
        metadata,
        Column("id", Integer, primary_key=True),
        schema="public",
    )
    try:
        async with app_engine.connect() as app_conn:
            app_row = (
                await app_conn.execute(
                    text(
                        "SELECT current_user, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb "
                        "FROM pg_roles WHERE rolname = current_user"
                    )
                )
            ).one()

        async with migrator_engine.connect() as mig_conn:
            mig_row = (
                await mig_conn.execute(
                    text(
                        "SELECT current_user, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb "
                        "FROM pg_roles WHERE rolname = current_user"
                    )
                )
            ).one()

        assert app_row[0] != mig_row[0]
        assert app_row[1] is False  # NOSUPERUSER
        assert app_row[2] is False  # NOBYPASSRLS
        assert app_row[3] is False  # NOCREATEROLE
        assert app_row[4] is False  # NOCREATEDB
        assert mig_row[1] is False  # NOSUPERUSER
        assert mig_row[2] is False  # NOBYPASSRLS

        # Runtime app role must be denied DDL execution.
        with pytest.raises(ProgrammingError) as exc_info:
            async with app_engine.begin() as app_conn:
                await app_conn.run_sync(metadata.create_all)
        assert isinstance(exc_info.value.orig, psycopg.errors.InsufficientPrivilege)

        # Migrator role can create/drop schema objects and default grants let app role read/write.
        async with migrator_engine.begin() as mig_conn:
            await mig_conn.run_sync(metadata.create_all)
            owner = await mig_conn.scalar(
                text("SELECT tableowner FROM pg_tables WHERE schemaname='public' AND tablename=:t"),
                {"t": scratch_name},
            )
            assert owner == mig_row[0]
            assert owner != app_row[0]

        async with app_engine.begin() as app_conn:
            await app_conn.execute(insert(scratch_table).values(id=42))
            val = await app_conn.scalar(select(scratch_table.c.id))
            assert val == 42
    finally:
        async with migrator_engine.begin() as mig_conn:
            await mig_conn.run_sync(metadata.drop_all)
        await app_engine.dispose()
        await migrator_engine.dispose()
