from __future__ import annotations

import httpx
import pytest

from travel_partner.api.errors import PROBLEM_MEDIA_TYPE
from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import load_app_settings
from travel_partner.core.auth import (
    ActorType,
    Principal,
    derive_actor_identity,
    derive_actor_key,
    derive_system_actor_key,
)
from travel_partner.core.canonical_json import (
    CanonicalJsonError,
    canonicalize_jcs,
    compute_command_fingerprint,
    parse_strict_json_object,
)
from travel_partner.core.errors import AppError, ErrorCode


def test_actor_key_derivation_namespaces_accounts_external_and_system_actors() -> None:
    account_principal = Principal(
        issuer="https://auth.example.com",
        subject="sub-123",
        internal_account_id="01937c40-8b2a-7b8e-91c2-3b60d9501111",
    )
    actor_id, actor_type = derive_actor_identity(account_principal)
    assert actor_type == ActorType.ACCOUNT
    assert actor_id == "acct:01937c40-8b2a-7b8e-91c2-3b60d9501111"
    assert account_principal.actor_key == actor_id

    external_a = Principal(issuer="https://idp.example", subject="a|b")
    external_b = Principal(issuer="https://idp.example|a", subject="b")
    key_a, type_a = derive_actor_identity(external_a)
    key_b, type_b = derive_actor_identity(external_b)
    assert type_a == ActorType.EXTERNAL
    assert type_b == ActorType.EXTERNAL
    assert key_a.startswith("ext:sha256:")
    assert len(key_a) == 75
    assert key_a != key_b

    # Same issuer/subject produces identical key regardless of token_id or scopes.
    external_a_other_device = Principal(
        issuer="https://idp.example",
        subject="a|b",
        token_id="jti-device-2",
        scopes=frozenset({"read"}),
    )
    assert derive_actor_key(external_a_other_device) == key_a

    # System actor key stays strictly namespaced.
    assert derive_system_actor_key("worker.runner") == "sys:worker.runner"
    with pytest.raises(ValueError, match="System actor"):
        derive_system_actor_key("INVALID SPACE")


def test_actor_key_derivation_rejects_noncanonical_whitespace_and_controls() -> None:
    with pytest.raises(ValueError, match="internal_account_id"):
        derive_actor_key(
            Principal(issuer="https://idp.example", subject="sub", internal_account_id=" acc-1 ")
        )
    with pytest.raises(ValueError, match="subject"):
        derive_actor_key(Principal(issuer="https://idp.example", subject=" sub-1 "))
    with pytest.raises(ValueError, match="subject"):
        derive_actor_key(Principal(issuer="https://idp.example", subject="sub\n1"))


def test_parse_strict_json_object_rejects_duplicate_keys_and_non_finite_constants() -> None:
    assert parse_strict_json_object('{"b": 1, "a": {"x": "ok"}}') == {"b": 1, "a": {"x": "ok"}}

    with pytest.raises(CanonicalJsonError, match="Duplicate JSON object key"):
        parse_strict_json_object('{"a": 1, "a": 2}')

    with pytest.raises(CanonicalJsonError, match="Duplicate JSON object key"):
        parse_strict_json_object('{"outer": {"k": 1, "k": 2}}')

    for bad_const in ('{"v": NaN}', '{"v": Infinity}', '{"v": -Infinity}'):
        with pytest.raises(CanonicalJsonError, match="Non-finite"):
            parse_strict_json_object(bad_const)

    with pytest.raises(CanonicalJsonError, match="must be an object"):
        parse_strict_json_object("[1, 2, 3]")


def test_canonicalize_jcs_follows_rfc8785_utf16_order_unicode_and_no_floats() -> None:
    # RFC 8785 Section 3.2.3: supplementary code point U+1F600 (UTF-16 D83D DE00)
    # sorts before BMP U+E000 (UTF-16 E000), unlike Python's default code-point sort.
    canonical = canonicalize_jcs(
        {
            "\ue000": "bmp-private",
            "\U0001f600": "emoji",
            "city": "Đà Nẵng",
            "flags": [True, False, None, 0, -42],
            "escaped": 'quote"slash\\ctrl\x01\n\t',
        }
    )
    assert canonical.index('"\U0001f600"') < canonical.index('"\ue000"')
    assert '"city":"Đà Nẵng"' in canonical
    assert '"flags":[true,false,null,0,-42]' in canonical
    assert '"escaped":"quote\\"slash\\\\ctrl\\u0001\\n\\t"' in canonical

    # Floats are forbidden in canonical command envelopes.
    with pytest.raises(CanonicalJsonError, match="Floating-point"):
        canonicalize_jcs({"amount": 10.5})
    with pytest.raises(CanonicalJsonError, match="Floating-point"):
        canonicalize_jcs({"amount": 10.0})


def test_command_fingerprint_invariance_and_sensitivity() -> None:
    fp_a = compute_command_fingerprint(
        command_type="test.create_item",
        schema_version="1",
        rule_set_version="2026.1",
        payload={"z": 2, "a": {"currency": "VND", "amount_minor": "500000"}, "tags": ["b", "a"]},
    )
    fp_b = compute_command_fingerprint(
        command_type="test.create_item",
        schema_version="1",
        rule_set_version="2026.1",
        payload={"a": {"amount_minor": "500000", "currency": "VND"}, "tags": ["b", "a"], "z": 2},
    )
    assert fp_a == fp_b

    # List order is semantic and changes fingerprint.
    fp_reordered_list = compute_command_fingerprint(
        command_type="test.create_item",
        schema_version="1",
        rule_set_version="2026.1",
        payload={"a": {"amount_minor": "500000", "currency": "VND"}, "tags": ["a", "b"], "z": 2},
    )
    assert fp_reordered_list.payload_hash != fp_a.payload_hash
    assert fp_reordered_list.fingerprint_hash != fp_a.fingerprint_hash

    # Changing command_type, schema_version, or rule_set_version alters fingerprint_hash even with
    # identical payload_hash.
    fp_other_cmd = compute_command_fingerprint(
        command_type="test.update_item",
        schema_version="1",
        rule_set_version="2026.1",
        payload={"a": {"amount_minor": "500000", "currency": "VND"}, "tags": ["b", "a"], "z": 2},
    )
    assert fp_other_cmd.payload_hash == fp_a.payload_hash
    assert fp_other_cmd.fingerprint_hash != fp_a.fingerprint_hash

    fp_other_rule = compute_command_fingerprint(
        command_type="test.create_item",
        schema_version="1",
        rule_set_version="2026.2",
        payload={"a": {"amount_minor": "500000", "currency": "VND"}, "tags": ["b", "a"], "z": 2},
    )
    assert fp_other_rule.fingerprint_hash != fp_a.fingerprint_hash


async def test_idempotency_in_progress_error_maps_to_409_with_retry_after() -> None:
    app = create_app(load_app_settings(env_file=None))

    @app.get("/_test/in-progress")
    async def _raise_in_progress() -> None:
        raise AppError(
            code=ErrorCode.IDEMPOTENCY_IN_PROGRESS,
            detail="This operation is currently being processed; retry shortly.",
            headers={"Retry-After": "1"},
        )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        response = await client.get("/_test/in-progress")

    assert response.status_code == 409
    assert response.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    assert response.headers["retry-after"] == "1"
    body = response.json()
    assert body["code"] == "IDEMPOTENCY_IN_PROGRESS"
    assert body["type"] == "urn:travel-partner:problem:idempotency-in-progress"
