from dataclasses import dataclass
from typing import Protocol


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
