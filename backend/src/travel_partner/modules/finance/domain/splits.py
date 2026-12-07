"""Pure-Python deterministic remainder-conserving split primitives (BR-07.7).

Promoted from ADR-005 / MONEY-01 with payer-first rounding remainder attribution,
exact minor-unit conservation, sign consistency, and refund negation symmetry.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from travel_partner.modules.finance.domain.money import (
    MAX_PERCENTAGE_FRACTIONAL_DIGITS,
    Money,
    MoneyDomainError,
    parse_unsigned_decimal,
    require_non_empty_str,
    require_strict_int,
)


@dataclass(frozen=True)
class SplitShare:
    participant_id: str
    amount: Money
    received_remainder_minor: int


@dataclass(frozen=True)
class SplitResult:
    total: Money
    payer_id: str
    total_remainder_minor: int
    remainder_recipient_ids: tuple[str, ...]
    shares: tuple[SplitShare, ...]


def split_by_weights(
    total: Money,
    weights: Mapping[str, int],
    *,
    payer_id: str,
) -> SplitResult:
    """Deterministic BR-07.7 split assigning rounding remainders to the payer by default."""
    if not isinstance(total, Money):
        raise MoneyDomainError("INVALID_MONEY_OPERAND", "total must be a Money instance")
    require_non_empty_str(payer_id, "INVALID_PARTICIPANT", "payer_id")
    if not weights:
        raise MoneyDomainError("EMPTY_PARTICIPANTS", "At least one participant is required")

    validated_weights: list[tuple[str, int]] = []
    weight_map: dict[str, int] = {}
    total_weight = 0
    for pid, weight in sorted(weights.items()):
        require_non_empty_str(pid, "INVALID_PARTICIPANT", "participant_id")
        require_strict_int(weight, f"weight[{pid}]")
        if weight < 0:
            raise MoneyDomainError("NEGATIVE_SPLIT_WEIGHT", f"Weight for {pid} cannot be negative")
        validated_weights.append((pid, weight))
        weight_map[pid] = weight
        total_weight += weight

    if total_weight <= 0:
        raise MoneyDomainError("ZERO_TOTAL_SPLIT_WEIGHT", "Sum of split weights must be > 0")

    sign = -1 if total.amount_minor < 0 else 1
    abs_total = abs(total.amount_minor)

    floors: dict[str, int] = {}
    rem_numerators: dict[str, int] = {}
    floor_sum = 0
    for pid, weight in validated_weights:
        product = abs_total * weight
        q, r = divmod(product, total_weight)
        floors[pid] = q
        rem_numerators[pid] = r
        floor_sum += q

    leftover = abs_total - floor_sum
    extra_by_pid: dict[str, int] = {}
    if leftover > 0:
        if weight_map.get(payer_id, 0) > 0:
            extra_by_pid[payer_id] = leftover
            recipient_ids: tuple[str, ...] = (payer_id,)
        else:
            ranked = sorted(
                (pid for pid, weight in validated_weights if weight > 0),
                key=lambda pid: (-rem_numerators[pid], pid),
            )
            recipient_ids = tuple(ranked[:leftover])
            for pid in recipient_ids:
                extra_by_pid[pid] = 1
    else:
        recipient_ids = ()

    shares: list[SplitShare] = []
    for pid, _ in validated_weights:
        extra_abs = extra_by_pid.get(pid, 0)
        final_minor = sign * (floors[pid] + extra_abs)
        shares.append(
            SplitShare(
                participant_id=pid,
                amount=Money(
                    amount_minor=final_minor,
                    currency=total.currency,
                    currency_registry_version=total.currency_registry_version,
                ),
                received_remainder_minor=sign * extra_abs,
            )
        )

    return SplitResult(
        total=total,
        payer_id=payer_id,
        total_remainder_minor=sign * leftover,
        remainder_recipient_ids=recipient_ids,
        shares=tuple(shares),
    )


def split_equal(
    total: Money,
    participant_ids: Sequence[str],
    *,
    payer_id: str,
) -> SplitResult:
    if not participant_ids:
        raise MoneyDomainError("EMPTY_PARTICIPANTS", "At least one participant is required")
    weights: dict[str, int] = {}
    for pid in participant_ids:
        require_non_empty_str(pid, "INVALID_PARTICIPANT", "participant_id")
        if pid in weights:
            raise MoneyDomainError("DUPLICATE_PARTICIPANT", f"Duplicate participant: {pid}")
        weights[pid] = 1
    return split_by_weights(total, weights, payer_id=payer_id)


def split_by_percentages(
    total: Money,
    percentages: Mapping[str, str],
    *,
    payer_id: str,
) -> SplitResult:
    """Validates exact 100% total (AC-07.2) with zero floats and splits deterministically."""
    if not percentages:
        raise MoneyDomainError("EMPTY_PARTICIPANTS", "At least one participant is required")
    parsed: list[tuple[str, int, int]] = []
    max_scale = 0
    for pid, raw_pct in sorted(percentages.items()):
        require_non_empty_str(pid, "INVALID_PARTICIPANT", "participant_id")
        val, scale = parse_unsigned_decimal(raw_pct, error_code="INVALID_PERCENTAGE")
        if scale > MAX_PERCENTAGE_FRACTIONAL_DIGITS:
            raise MoneyDomainError(
                "INVALID_PERCENTAGE",
                f"Percentage fractional digits ({scale}) exceed {MAX_PERCENTAGE_FRACTIONAL_DIGITS}",
            )
        max_scale = max(max_scale, scale)
        parsed.append((pid, val, scale))

    weights: dict[str, int] = {}
    scaled_sum = 0
    target_sum = 100 * (10**max_scale)
    for pid, val, scale in parsed:
        scaled = val * (10 ** (max_scale - scale))
        weights[pid] = scaled
        scaled_sum += scaled

    if scaled_sum != target_sum:
        raise MoneyDomainError(
            "PERCENTAGE_SUM_NOT_100",
            f"Percentages must sum to exactly 100% (scaled sum {scaled_sum} != {target_sum})",
        )
    return split_by_weights(total, weights, payer_id=payer_id)


def split_by_exact_amounts(
    total: Money,
    exact_shares: Mapping[str, Money],
    *,
    payer_id: str,
) -> SplitResult:
    """Validates currency match, sign consistency, and exact sum == total (BR-07.7)."""
    if not isinstance(total, Money):
        raise MoneyDomainError("INVALID_MONEY_OPERAND", "total must be a Money instance")
    require_non_empty_str(payer_id, "INVALID_PARTICIPANT", "payer_id")
    if not exact_shares:
        raise MoneyDomainError("EMPTY_PARTICIPANTS", "At least one participant is required")

    running = Money.zero(total.currency, total.currency_registry_version)
    shares: list[SplitShare] = []
    for pid, share_money in sorted(exact_shares.items()):
        require_non_empty_str(pid, "INVALID_PARTICIPANT", "participant_id")
        running = running.add(share_money)
        if total.amount_minor > 0 and share_money.amount_minor < 0:
            raise MoneyDomainError(
                "INVALID_EXACT_SHARE_SIGN",
                f"Positive expense cannot have negative share for {pid}",
            )
        if total.amount_minor < 0 and share_money.amount_minor > 0:
            raise MoneyDomainError(
                "INVALID_EXACT_SHARE_SIGN",
                f"Negative refund cannot have positive share for {pid}",
            )
        if total.amount_minor == 0 and share_money.amount_minor != 0:
            raise MoneyDomainError(
                "INVALID_EXACT_SHARE_SIGN",
                f"Zero total cannot have non-zero share for {pid}",
            )
        shares.append(
            SplitShare(
                participant_id=pid,
                amount=share_money,
                received_remainder_minor=0,
            )
        )

    if running.amount_minor != total.amount_minor:
        raise MoneyDomainError(
            "EXACT_SPLIT_SUM_MISMATCH",
            (
                f"Exact split sum ({running.to_decimal_str()}) does not equal total "
                f"({total.to_decimal_str()})"
            ),
        )

    return SplitResult(
        total=total,
        payer_id=payer_id,
        total_remainder_minor=0,
        remainder_recipient_ids=(),
        shares=tuple(shares),
    )
