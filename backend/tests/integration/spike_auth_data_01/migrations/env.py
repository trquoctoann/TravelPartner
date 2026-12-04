from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from alembic import context
from sqlalchemy import MetaData, create_engine, pool
from sqlalchemy.types import NullType
from tests.integration.spike_auth_data_01.prototype import GeometryPoint4326, SpikeBase

import travel_partner.modules.accounts.infrastructure.models
import travel_partner.modules.sync.infrastructure.models
import travel_partner.modules.trips.infrastructure.models  # noqa: F401
from travel_partner.bootstrap.config import load_migrator_settings
from travel_partner.modules.sync.infrastructure.models import Xid8Type as ProdXid8Type
from travel_partner.platform.database import (
    build_alembic_include_filters,
    load_extension_owned_relations,
)
from travel_partner.platform.models import Base

SPIKE_VERSION_TABLE = "alembic_version_spike_auth_data_01"
_SPIKE_TABLES: frozenset[str] = frozenset({"spike_accounts", "spike_private_resources"})


def _build_combined_metadata() -> MetaData:
    combined = MetaData(naming_convention=Base.metadata.naming_convention)
    for table in Base.metadata.tables.values():
        table.to_metadata(combined)
    for table in SpikeBase.metadata.tables.values():
        table.to_metadata(combined)
    return combined


target_metadata = _build_combined_metadata()


def _migrator_url_and_timeout() -> tuple[str, int]:
    settings = load_migrator_settings()
    return (
        settings.db_migrator_url.get_secret_value(),
        max(1, math.ceil(settings.db_connect_timeout_seconds)),
    )


def _wrap_spike_filters(
    base_include_name: Any,
    base_include_object: Any,
) -> tuple[Any, Any]:
    def include_name(
        name: str | None,
        type_: str,
        parent_names: Mapping[str, str | None],
    ) -> bool:
        if type_ == "table" and name == SPIKE_VERSION_TABLE:
            return False
        return bool(base_include_name(name, type_, parent_names))

    def include_object(
        obj: Any,
        name: str | None,
        type_: str,
        reflected: bool,
        compare_to: Any,
    ) -> bool:
        if reflected and type_ == "table" and name == SPIKE_VERSION_TABLE:
            return False
        return bool(base_include_object(obj, name, type_, reflected, compare_to))

    return include_name, include_object


def _compare_postgis_type(
    ctx: Any,
    inspected_column: Any,
    metadata_column: Any,
    inspected_type: Any,
    metadata_type: Any,
) -> bool | None:
    _ = (ctx, inspected_column, metadata_column)
    # Without GeoAlchemy2 installed, SQLAlchemy reflects PostGIS `geometry` columns as NullType.
    if isinstance(metadata_type, (GeometryPoint4326, ProdXid8Type)) and isinstance(
        inspected_type, NullType
    ):
        return False
    return None


def run_migrations_offline() -> None:
    url, _ = _migrator_url_and_timeout()
    base_name, base_obj = build_alembic_include_filters()
    include_name, include_object = _wrap_spike_filters(base_name, base_obj)
    context.configure(
        url=url,
        target_metadata=target_metadata,
        version_table=SPIKE_VERSION_TABLE,
        literal_binds=True,
        compare_type=_compare_postgis_type,
        compare_server_default=True,
        include_name=include_name,
        include_object=include_object,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    url, connect_timeout = _migrator_url_and_timeout()
    connectable = create_engine(
        url,
        echo=False,
        poolclass=pool.NullPool,
        connect_args={"connect_timeout": connect_timeout},
    )
    try:
        with connectable.connect() as inspect_conn:
            extension_relations = load_extension_owned_relations(inspect_conn)
        base_name, base_obj = build_alembic_include_filters(extension_relations)
        include_name, include_object = _wrap_spike_filters(base_name, base_obj)

        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                version_table=SPIKE_VERSION_TABLE,
                compare_type=_compare_postgis_type,
                compare_server_default=True,
                include_name=include_name,
                include_object=include_object,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
