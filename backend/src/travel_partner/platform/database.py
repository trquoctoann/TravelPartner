from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy import Connection, text
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from travel_partner.core.ports import ReadinessStatus
from travel_partner.platform.observability import log_event

# System and PostGIS extension schemas excluded from Alembic schema reflection.
_EXTENSION_IGNORED_SCHEMAS: frozenset[str] = frozenset(
    {"topology", "tiger", "tiger_data", "pg_catalog", "information_schema"}
)
# Schema-qualified fallback exclusions used only when live pg_depend inspection is unavailable.
_EXTENSION_FALLBACK_RELATIONS: frozenset[tuple[str | None, str]] = frozenset(
    {
        (None, "spatial_ref_sys"),
        ("public", "spatial_ref_sys"),
        (None, "geometry_columns"),
        ("public", "geometry_columns"),
        (None, "geography_columns"),
        ("public", "geography_columns"),
        ("topology", "topology"),
        ("topology", "layer"),
    }
)
_ALEMBIC_VERSION_RELATIONS: frozenset[tuple[str | None, str]] = frozenset(
    {(None, "alembic_version"), ("public", "alembic_version")}
)


def load_extension_owned_relations(connection: Connection) -> frozenset[tuple[str | None, str]]:
    """Query pg_depend for extension-owned relations by schema and search_path visibility.

    Each extension relation is keyed by `(schema, relname)` and, when `pg_table_is_visible(c.oid)`
    is true, also by `(None, relname)` so default-schema Alembic reflection skips visible extension
    tables (e.g. `topology.layer` when `topology` is on `search_path`) without hiding ordinary
    application tables such as `public.layer` that shadow them.
    """
    rows = connection.execute(
        text(
            "SELECT n.nspname, c.relname, pg_table_is_visible(c.oid) "
            "FROM pg_depend d "
            "JOIN pg_class c ON d.objid = c.oid "
            "JOIN pg_namespace n ON c.relnamespace = n.oid "
            "WHERE d.deptype = 'e'"
        )
    ).all()
    relations: set[tuple[str | None, str]] = set()
    for schema_name, rel_name, is_visible in rows:
        schema_str = str(schema_name)
        rel_str = str(rel_name)
        relations.add((schema_str, rel_str))
        if bool(is_visible):
            relations.add((None, rel_str))
    return frozenset(relations)


def build_alembic_include_filters(
    extension_relations: frozenset[tuple[str | None, str]] | None = None,
) -> tuple[
    Callable[[str | None, str, Mapping[str, str | None]], bool],
    Callable[[Any, str | None, str, bool, Any], bool],
]:
    """Build Alembic include_name and include_object filters that ignore extension-owned objects."""
    excluded_relations = (
        _EXTENSION_FALLBACK_RELATIONS if extension_relations is None else extension_relations
    )

    def _is_excluded_table(schema: str | None, name: str | None) -> bool:
        if schema in _EXTENSION_IGNORED_SCHEMAS:
            return True
        if name is None:
            return False
        if (schema, name) in _ALEMBIC_VERSION_RELATIONS:
            return True
        return (schema, name) in excluded_relations

    def include_name(
        name: str | None,
        type_: str,
        parent_names: Mapping[str, str | None],
    ) -> bool:
        if type_ == "schema":
            return name not in _EXTENSION_IGNORED_SCHEMAS
        if type_ == "table":
            return not _is_excluded_table(parent_names.get("schema_name"), name)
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
            return not _is_excluded_table(getattr(obj, "schema", None), name)

        parent_table = getattr(obj, "table", None)
        if parent_table is not None:
            return not _is_excluded_table(
                getattr(parent_table, "schema", None),
                getattr(parent_table, "name", None),
            )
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
        on_pool_timeout: Callable[[], None] | None = None,
    ) -> None:
        if not compatible_revisions:
            raise ValueError("compatible_revisions must not be empty.")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        self._engine = engine
        self._compatible_revisions = compatible_revisions
        self._timeout_seconds = timeout_seconds
        self._logger = logger if logger is not None else logging.getLogger("travel_partner.db")
        self._on_pool_timeout = on_pool_timeout

    async def check(self) -> ReadinessStatus:
        connected = False
        try:
            async with asyncio.timeout(self._timeout_seconds):
                async with self._engine.connect() as conn:
                    connected = True
                    rows = (
                        await conn.execute(text("SELECT version_num FROM public.alembic_version"))
                    ).all()
        except SQLAlchemyTimeoutError:
            if self._on_pool_timeout is not None:
                self._on_pool_timeout()
            log_event(
                self._logger,
                logging.WARNING,
                "readiness.db_timeout",
                outcome="pool_timeout",
                error_code="DEPENDENCY_UNAVAILABLE",
            )
            return ReadinessStatus(
                ready=False,
                code="DEPENDENCY_UNAVAILABLE",
                detail="Required runtime dependencies are unavailable.",
            )
        except TimeoutError:
            if not connected and self._on_pool_timeout is not None:
                self._on_pool_timeout()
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
