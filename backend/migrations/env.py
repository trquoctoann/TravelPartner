from __future__ import annotations

import math
from logging.config import fileConfig
from typing import Any

from alembic import context
from sqlalchemy import create_engine, pool
from sqlalchemy.types import NullType

import travel_partner.modules.accounts.infrastructure.models
import travel_partner.modules.execution.infrastructure.models
import travel_partner.modules.exploration.infrastructure.models
import travel_partner.modules.finance.infrastructure.models
import travel_partner.modules.itinerary.infrastructure.models
import travel_partner.modules.places.infrastructure.models
import travel_partner.modules.sync.infrastructure.models
import travel_partner.modules.trips.infrastructure.models  # noqa: F401
from travel_partner.bootstrap.config import load_migrator_settings
from travel_partner.modules.places.infrastructure.geo import EwkbPointType
from travel_partner.modules.sync.infrastructure.models import Xid8Type
from travel_partner.platform.database import (
    build_alembic_include_filters,
    load_extension_owned_relations,
)
from travel_partner.platform.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _migrator_url_and_timeout() -> tuple[str, int]:
    # Migration CLI loads only MigratorSettings; API, auth, and storage credentials stay isolated.
    settings = load_migrator_settings()
    return (
        settings.db_migrator_url.get_secret_value(),
        max(1, math.ceil(settings.db_connect_timeout_seconds)),
    )


def _compare_custom_types(
    ctx: Any,
    inspected_column: Any,
    metadata_column: Any,
    inspected_type: Any,
    metadata_type: Any,
) -> bool | None:
    _ = (ctx, inspected_column, metadata_column)
    # SQLAlchemy reflects PostgreSQL `xid8` and PostGIS `geometry(Point, 4326)` as NullType.
    if isinstance(metadata_type, (Xid8Type, EwkbPointType)) and isinstance(
        inspected_type, NullType
    ):
        return False
    return None


def run_migrations_offline() -> None:
    url, _ = _migrator_url_and_timeout()
    include_name, include_object = build_alembic_include_filters()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=_compare_custom_types,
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
        # Inspect extension-owned relations on a separate connection so SQLAlchemy autobegin
        # cannot leave an uncommitted outer transaction wrapping context.begin_transaction().
        with connectable.connect() as inspect_conn:
            extension_relations = load_extension_owned_relations(inspect_conn)
        include_name, include_object = build_alembic_include_filters(extension_relations)

        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=_compare_custom_types,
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
