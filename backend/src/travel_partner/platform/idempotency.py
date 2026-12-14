from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Any
from uuid import UUID, uuid4

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.core.auth import (
    AuthorizationRequest,
    Authorizer,
    Principal,
    derive_actor_key,
    require_authorized,
)
from travel_partner.core.canonical_json import (
    CanonicalJsonError,
    canonicalize_jcs,
    compute_command_fingerprint,
    parse_strict_json_object,
)
from travel_partner.core.clock import Clock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.ports import IdempotencyExecutionResult, IdempotencyFingerprint
from travel_partner.platform.models import IdempotencyRecordModel
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork

MIN_IDEMPOTENCY_RETENTION_DAYS = 180
DEFAULT_IN_PROGRESS_TTL_SECONDS = 30.0
_MAX_CLAIM_RETRIES = 4
_INT64_MIN = -(2**63)
_INT64_MAX = (2**63) - 1
MAX_DECIMAL_INPUT_LENGTH = 64
MAX_DECIMAL_SIGNIFICANT_DIGITS = 34
MAX_DECIMAL_INTEGER_DIGITS = 18
MAX_DECIMAL_SCALE = 18
MAX_DECIMAL_EXPONENT = 36

_MINOR_AMOUNT_RE = re.compile(r"^-?(?:0|[1-9][0-9]*)$")
_CANONICAL_DECIMAL_RE = re.compile(
    r"^(?P<sign>-?)(?P<int>[0-9]+)(?:\.(?P<frac>[0-9]+))?(?:[eE](?P<exp>[+-]?[0-9]+))?$"
)
_CURRENCY_CODE_RE = re.compile(r"^[A-Z]{3}$")
_FORBIDDEN_RESULT_KEYS: frozenset[str] = frozenset(
    {
        "access_token",
        "authorization",
        "booking_code",
        "confirmation_ref",
        "confirmation_ref_encrypted_or_redacted",
        "cookie",
        "download_url",
        "notes",
        "passport_number",
        "password",
        "presigned_url",
        "refresh_token",
        "secret",
        "signed_url",
        "token",
    }
)
_SENSITIVE_RESULT_VALUE_RE = re.compile(
    r"(?i)(?:bearer\s+\S+|x-amz-signature=|x-amz-credential=|[?&](?:token|sig|signature)=|"
    r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.)"
)


def _validate_minor_amount_str(value: Any) -> str:
    """Accept canonical base-10 integer strings only; forbid floats, booleans, and leading zeros."""
    if not isinstance(value, str):
        raise ValueError("Minor amount must be a base-10 integer string.")
    if value == "-0" or not _MINOR_AMOUNT_RE.fullmatch(value):
        raise ValueError("Minor amount must be a canonical base-10 integer string.")
    parsed = int(value)
    if parsed < _INT64_MIN or parsed > _INT64_MAX:
        raise ValueError("Minor amount is out of signed 64-bit integer bounds.")
    return value


def _validate_canonical_decimal_str(value: Any) -> str:
    """Validate and canonicalize finite decimal strings exactly, independent of decimal context.

    Never relies on `decimal.getcontext()` or `Decimal.normalize()`, so ambient precision changes
    cannot alter fingerprints and excess precision, scale, or exponents are rejected explicitly.
    """
    if not isinstance(value, str):
        raise ValueError("Decimal amount or rate must be a string, never a JSON float.")
    if not value or value != value.strip():
        raise ValueError("Decimal string must not be empty or have outer whitespace.")
    if len(value) > MAX_DECIMAL_INPUT_LENGTH:
        raise ValueError(
            f"Decimal string exceeds maximum length of {MAX_DECIMAL_INPUT_LENGTH} characters."
        )

    match = _CANONICAL_DECIMAL_RE.fullmatch(value)
    if match is None:
        raise ValueError("Value must be a valid finite base-10 decimal string.")

    sign = match.group("sign")
    int_part = match.group("int")
    frac_part = match.group("frac") or ""
    exp_part = match.group("exp")

    exp_val = 0
    if exp_part is not None:
        exp_sign = -1 if exp_part[0] == "-" else 1
        exp_digits = exp_part.lstrip("+-").lstrip("0")
        if len(exp_digits) > 4:
            raise ValueError("Decimal exponent is out of supported bounds.")
        exp_val = exp_sign * (int(exp_digits) if exp_digits else 0)
        if abs(exp_val) > MAX_DECIMAL_EXPONENT:
            raise ValueError(
                f"Decimal exponent must be within "
                f"[-{MAX_DECIMAL_EXPONENT}, {MAX_DECIMAL_EXPONENT}]."
            )

    raw_digits = (int_part + frac_part).lstrip("0")
    if not raw_digits:
        return "0"

    trimmed_digits = raw_digits.rstrip("0")
    trailing_zeros = len(raw_digits) - len(trimmed_digits)
    if len(trimmed_digits) > MAX_DECIMAL_SIGNIFICANT_DIGITS:
        raise ValueError(
            f"Decimal exceeds maximum supported precision "
            f"({MAX_DECIMAL_SIGNIFICANT_DIGITS} significant digits)."
        )

    scale_exp = -len(frac_part) + exp_val + trailing_zeros
    if scale_exp >= 0:
        integer_digits = len(trimmed_digits) + scale_exp
        if integer_digits > MAX_DECIMAL_INTEGER_DIGITS:
            raise ValueError(
                f"Decimal exceeds maximum supported integer magnitude "
                f"({MAX_DECIMAL_INTEGER_DIGITS} digits)."
            )
        rendered = trimmed_digits + ("0" * scale_exp)
    else:
        fractional_scale = -scale_exp
        if fractional_scale > MAX_DECIMAL_SCALE:
            raise ValueError(
                f"Decimal exceeds maximum supported fractional scale ({MAX_DECIMAL_SCALE} digits)."
            )
        dot_pos = len(trimmed_digits) + scale_exp
        if dot_pos > 0:
            if dot_pos > MAX_DECIMAL_INTEGER_DIGITS:
                raise ValueError(
                    f"Decimal exceeds maximum supported integer magnitude "
                    f"({MAX_DECIMAL_INTEGER_DIGITS} digits)."
                )
            rendered = f"{trimmed_digits[:dot_pos]}.{trimmed_digits[dot_pos:]}"
        else:
            rendered = f"0.{'0' * (-dot_pos)}{trimmed_digits}"

    return f"-{rendered}" if sign == "-" else rendered


def _validate_currency_code(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Currency code must be a string.")
    normalized = value.strip().upper()
    if not _CURRENCY_CODE_RE.fullmatch(normalized):
        raise ValueError("Currency code must be a 3-letter ISO code.")
    return normalized


def _validate_strict_int64(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("Value must be an exact integer, never a boolean or float.")
    if value < _INT64_MIN or value > _INT64_MAX:
        raise ValueError("Integer value is out of signed 64-bit bounds.")
    return int(value)


def _sort_unique_strings(value: Any) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple, set, frozenset)):
        raise ValueError("Expected a collection of strings.")
    items: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError("Collection elements must be strings.")
        items.append(item)
    return tuple(sorted(set(items)))


type MinorAmountStr = Annotated[str, BeforeValidator(_validate_minor_amount_str)]
type CanonicalDecimalStr = Annotated[str, BeforeValidator(_validate_canonical_decimal_str)]
type CurrencyCodeStr = Annotated[str, BeforeValidator(_validate_currency_code)]
type StrictInt64 = Annotated[int, BeforeValidator(_validate_strict_int64)]
type CanonicalStringSet = Annotated[tuple[str, ...], AfterValidator(_sort_unique_strings)]


class StrictCommandPayload(BaseModel):
    """Base Pydantic DTO for idempotent command payloads with unknown fields forbidden."""

    model_config = ConfigDict(extra="forbid")

    def to_canonical_payload(self) -> dict[str, Any]:
        """Return a normalized JSON-compatible payload suitable for RFC 8785 hashing."""
        dumped = self.model_dump(mode="json")
        if not isinstance(dumped, dict):
            raise ValueError("Command payload must serialize to a JSON object.")
        return dumped


def parse_and_validate_command_payload[PayloadT: StrictCommandPayload](
    model_cls: type[PayloadT],
    raw_input: str | bytes | Mapping[str, Any],
) -> PayloadT:
    """Strictly parse raw JSON (rejecting duplicate keys/NaN) and validate into a typed DTO."""
    if isinstance(raw_input, (str, bytes)):
        try:
            data: Mapping[str, Any] = parse_strict_json_object(raw_input)
        except CanonicalJsonError as exc:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail="Request body failed strict JSON validation.",
            ) from exc
    elif isinstance(raw_input, Mapping):
        data = raw_input
    else:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            detail="Command payload must be a JSON object.",
        )

    try:
        return model_cls.model_validate(data)
    except ValidationError as exc:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            detail="Command payload failed schema validation.",
        ) from exc


def build_command_fingerprint(
    payload_model: StrictCommandPayload,
    *,
    command_type: str,
    schema_version: str,
    rule_set_version: str | None = None,
) -> IdempotencyFingerprint:
    """Compute the immutable RFC 8785 fingerprint from a validated typed command payload."""
    try:
        return compute_command_fingerprint(
            command_type=command_type,
            schema_version=schema_version,
            rule_set_version=rule_set_version,
            payload=payload_model.to_canonical_payload(),
        )
    except CanonicalJsonError as exc:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            detail="Command payload cannot be canonicalized safely.",
        ) from exc


def _validate_identifier(value: str, *, field_name: str, max_length: int) -> str:
    if not value or value != value.strip() or len(value) > max_length:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            detail=f"{field_name} must be a non-empty canonical string.",
        )
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            detail=f"{field_name} contains invalid control characters.",
        )
    return value


def _check_safe_result_node(node: Any) -> None:
    if isinstance(node, Mapping):
        for key, value in node.items():
            if not isinstance(key, str):
                raise ValueError("Persisted response payload keys must be strings.")
            if key.lower() in _FORBIDDEN_RESULT_KEYS:
                raise ValueError(
                    f"Persisted idempotency response must not contain sensitive key {key!r}."
                )
            _check_safe_result_node(value)
    elif isinstance(node, (list, tuple)):
        for item in node:
            _check_safe_result_node(item)
    elif isinstance(node, str) and _SENSITIVE_RESULT_VALUE_RE.search(node) is not None:
        raise ValueError("Persisted idempotency response must not contain tokens or signed URLs.")


def validate_persisted_response_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Ensure persisted replay payloads are minimal, canonicalizable, and free of secrets."""
    if not isinstance(payload, Mapping):
        raise ValueError("Persisted idempotency response payload must be a JSON object.")
    _check_safe_result_node(payload)
    # Enforce RFC 8785 serializability (rejects floats, surrogates, and arbitrary objects).
    canonicalize_jcs(payload)
    return dict(payload)


def _fingerprints_match(
    record: IdempotencyRecordModel,
    fingerprint: IdempotencyFingerprint,
) -> bool:
    return (
        record.command_type == fingerprint.command_type
        and record.schema_version == fingerprint.schema_version
        and record.rule_set_version == fingerprint.rule_set_version
        and record.payload_hash == fingerprint.payload_hash
        and record.fingerprint_hash == fingerprint.fingerprint_hash
    )


@dataclass(frozen=True, slots=True)
class CommandExecutionOutput:
    """Minimal redacted command outcome returned by an idempotent handler before commit."""

    response_payload: dict[str, Any]
    status_code: int = 200


type IdempotentCommandHandler = Callable[
    [SqlAlchemyUnitOfWork],
    Awaitable[CommandExecutionOutput],
]


class IdempotencyService:
    """Transactional idempotency coordinator backed by PostgreSQL UNIQUE(actor_id, operation_id)."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        clock: Clock,
        default_in_progress_ttl_seconds: float = DEFAULT_IN_PROGRESS_TTL_SECONDS,
    ) -> None:
        if default_in_progress_ttl_seconds <= 0:
            raise ValueError("default_in_progress_ttl_seconds must be positive.")
        self._session_factory = session_factory
        self._clock = clock
        self._default_in_progress_ttl_seconds = default_in_progress_ttl_seconds

    async def execute(
        self,
        *,
        principal: Principal,
        authorizer: Authorizer,
        authorization_request: AuthorizationRequest,
        operation_id: str,
        fingerprint: IdempotencyFingerprint,
        handler: IdempotentCommandHandler,
        device_id: str | None = None,
        actor_context: DbActorContext | None = None,
        retention_days: int = MIN_IDEMPOTENCY_RETENTION_DAYS,
        response_retention_days: int | None = 30,
        in_progress_ttl_seconds: float | None = None,
    ) -> IdempotencyExecutionResult:
        """Execute or safely replay an idempotent command with authorization and lease fencing."""
        if authorization_request.principal != principal:
            raise ValueError("authorization_request.principal must match principal.")

        actor_id = derive_actor_key(principal)
        if actor_context is not None and actor_context.actor_id != actor_id:
            raise ValueError("actor_context.actor_id must match principal actor key.")

        validated_op_id = _validate_identifier(
            operation_id, field_name="operation_id", max_length=128
        )
        validated_device_id = (
            _validate_identifier(device_id, field_name="device_id", max_length=128)
            if device_id is not None
            else None
        )
        if retention_days < MIN_IDEMPOTENCY_RETENTION_DAYS:
            raise ValueError(
                f"Idempotency retention must be at least {MIN_IDEMPOTENCY_RETENTION_DAYS} days."
            )
        if response_retention_days is not None and (
            response_retention_days <= 0 or response_retention_days > retention_days
        ):
            raise ValueError(
                "response_retention_days must be positive and not exceed retention_days."
            )
        lease_ttl = (
            self._default_in_progress_ttl_seconds
            if in_progress_ttl_seconds is None
            else in_progress_ttl_seconds
        )
        if lease_ttl <= 0:
            raise ValueError("in_progress_ttl_seconds must be positive.")

        # Always re-verify current authorization before reading or replaying any cached result.
        await require_authorized(authorizer, authorization_request)

        claim_outcome = await self._claim_or_replay(
            actor_id=actor_id,
            operation_id=validated_op_id,
            device_id=validated_device_id,
            fingerprint=fingerprint,
            retention_days=retention_days,
            response_retention_days=response_retention_days,
            lease_ttl_seconds=lease_ttl,
        )
        if isinstance(claim_outcome, IdempotencyExecutionResult):
            return claim_outcome

        lock_token = claim_outcome
        committed = False
        try:
            async with SqlAlchemyUnitOfWork(
                self._session_factory,
                actor_context=actor_context,
            ) as domain_uow:
                output = await handler(domain_uow)
                if domain_uow.is_committed:
                    raise RuntimeError(
                        "Idempotent command handler must not commit its UnitOfWork directly."
                    )
                if not (200 <= output.status_code < 300):
                    raise ValueError("Persisted idempotency status_code must be a 2xx status.")
                safe_response = validate_persisted_response_payload(output.response_payload)
                completed_at = self._clock.now()

                # Fence completion on our lock_token inside the domain UoW so a stale attempt whose
                # lease was reclaimed rolls back all domain, audit, and outbox writes atomically.
                updated_id = (
                    await domain_uow.session.execute(
                        update(IdempotencyRecordModel)
                        .where(
                            IdempotencyRecordModel.actor_id == actor_id,
                            IdempotencyRecordModel.operation_id == validated_op_id,
                            IdempotencyRecordModel.status == "IN_PROGRESS",
                            IdempotencyRecordModel.lock_token == lock_token,
                        )
                        .values(
                            status="COMPLETED",
                            lock_token=None,
                            lease_expires_at=None,
                            response_status_code=output.status_code,
                            response_payload=safe_response,
                            completed_at=completed_at,
                            updated_at=completed_at,
                        )
                        .returning(IdempotencyRecordModel.id)
                    )
                ).scalar_one_or_none()
                if updated_id is None:
                    raise AppError(
                        code=ErrorCode.IDEMPOTENCY_IN_PROGRESS,
                        detail=(
                            "Operation reservation expired before commit; retry to observe the "
                            "canonical result."
                        ),
                        headers={"Retry-After": "1"},
                    )

                await domain_uow.commit()
                committed = True
        except BaseException:
            if not committed:
                await asyncio.shield(
                    self._release_in_progress_lock(
                        actor_id=actor_id,
                        operation_id=validated_op_id,
                        lock_token=lock_token,
                    )
                )
            raise

        return IdempotencyExecutionResult(
            operation_id=validated_op_id,
            actor_id=actor_id,
            status_code=output.status_code,
            response_payload=safe_response,
            replayed=False,
            fingerprint=fingerprint,
        )

    async def _claim_or_replay(
        self,
        *,
        actor_id: str,
        operation_id: str,
        device_id: str | None,
        fingerprint: IdempotencyFingerprint,
        retention_days: int,
        response_retention_days: int | None,
        lease_ttl_seconds: float,
    ) -> UUID | IdempotencyExecutionResult:
        for _ in range(_MAX_CLAIM_RETRIES):
            now = self._clock.now()
            lock_token = uuid4()
            lease_expires_at = now + timedelta(seconds=lease_ttl_seconds)
            expires_at = now + timedelta(days=retention_days)
            response_expires_at = (
                now + timedelta(days=response_retention_days)
                if response_retention_days is not None
                else None
            )

            async with SqlAlchemyUnitOfWork(self._session_factory) as claim_uow:
                inserted_id = (
                    await claim_uow.session.execute(
                        pg_insert(IdempotencyRecordModel)
                        .values(
                            id=uuid4(),
                            actor_id=actor_id,
                            operation_id=operation_id,
                            command_type=fingerprint.command_type,
                            schema_version=fingerprint.schema_version,
                            rule_set_version=fingerprint.rule_set_version,
                            payload_hash=fingerprint.payload_hash,
                            fingerprint_hash=fingerprint.fingerprint_hash,
                            device_id=device_id,
                            status="IN_PROGRESS",
                            lock_token=lock_token,
                            lease_expires_at=lease_expires_at,
                            response_status_code=None,
                            response_payload=None,
                            created_at=now,
                            updated_at=now,
                            completed_at=None,
                            expires_at=expires_at,
                            response_expires_at=response_expires_at,
                        )
                        .on_conflict_do_nothing(
                            index_elements=[
                                IdempotencyRecordModel.actor_id,
                                IdempotencyRecordModel.operation_id,
                            ]
                        )
                        .returning(IdempotencyRecordModel.id)
                    )
                ).scalar_one_or_none()
                if inserted_id is not None:
                    await claim_uow.commit()
                    return lock_token

                existing = (
                    await claim_uow.session.scalars(
                        select(IdempotencyRecordModel).where(
                            IdempotencyRecordModel.actor_id == actor_id,
                            IdempotencyRecordModel.operation_id == operation_id,
                        )
                    )
                ).one_or_none()
                if existing is None:
                    # The competing uncommitted/failed attempt released its lock; retry claim.
                    continue

                if not _fingerprints_match(existing, fingerprint):
                    raise AppError(
                        code=ErrorCode.IDEMPOTENCY_MISMATCH,
                        detail=(
                            "Operation ID was already used with a different command, version, "
                            "or payload."
                        ),
                    )

                if existing.status == "COMPLETED":
                    if existing.response_status_code is None or existing.response_payload is None:
                        raise RuntimeError("Completed idempotency record is missing response data.")
                    return IdempotencyExecutionResult(
                        operation_id=operation_id,
                        actor_id=actor_id,
                        status_code=existing.response_status_code,
                        response_payload=dict(existing.response_payload),
                        replayed=True,
                        fingerprint=fingerprint,
                    )

                # Existing row is IN_PROGRESS with matching fingerprint.
                if existing.lease_expires_at is not None and existing.lease_expires_at > now:
                    raise AppError(
                        code=ErrorCode.IDEMPOTENCY_IN_PROGRESS,
                        detail="This operation is currently being processed; retry shortly.",
                        headers={"Retry-After": "1"},
                    )

                reclaimed_id = (
                    await claim_uow.session.execute(
                        update(IdempotencyRecordModel)
                        .where(
                            IdempotencyRecordModel.actor_id == actor_id,
                            IdempotencyRecordModel.operation_id == operation_id,
                            IdempotencyRecordModel.status == "IN_PROGRESS",
                            IdempotencyRecordModel.lease_expires_at <= now,
                            IdempotencyRecordModel.fingerprint_hash == fingerprint.fingerprint_hash,
                        )
                        .values(
                            lock_token=lock_token,
                            lease_expires_at=lease_expires_at,
                            device_id=device_id,
                            updated_at=now,
                        )
                        .returning(IdempotencyRecordModel.id)
                    )
                ).scalar_one_or_none()
                if reclaimed_id is not None:
                    await claim_uow.commit()
                    return lock_token

        raise AppError(
            code=ErrorCode.IDEMPOTENCY_IN_PROGRESS,
            detail="Operation state changed concurrently; retry shortly.",
            headers={"Retry-After": "1"},
        )

    async def _release_in_progress_lock(
        self,
        *,
        actor_id: str,
        operation_id: str,
        lock_token: UUID,
    ) -> None:
        # Fenced cleanup can never delete a COMPLETED row or a newer reclaimed lock_token.
        try:
            async with SqlAlchemyUnitOfWork(self._session_factory) as cleanup_uow:
                await cleanup_uow.session.execute(
                    delete(IdempotencyRecordModel).where(
                        IdempotencyRecordModel.actor_id == actor_id,
                        IdempotencyRecordModel.operation_id == operation_id,
                        IdempotencyRecordModel.status == "IN_PROGRESS",
                        IdempotencyRecordModel.lock_token == lock_token,
                    )
                )
                await cleanup_uow.commit()
        except Exception:
            # Best-effort release: expired leases still recover via lease_expires_at.
            return
