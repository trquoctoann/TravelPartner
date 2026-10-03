from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from travel_partner.core.ports import ReadinessStatus
from travel_partner.platform.observability import log_event

# Extension schemas and fallback PostGIS table names excluded from Alembic autogenerate diffs.
_EXTENSION_IGNORED_SCHEMAS: frozenset[str] = frozenset(
    {"topology", "tiger", "tiger_data", "pg_catalog", "information_schema"}
)
_EXTENSION_FALLBACK_TABLES: frozenset[str] = frozenset(
    {"spatial_ref_sys", "geometry_columns", "geography_columns", "topology", "layer"}
)


def load_extension_owned_relations(connection: Connection) -> frozenset[tuple[str, str]]:
    """Query pg_depend for all relations owned by installed extensions such as PostGIS."""
    rows = connection.execute(
        text(
            "SELECT n.nspname, c.relname "
            "FROM pg_depend d "
            "JOIN pg_class c ON d.objid = c.oid "
            "JOIN pg_namespace n ON c.relnamespace = n.oid "
            "WHERE d.deptype = 'e'"
        )
    ).all()
    return frozenset((str(row[0]), str(row[1])) for row in rows)


def build_alembic_include_filters(
    extension_relations: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[
    Callable[[str | None, str, Mapping[str, str | None]], bool],
    Callable[[Any, str | None, str, bool, Any], bool],
]:
    """Build Alembic include_name and include_object filters that ignore extension-owned objects."""

    def include_name(
        name: str | None,
        type_: str,
        parent_names: Mapping[str, str | None],
    ) -> bool:
        if type_ == "schema":
            return name not in _EXTENSION_IGNORED_SCHEMAS
        if type_ == "table" and name is not None:
            if name == "alembic_version" or name in _EXTENSION_FALLBACK_TABLES:
                return False
            schema = parent_names.get("schema_name") or "public"
            if schema in _EXTENSION_IGNORED_SCHEMAS:
                return False
            return (schema, name) not in extension_relations
        return True

    def include_object(
        obj: Any,
        name: str | None,
        type_: str,
        reflected: bool,
        compare_to: Any,
    ) -> bool:
        _ = compare_to
        if not reflected:
            return True
        if type_ == "table":
            schema = getattr(obj, "schema", None) or "public"
            if schema in _EXTENSION_IGNORED_SCHEMAS:
                return False
            if name in _EXTENSION_FALLBACK_TABLES or name == "alembic_version":
                return False
            return name is None or (schema, name) not in extension_relations

        parent_table = getattr(obj, "table", None)
        if parent_table is not None:
            table_schema = getattr(parent_table, "schema", None) or "public"
            table_name = getattr(parent_table, "name", None)
            if table_schema in _EXTENSION_IGNORED_SCHEMAS:
                return False
            if table_name in _EXTENSION_FALLBACK_TABLES or table_name == "alembic_version":
                return False
            if table_name is not None and (table_schema, table_name) in extension_relations:
                return False
        return True

    return include_name, include_object


def create_async_db_engine(
    database_url: str,
    *,
    pool_size: int,
    max_overflow: int,
    connect_timeout_seconds: float,
) -> AsyncEngine:
    """Create a process-scoped SQLAlchemy async engine using psycopg 3 with SQL echo disabled."""
    connect_timeout = max(1, math.ceil(connect_timeout_seconds))
    return create_async_engine(
        database_url,
        echo=False,
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout=connect_timeout_seconds,
        connect_args={"connect_timeout": connect_timeout},
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create a session factory yielding an independent AsyncSession per unit of work."""
    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


class DatabaseReadinessChecker:
    """Checks bounded DB connectivity and build-manifest Alembic schema revision compatibility."""

    def __init__(
        self,
        *,
        engine: AsyncEngine,
        compatible_revisions: frozenset[str],
        timeout_seconds: float,
        logger: logging.Logger | None = None,
    ) -> None:
        if not compatible_revisions:
            raise ValueError("compatible_revisions must not be empty.")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        self._engine = engine
        self._compatible_revisions = compatible_revisions
        self._timeout_seconds = timeout_seconds
        self._logger = logger if logger is not None else logging.getLogger("travel_partner.db")

    async def check(self) -> ReadinessStatus:
        try:
            async with (
                asyncio.timeout(self._timeout_seconds),
                self._engine.connect() as conn,
            ):
                rows = (
                    await conn.execute(text("SELECT version_num FROM public.alembic_version"))
                ).all()
        except TimeoutError:
            log_event(
                self._logger,
                logging.WARNING,
                "readiness.db_timeout",
                outcome="timeout",
                error_code="DEPENDENCY_UNAVAILABLE",
            )
            return ReadinessStatus(
                ready=False,
                code="DEPENDENCY_UNAVAILABLE",
                detail="Required runtime dependencies are unavailable.",
            )
        except Exception as exc:
            # Log only exception classification; never emit DSN, SQL, or schema details.
            log_event(
                self._logger,
                logging.WARNING,
                "readiness.db_failed",
                outcome="error",
                error_code="DEPENDENCY_UNAVAILABLE",
                exception_type=type(exc).__name__,
            )
            return ReadinessStatus(
                ready=False,
                code="DEPENDENCY_UNAVAILABLE",
                detail="Required runtime dependencies are unavailable.",
            )

        revisions = [
            str(row[0]).strip() for row in rows if row[0] is not None and str(row[0]).strip()
        ]
        if len(revisions) != 1:
            log_event(
                self._logger,
                logging.WARNING,
                "readiness.schema_missing",
                outcome="missing_revision",
                error_code="DEPENDENCY_UNAVAILABLE",
            )
            return ReadinessStatus(
                ready=False,
                code="DEPENDENCY_UNAVAILABLE",
                detail="Required runtime dependencies are unavailable.",
            )

        if revisions[0] not in self._compatible_revisions:
            log_event(
                self._logger,
                logging.WARNING,
                "readiness.schema_mismatch",
                outcome="schema_mismatch",
                error_code="DEPENDENCY_UNAVAILABLE",
            )
            return ReadinessStatus(
                ready=False,
                code="DEPENDENCY_UNAVAILABLE",
                detail="Required runtime dependencies are unavailable.",
            )

        return ReadinessStatus(
            ready=True,
            code="READY",
            detail="Database and schema are ready.",
        )
