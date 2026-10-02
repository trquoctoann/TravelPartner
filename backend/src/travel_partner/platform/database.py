from __future__ import annotations

import math

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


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
