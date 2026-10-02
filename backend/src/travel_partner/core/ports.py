from __future__ import annotations

from dataclasses import dataclass
from types import TracebackType
from typing import Protocol, Self


@dataclass(frozen=True, slots=True)
class ReadinessStatus:
    """Safe dependency readiness outcome returned by a ReadinessChecker."""

    ready: bool
    code: str
    detail: str


class ReadinessChecker(Protocol):
    """Port evaluated by GET /health/ready to verify runtime dependencies."""

    async def check(self) -> ReadinessStatus: ...


class UnwiredReadinessChecker:
    """Default FND-03A readiness boundary before database/schema wiring in FND-03B."""

    async def check(self) -> ReadinessStatus:
        return ReadinessStatus(
            ready=False,
            code="READINESS_UNWIRED",
            detail="Database and schema readiness checks are not wired in this build.",
        )


class UnitOfWork(Protocol):
    """Explicit transaction boundary owned by application use cases."""

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...
