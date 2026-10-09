from __future__ import annotations

import pytest

from travel_partner.core.auth import ActorType, Principal
from travel_partner.platform.audit import (
    build_audit_event_for_principal,
    sanitize_audit_metadata,
)


def test_sanitize_audit_metadata_keeps_only_allowlisted_safe_fields() -> None:
    raw = {
        "reason": "manual_replay",
        "changed_fields": ["status", "title"],
        "attempt": 2,
        "previous_status": "DEAD_LETTER",
        "new_status": "PENDING",
        # Non-allowlisted PII and secret fields must always be stripped.
        "passport_number": "P99887766",
        "booking_code": "VN-ABC123",
        "email": "traveler@example.com",
        "document_content": "secret visa scan",
        "signed_url": "https://storage.example.com/obj?X-Amz-Signature=deadbeef",
        "raw_body": {"nested": "pii"},
        "authorization": "Bearer secret-token",
    }
    cleaned = sanitize_audit_metadata(raw)
    assert cleaned == {
        "reason": "manual_replay",
        "changed_fields": ["status", "title"],
        "attempt": 2,
        "previous_status": "DEAD_LETTER",
        "new_status": "PENDING",
    }


def test_sanitize_audit_metadata_drops_secret_like_or_nested_values_in_allowlisted_keys() -> None:
    cleaned = sanitize_audit_metadata(
        {
            "reason": "Bearer eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1c2VyIn0.sig",
            "source": "https://bucket.example/file?X-Amz-Signature=abc123",
            "outcome": {"nested": "not-allowed"},
            "changed_fields": ["ok", "https://s3.example/x?token=secret"],
            "count": 3,
        }
    )
    assert cleaned == {"count": 3}


def test_build_audit_event_for_principal_derives_actor_and_supports_on_behalf_of() -> None:
    principal = Principal(
        issuer="https://auth.example.com",
        subject="user-1",
        internal_account_id="acct-uuid-1",
    )
    event = build_audit_event_for_principal(
        principal,
        action="test.ghost.updated",
        target_type="test_target",
        target_id="target-42",
        before_version=1,
        after_version=2,
        on_behalf_of_actor_id="ghost:member-9",
        operation_id="op-1",
        metadata={"reason": "test_override", "passport_number": "P123456"},
    )
    assert event.actor_id == "acct:acct-uuid-1"
    assert event.actor_type == ActorType.ACCOUNT
    assert event.on_behalf_of_actor_id == "ghost:member-9"
    assert event.before_version == 1
    assert event.after_version == 2


def test_sanitize_audit_metadata_handles_empty_input() -> None:
    assert sanitize_audit_metadata(None) == {}
    assert sanitize_audit_metadata({}) == {}


def test_sanitize_audit_metadata_rejects_oversized_or_control_strings() -> None:
    cleaned = sanitize_audit_metadata(
        {
            "reason": "x" * 300,
            "source": "line1\nline2",
            "outcome": "accepted",
        }
    )
    assert cleaned == {"outcome": "accepted"}
    with pytest.raises(ValueError, match="internal_account_id"):
        build_audit_event_for_principal(
            Principal(issuer="https://idp", subject="sub", internal_account_id=" bad "),
            action="a",
            target_type="t",
            target_id="1",
        )
