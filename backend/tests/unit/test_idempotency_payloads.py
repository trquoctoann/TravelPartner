from __future__ import annotations

from datetime import datetime
from uuid import UUID

import pytest

from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.platform.idempotency import (
    CanonicalDecimalStr,
    CanonicalStringSet,
    CurrencyCodeStr,
    MinorAmountStr,
    StrictCommandPayload,
    StrictInt64,
    build_command_fingerprint,
    parse_and_validate_command_payload,
    validate_persisted_response_payload,
)


class _SampleExpenseCommand(StrictCommandPayload):
    item_id: UUID
    title: str
    amount_minor: MinorAmountStr
    currency: CurrencyCodeStr
    fx_rate: CanonicalDecimalStr = "1"
    base_version: StrictInt64 = 0
    effective_at: datetime
    ordered_steps: list[str]
    tag_set: CanonicalStringSet = ()


def test_command_payload_canonicalization_normalizes_and_hashes_equivalently() -> None:
    raw_a = """
    {
      "effective_at": "2026-10-30T10:00:00Z",
      "ordered_steps": ["first", "second"],
      "tag_set": ["beach", "food", "beach"],
      "currency": " vnd ",
      "fx_rate": "25450.5000",
      "amount_minor": "500000",
      "title": "Phở Đà Nẵng",
      "item_id": "01937C40-8B2A-7B8E-91C2-3B60D9501111"
    }
    """
    raw_b = (
        '{"item_id":"01937c40-8b2a-7b8e-91c2-3b60d9501111","title":"Phở Đà Nẵng",'
        '"amount_minor":"500000","currency":"VND","fx_rate":"25450.5","base_version":0,'
        '"effective_at":"2026-10-30T10:00:00+00:00","ordered_steps":["first","second"],'
        '"tag_set":["food","beach"]}'
    )

    model_a = parse_and_validate_command_payload(_SampleExpenseCommand, raw_a)
    model_b = parse_and_validate_command_payload(_SampleExpenseCommand, raw_b)
    assert model_a.currency == "VND"
    assert model_a.fx_rate == "25450.5"
    assert model_a.tag_set == ("beach", "food")

    fp_a = build_command_fingerprint(
        model_a,
        command_type="test.record_expense",
        schema_version="1",
        rule_set_version="2026.1",
    )
    fp_b = build_command_fingerprint(
        model_b,
        command_type="test.record_expense",
        schema_version="1",
        rule_set_version="2026.1",
    )
    assert fp_a == fp_b


@pytest.mark.parametrize(
    "bad_json",
    [
        # Money float is strictly forbidden.
        (
            '{"item_id":"01937c40-8b2a-7b8e-91c2-3b60d9501111","title":"Meal",'
            '"amount_minor":500.0,"currency":"VND","effective_at":"2026-10-30T10:00:00Z",'
            '"ordered_steps":["a"]}'
        ),
        # Rate float is strictly forbidden.
        (
            '{"item_id":"01937c40-8b2a-7b8e-91c2-3b60d9501111","title":"Meal",'
            '"amount_minor":"500","currency":"VND","fx_rate":1.25,'
            '"effective_at":"2026-10-30T10:00:00Z","ordered_steps":["a"]}'
        ),
        # Leading zero minor amount rejected.
        (
            '{"item_id":"01937c40-8b2a-7b8e-91c2-3b60d9501111","title":"Meal",'
            '"amount_minor":"00500","currency":"VND","effective_at":"2026-10-30T10:00:00Z",'
            '"ordered_steps":["a"]}'
        ),
        # Duplicate JSON key rejected.
        (
            '{"item_id":"01937c40-8b2a-7b8e-91c2-3b60d9501111","title":"A","title":"B",'
            '"amount_minor":"500","currency":"VND","effective_at":"2026-10-30T10:00:00Z",'
            '"ordered_steps":["a"]}'
        ),
        # Unknown field rejected.
        (
            '{"item_id":"01937c40-8b2a-7b8e-91c2-3b60d9501111","title":"Meal",'
            '"amount_minor":"500","currency":"VND","effective_at":"2026-10-30T10:00:00Z",'
            '"ordered_steps":["a"],"unexpected":"x"}'
        ),
        # Boolean masquerading as integer base_version rejected.
        (
            '{"item_id":"01937c40-8b2a-7b8e-91c2-3b60d9501111","title":"Meal",'
            '"amount_minor":"500","currency":"VND","base_version":true,'
            '"effective_at":"2026-10-30T10:00:00Z","ordered_steps":["a"]}'
        ),
    ],
)
def test_command_payload_rejects_floats_duplicates_and_unknown_fields(bad_json: str) -> None:
    with pytest.raises(AppError) as exc_info:
        parse_and_validate_command_payload(_SampleExpenseCommand, bad_json)
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR


def test_persisted_response_payload_rejects_signed_urls_and_secret_fields() -> None:
    assert validate_persisted_response_payload({"resource_id": "item-1", "version": 1}) == {
        "resource_id": "item-1",
        "version": 1,
    }

    with pytest.raises(ValueError, match="sensitive key"):
        validate_persisted_response_payload({"signed_url": "https://storage.example/obj"})

    with pytest.raises(ValueError, match="tokens or signed URLs"):
        validate_persisted_response_payload(
            {"url": "https://storage.example/obj?X-Amz-Signature=deadbeef"}
        )

    with pytest.raises(ValueError, match="tokens or signed URLs"):
        validate_persisted_response_payload({"note": "Bearer secret-jwt"})
