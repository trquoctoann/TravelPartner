from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from travel_partner.core.auth import ActorType, Principal, derive_actor_identity
from travel_partner.core.clock import Clock
from travel_partner.core.ports import AuditEventInput
from travel_partner.platform.models import AuditEventModel

ALLOWED_AUDIT_METADATA_KEYS: frozenset[str] = frozenset(
    {
        "affected_count",
        "attempt",
        "changed_fields",
        "command_type",
        "count",
        "device_id",
        "error_code",
        "finding_count",
        "job_id",
        "job_type",
        "lifecycle_effect",
        "new_status",
        "outcome",
        "plans_audited",
        "previous_status",
        "reason",
        "reset_to_defaults",
        "resolution_action",
        "restore_kind",
        "rule_set_version",
        "schedule_key",
        "schema_version",
        "source",
        "tzdb_version",
    }
)

_MAX_SCALAR_STR_LENGTH = 256
_MAX_LIST_ITEMS = 32
_MAX_LIST_ITEM_LENGTH = 64
# Reject credentials, JWTs, or signed-URL query parameters even if placed in allowlisted fields.
_SENSITIVE_VALUE_RE = re.compile(
    r"(?i)(?:bearer\s+\S+|x-amz-signature=|x-amz-credential=|[?&](?:token|sig|signature|key)=|"
    r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.)"
)
_ACTOR_PREFIX_BY_TYPE: dict[ActorType, str] = {
    ActorType.ACCOUNT: "acct:",
    ActorType.EXTERNAL: "ext:sha256:",
    ActorType.SYSTEM: "sys:",
}


def _is_safe_string(value: str, *, max_length: int) -> bool:
    if len(value) > max_length:
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return False
    return _SENSITIVE_VALUE_RE.search(value) is None


def sanitize_audit_metadata(
    metadata: Mapping[str, Any] | None,
    *,
    allowed_keys: frozenset[str] = ALLOWED_AUDIT_METADATA_KEYS,
) -> dict[str, Any]:
    """Filter audit metadata strictly to allowlisted keys and bounded, non-sensitive primitives."""
    if not metadata:
        return {}

    sanitized: dict[str, Any] = {}
    for key, value in metadata.items():
        if key not in allowed_keys:
            continue
        if value is None or isinstance(value, bool):
            sanitized[key] = value
        elif isinstance(value, int):
            if -(2**63) <= value <= (2**63) - 1:
                sanitized[key] = value
        elif isinstance(value, str):
            if _is_safe_string(value, max_length=_MAX_SCALAR_STR_LENGTH):
                sanitized[key] = value
        elif isinstance(value, (list, tuple)) and len(value) <= _MAX_LIST_ITEMS:
            safe_items: list[str] = []
            all_safe = True
            for item in value:
                if not isinstance(item, str) or not _is_safe_string(
                    item, max_length=_MAX_LIST_ITEM_LENGTH
                ):
                    all_safe = False
                    break
                safe_items.append(item)
            if all_safe:
                sanitized[key] = safe_items
    return sanitized


def build_audit_event_for_principal(
    principal: Principal,
    *,
    action: str,
    target_type: str,
    target_id: str,
    before_version: int | None = None,
    after_version: int | None = None,
    on_behalf_of_actor_id: str | None = None,
    request_id: str | None = None,
    correlation_id: str | None = None,
    operation_id: str | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> AuditEventInput:
    """Create an AuditEventInput attributing the action to the verified Principal's actor key."""
    actor_id, actor_type = derive_actor_identity(principal)
    return AuditEventInput(
        actor_id=actor_id,
        actor_type=actor_type,
        action=action,
        target_type=target_type,
        target_id=target_id,
        before_version=before_version,
        after_version=after_version,
        on_behalf_of_actor_id=on_behalf_of_actor_id,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata=dict(metadata) if metadata is not None else {},
    )


def _require_non_empty(value: str, *, field_name: str, max_length: int) -> str:
    if not value or value != value.strip() or len(value) > max_length:
        raise ValueError(f"{field_name} must be a non-empty canonical string (<= {max_length}).")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"{field_name} must not contain control characters.")
    return value


class AuditWriter:
    """Writes append-only audit records inside an active UnitOfWork without committing."""

    def __init__(
        self,
        clock: Clock,
        *,
        allowed_metadata_keys: frozenset[str] = ALLOWED_AUDIT_METADATA_KEYS,
    ) -> None:
        self._clock = clock
        self._allowed_metadata_keys = allowed_metadata_keys

    async def record(
        self,
        session: AsyncSession,
        event: AuditEventInput,
    ) -> AuditEventModel:
        """Stage and flush an audit event into the caller's transaction (never commits)."""
        actor_id = _require_non_empty(event.actor_id, field_name="actor_id", max_length=128)
        expected_prefix = _ACTOR_PREFIX_BY_TYPE[event.actor_type]
        if not actor_id.startswith(expected_prefix):
            raise ValueError(
                f"actor_id must start with {expected_prefix!r} for actor_type "
                f"{event.actor_type.value!r}."
            )
        action = _require_non_empty(event.action, field_name="action", max_length=128)
        target_type = _require_non_empty(event.target_type, field_name="target_type", max_length=64)
        target_id = _require_non_empty(event.target_id, field_name="target_id", max_length=128)
        on_behalf_of = (
            _require_non_empty(
                event.on_behalf_of_actor_id,
                field_name="on_behalf_of_actor_id",
                max_length=128,
            )
            if event.on_behalf_of_actor_id is not None
            else None
        )

        record = AuditEventModel(
            id=uuid4(),
            occurred_at=self._clock.now(),
            actor_id=actor_id,
            actor_type=event.actor_type.value,
            on_behalf_of_actor_id=on_behalf_of,
            action=action,
            target_type=target_type,
            target_id=target_id,
            before_version=event.before_version,
            after_version=event.after_version,
            request_id=event.request_id,
            correlation_id=event.correlation_id,
            operation_id=event.operation_id,
            metadata_json=sanitize_audit_metadata(
                event.metadata,
                allowed_keys=self._allowed_metadata_keys,
            ),
        )
        session.add(record)
        await session.flush()
        return record
