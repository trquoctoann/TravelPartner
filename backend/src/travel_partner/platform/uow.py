from __future__ import annotations

import asyncio
from types import TracebackType
from typing import Self

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class SqlAlchemyUnitOfWork:
    """Explicit transaction boundary backed by an isolated SQLAlchemy AsyncSession per task."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self._session: AsyncSession | None = None
        self._committed = False

    @property
    def session(self) -> AsyncSession:
        if self._session is None:
            raise RuntimeError("SqlAlchemyUnitOfWork is not active; enter it with 'async with'.")
        return self._session

    @property
    def is_committed(self) -> bool:
        return self._committed

    async def __aenter__(self) -> Self:
        if self._session is not None:
            raise RuntimeError("SqlAlchemyUnitOfWork cannot be re-entered while active.")
        session = self._session_factory()
        try:
            await session.begin()
        except BaseException:
            await asyncio.shield(session.close())
            raise
        self._session = session
        self._committed = False
        return self

    async def commit(self) -> None:
        await self.session.commit()
        self._committed = True

    async def rollback(self) -> None:
        await self.session.rollback()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        _ = (exc, tb)
        session = self._session
        if session is None:
            return
        try:
            # Always roll back on exception, cancellation, or uncommitted exit; never auto-commit.
            if exc_type is not None or not self._committed:
                await asyncio.shield(session.rollback())
        finally:
            try:
                await asyncio.shield(session.close())
            finally:
                self._session = None
                self._committed = False
