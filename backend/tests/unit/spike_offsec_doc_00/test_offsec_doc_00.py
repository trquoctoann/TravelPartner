from __future__ import annotations

import hashlib
import io
import json
import logging
import threading
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from uuid import uuid4

import httpx
import jwt
import pytest
from botocore.exceptions import ClientError
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import load_app_settings
from travel_partner.core.auth import Principal, derive_actor_key
from travel_partner.core.clock import FixedClock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.storage import (
    InMemoryLogicalKeyRegistry,
    ObjectStorage,
    SignedAccessUrl,
    StorageProviderKind,
)
from travel_partner.platform.identity.jwks import JwksTokenVerifier
from travel_partner.platform.observability import JsonLogFormatter, log_event, sanitize_log_text
from travel_partner.platform.storage.local import LocalObjectStorage
from travel_partner.platform.storage.s3 import S3ObjectStorage
from travel_partner.platform.storage.service import AuthorizedStorageService
from travel_partner.platform.storage.supabase import SupabaseObjectStorage

from .doc00_prototype import (
    MAX_DOCUMENT_BYTES,
    ClientEncryptedVaultCache,
    DocumentCategory,
    DocumentScanStatus,
    DocumentStatus,
    DocumentVisibility,
    SessionRegistry,
    StreamGrantSigner,
    VaultObjectAuthorizer,
    VaultRegistry,
    create_spike_vault_router,
)

ISSUER = "https://auth.travelpartner.example"
AUDIENCE = ("travel-partner-api",)
JWKS_URL = "https://auth.travelpartner.example/.well-known/jwks.json"

SYNTH_PASSPORT_NUMBER = "SYNTH-PASSPORT-998877"
SYNTH_PNR_CODE = "SYNTH-PNR-AB12CD"
SYNTH_QR_PAYLOAD = "SYNTH-QR-BOARDING-001"
SYNTH_ORIGINAL_FILENAME = "passport-synth-998877.pdf"
SYNTH_RAW_MARKER = "SYNTH-RAW-DOC-BODY-SECRET-7711"

SYNTH_PDF_BYTES = (
    f"%PDF-1.4\n% {SYNTH_RAW_MARKER}\n"
    f"1 0 obj << /Title ({SYNTH_PASSPORT_NUMBER}) /Subject ({SYNTH_PNR_CODE}) >> endobj\n"
    "%%EOF\n"
).encode()

SYNTH_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    + f"SYNTH-PNG-{SYNTH_QR_PAYLOAD}-{SYNTH_PNR_CODE}-{SYNTH_RAW_MARKER}".encode()
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _StubSupabaseStorageBackend:
    """In-process Supabase Storage HTTP mock for reusing real SupabaseObjectStorage."""

    def __init__(self, *, bucket: str, api_key: str) -> None:
        self.bucket = bucket
        self.api_key = api_key
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.sign_requests: list[tuple[str, int]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != f"Bearer {self.api_key}":
            return httpx.Response(403, json={"message": "Unauthorized"})
        path = request.url.path
        sign_prefix = f"/storage/v1/object/sign/{self.bucket}/"
        obj_prefix = f"/storage/v1/object/{self.bucket}/"

        if request.method == "POST" and path.startswith(sign_prefix):
            key = unquote(path[len(sign_prefix) :])
            if key not in self.objects:
                return httpx.Response(404, json={"statusCode": "404", "message": "not found"})
            body = json.loads(request.content.decode("utf-8"))
            expires_in = int(body.get("expiresIn", 0))
            self.sign_requests.append((key, expires_in))
            return httpx.Response(
                200,
                json={"signedURL": f"/object/sign/{self.bucket}/{key}?token=supa-ephemeral-sig-99"},
            )

        if not path.startswith(obj_prefix):
            return httpx.Response(404, json={"statusCode": "404", "message": "not found"})
        key = unquote(path[len(obj_prefix) :])

        if request.method == "POST":
            if request.headers.get("x-upsert") != "false":
                return httpx.Response(400, json={"message": "x-upsert must be false"})
            if key in self.objects:
                return httpx.Response(400, json={"statusCode": "409", "error": "Duplicate"})
            self.objects[key] = (
                bytes(request.content),
                request.headers.get("content-type", "application/octet-stream"),
            )
            return httpx.Response(200, json={"Key": f"{self.bucket}/{key}"})

        if request.method == "HEAD":
            found = self.objects.get(key)
            if found is None:
                return httpx.Response(404)
            data, ct = found
            return httpx.Response(
                200,
                headers={"content-length": str(len(data)), "content-type": ct},
            )

        if request.method == "GET":
            found = self.objects.get(key)
            if found is None:
                return httpx.Response(404, json={"statusCode": "404", "message": "not found"})
            data, ct = found
            return httpx.Response(
                200,
                content=data,
                headers={"content-length": str(len(data)), "content-type": ct},
            )

        if request.method == "DELETE":
            if key not in self.objects:
                return httpx.Response(404, json={"statusCode": "404", "message": "not found"})
            del self.objects[key]
            return httpx.Response(200, json={"message": "deleted"})

        return httpx.Response(405)


class _StubS3Client:
    """In-memory boto3 S3 client stub for reusing real S3ObjectStorage without cloud network."""

    def __init__(self, *, bucket: str) -> None:
        self.bucket = bucket
        self._lock = threading.Lock()
        self._objects: dict[str, tuple[bytes, str, str]] = {}
        self.presign_calls: list[tuple[str, int]] = []

    def _err(self, code: str, status: int) -> ClientError:
        return ClientError(
            {
                "Error": {"Code": code, "Message": code},
                "ResponseMetadata": {"HTTPStatusCode": status},
            },
            "S3Op",
        )

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            key = str(kwargs["Key"])
            if kwargs.get("IfNoneMatch") == "*" and key in self._objects:
                raise self._err("PreconditionFailed", 412)
            body = bytes(kwargs["Body"])
            ct = str(kwargs.get("ContentType", "application/octet-stream"))
            etag = f'"{hashlib.md5(body, usedforsecurity=False).hexdigest()}"'
            self._objects[key] = (body, ct, etag)
            return {"ETag": etag}

    def head_object(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            found = self._objects.get(str(kwargs["Key"]))
            if found is None:
                raise self._err("NoSuchKey", 404)
            body, ct, etag = found
            return {"ContentLength": len(body), "ContentType": ct, "ETag": etag}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            found = self._objects.get(str(kwargs["Key"]))
            if found is None:
                raise self._err("NoSuchKey", 404)
            body, ct, etag = found
            return {
                "Body": io.BytesIO(body),
                "ContentLength": len(body),
                "ContentType": ct,
                "ETag": etag,
            }

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            self._objects.pop(str(kwargs["Key"]), None)
            return {}

    def generate_presigned_url(
        self,
        client_method: str,
        *,
        Params: dict[str, Any],
        ExpiresIn: int,
    ) -> str:
        _ = client_method
        key = str(Params["Key"])
        self.presign_calls.append((key, ExpiresIn))
        return (
            f"https://{Params['Bucket']}.s3.amazonaws.com/{key}"
            f"?X-Amz-Expires={ExpiresIn}&X-Amz-Signature=s3-ephemeral-sig-88"
        )


class _JsonLogCaptureHandler(logging.Handler):
    """Captures formatted JSON log lines produced by foundation JsonLogFormatter."""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.formatter = JsonLogFormatter(service="travel-partner-api", environment="local")
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


_TEST_RSA_PRIV = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_TEST_RSA_JWK: dict[str, Any] = {
    **json.loads(RSAAlgorithm.to_jwk(_TEST_RSA_PRIV.public_key())),
    "kid": "doc00-rsa-1",
    "use": "sig",
    "alg": "RS256",
}


class _SpikeHarness:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.clock = FixedClock(datetime(2026, 12, 3, 2, 0, tzinfo=UTC))
        self.rsa_priv = _TEST_RSA_PRIV
        self.rsa_jwk = _TEST_RSA_JWK

        self.registry = VaultRegistry()
        self.sessions = SessionRegistry()
        self.authorizer = VaultObjectAuthorizer(registry=self.registry, sessions=self.sessions)
        self.grant_signer = StreamGrantSigner(secret_key=b"doc00-isolated-spike-hmac-secret-32b!")

        self.local_storage = LocalObjectStorage(
            tmp_path / "vault-local",
            max_object_bytes=MAX_DOCUMENT_BYTES,
        )
        self.supabase_backend = _StubSupabaseStorageBackend(
            bucket="vault-private",
            api_key="supa-service-role-secret-test",
        )
        self.supabase_http = httpx.AsyncClient(
            transport=httpx.MockTransport(self.supabase_backend.handler)
        )
        self.supabase_storage = SupabaseObjectStorage(
            http_client=self.supabase_http,
            supabase_url="https://demo.supabase.co",
            service_key="supa-service-role-secret-test",
            bucket="vault-private",
            max_object_bytes=MAX_DOCUMENT_BYTES,
        )
        self.s3_client = _StubS3Client(bucket="tp-vault-private")
        self.s3_storage = S3ObjectStorage(
            bucket="tp-vault-private",
            region="ap-southeast-1",
            sse="AES256",
            client=self.s3_client,
            max_object_bytes=MAX_DOCUMENT_BYTES,
        )
        adapters: dict[StorageProviderKind, ObjectStorage] = {
            StorageProviderKind.LOCAL: self.local_storage,
            StorageProviderKind.SUPABASE: self.supabase_storage,
            StorageProviderKind.S3: self.s3_storage,
        }
        shared_key_registry = InMemoryLogicalKeyRegistry()
        self.storage_service = AuthorizedStorageService(
            adapters=adapters,
            default_provider=StorageProviderKind.LOCAL,
            authorizer=self.authorizer,
            key_registry=shared_key_registry,
        )
        self.provider_upload_services = {
            provider_kind: AuthorizedStorageService(
                adapters=adapters,
                default_provider=provider_kind,
                authorizer=self.authorizer,
                key_registry=shared_key_registry,
            )
            for provider_kind in (
                StorageProviderKind.LOCAL,
                StorageProviderKind.SUPABASE,
                StorageProviderKind.S3,
            )
        }

        self.jwks_http = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(200, json={"keys": [self.rsa_jwk]})
            )
        )
        self.token_verifier = JwksTokenVerifier(
            http_client=self.jwks_http,
            clock=self.clock,
            issuer=ISSUER,
            audience=AUDIENCE,
            jwks_url=JWKS_URL,
            algorithms=("RS256",),
        )

        self.log_capture = _JsonLogCaptureHandler()
        self.logger = logging.getLogger(f"travel_partner.spike.doc00.{uuid4().hex[:8]}")
        self.logger.handlers = [self.log_capture]
        self.logger.setLevel(logging.INFO)
        self.logger.propagate = False

        settings = load_app_settings(
            env_file=None,
            database_enabled=False,
            auth_enabled=False,
            allowed_hosts=["testserver", "localhost"],
        )
        self.app = create_app(
            settings=settings,
            token_verifier=self.token_verifier,
            authorizer=self.authorizer,
            object_storage=self.local_storage,
            http_client_factory=lambda _s: httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(404))
            ),
        )
        self.app.include_router(
            create_spike_vault_router(
                storage_service=self.storage_service,
                provider_upload_services=self.provider_upload_services,
                authorizer=self.authorizer,
                registry=self.registry,
                sessions=self.sessions,
                grant_signer=self.grant_signer,
                clock=self.clock,
                logger=self.logger,
            )
        )

    def mint_token(
        self,
        *,
        subject: str,
        token_id: str,
        scopes: str = "vault:read vault:write",
    ) -> tuple[str, Principal]:
        now = self.clock.now()
        claims: dict[str, Any] = {
            "iss": ISSUER,
            "sub": subject,
            "aud": AUDIENCE[0],
            "exp": int((now + timedelta(minutes=30)).timestamp()),
            "nbf": int(now.timestamp()),
            "scope": scopes,
            "jti": token_id,
        }
        token = jwt.encode(
            claims,
            self.rsa_priv,
            algorithm="RS256",
            headers={"kid": "doc00-rsa-1"},
        )
        principal = Principal(
            issuer=ISSUER,
            subject=subject,
            scopes=frozenset(scopes.split()),
            token_id=token_id,
        )
        self.sessions.register_session_token(derive_actor_key(principal), token_id)
        return token, principal

    async def aclose(self) -> None:
        await self.s3_storage.close()
        await self.supabase_http.aclose()
        await self.jwks_http.aclose()


@pytest.fixture
async def harness(tmp_path: Path) -> AsyncIterator[_SpikeHarness]:
    instance = _SpikeHarness(tmp_path)
    try:
        async with instance.app.router.lifespan_context(instance.app):
            yield instance
    finally:
        await instance.aclose()


async def test_ac_dc_01_private_upload_defaults_opaque_keys_size_mime_and_unscanned_state(
    harness: _SpikeHarness,
) -> None:
    token_a, principal_a = harness.mint_token(subject="user-alpha-001", token_id="jti-a-1")
    headers_a = {
        "Authorization": f"Bearer {token_a}",
        "Content-Type": "application/pdf",
        "X-Trip-Id": "trip-kyoto-01",
        "X-Document-Category": DocumentCategory.PASSPORT.value,
        "X-Content-SHA256": _sha256(SYNTH_PDF_BYTES),
        "X-Original-Filename": SYNTH_ORIGINAL_FILENAME,
        # Attempt to spoof owner header — must be ignored; ownership derives strictly from JWT.
        "X-Owner-Account-Id": "acct:spoofed-victim",
    }

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=harness.app),
        base_url="http://testserver",
    ) as client:
        # 1. Valid passport upload defaults server-side to PRIVATE and ACCEPTED_UNSCANNED.
        res = await client.post(
            "/_spike/v1/vault/documents",
            content=SYNTH_PDF_BYTES,
            headers=headers_a,
        )
        assert res.status_code == 201
        payload = res.json()
        assert payload["visibility"] == DocumentVisibility.PRIVATE.value
        assert payload["scan_status"] == DocumentScanStatus.ACCEPTED_UNSCANNED.value
        assert payload["status"] == DocumentStatus.ACTIVE.value
        assert payload["storage_provider"] == StorageProviderKind.LOCAL.value
        assert payload["sha256"] == _sha256(SYNTH_PDF_BYTES)

        doc = harness.registry.get(payload["document_id"])
        assert doc is not None
        assert doc.owner_account_id == derive_actor_key(principal_a)
        assert doc.locator.object_key.startswith("v1/vault/")
        # Opaque storage key must never contain PII, filename, passport, or PNR substrings.
        for forbidden in (
            SYNTH_ORIGINAL_FILENAME,
            SYNTH_PASSPORT_NUMBER,
            SYNTH_PNR_CODE,
            "user-alpha-001",
            "passport",
        ):
            assert forbidden not in doc.locator.object_key

        # 1b. All four high-sensitivity categories default server-side to PRIVATE (BR-05.2).
        for category in (
            DocumentCategory.VISA,
            DocumentCategory.ID_CARD,
            DocumentCategory.INSURANCE,
        ):
            cat_res = await client.post(
                "/_spike/v1/vault/documents",
                content=SYNTH_PDF_BYTES,
                headers={**headers_a, "X-Document-Category": category.value},
            )
            assert cat_res.status_code == 201
            assert cat_res.json()["visibility"] == DocumentVisibility.PRIVATE.value
            assert cat_res.json()["scan_status"] == DocumentScanStatus.ACCEPTED_UNSCANNED.value

        # 2. High-sensitivity document cannot silently be uploaded as TRIP_SHARED without confirm.
        bad_share = await client.post(
            "/_spike/v1/vault/documents",
            content=SYNTH_PDF_BYTES,
            headers={**headers_a, "X-Visibility": DocumentVisibility.TRIP_SHARED.value},
        )
        assert bad_share.status_code == 422

        # 3. MIME-spoofed payload (HTML claiming to be application/pdf) fails closed.
        spoofed = await client.post(
            "/_spike/v1/vault/documents",
            content=b"<html><body>not-a-pdf</body></html>",
            headers={
                **headers_a,
                "X-Content-SHA256": _sha256(b"<html><body>not-a-pdf</body></html>"),
            },
        )
        assert spoofed.status_code == 422

        # 4. Disallowed MIME type fails closed.
        bad_mime = await client.post(
            "/_spike/v1/vault/documents",
            content=b"MZ-fake-exe-payload",
            headers={
                **headers_a,
                "Content-Type": "application/x-msdownload",
                "X-Content-SHA256": _sha256(b"MZ-fake-exe-payload"),
            },
        )
        assert bad_mime.status_code == 422

        # 5. Oversized payload (> 10 MB) fails closed with 413 PAYLOAD_TOO_LARGE.
        oversized = b"%PDF-1.4\n" + (b"A" * MAX_DOCUMENT_BYTES)
        too_large = await client.post(
            "/_spike/v1/vault/documents",
            content=oversized,
            headers={
                **headers_a,
                "X-Content-SHA256": _sha256(oversized),
            },
        )
        assert too_large.status_code == 413
        assert too_large.json()["code"] == ErrorCode.PAYLOAD_TOO_LARGE.value


async def test_ac_dc_02_cross_account_idor_denied_across_api_and_storage_service(
    harness: _SpikeHarness,
) -> None:
    token_a, _ = harness.mint_token(subject="user-alpha-001", token_id="jti-a-1")
    token_b, principal_b = harness.mint_token(subject="user-bravo-002", token_id="jti-b-1")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=harness.app),
        base_url="http://testserver",
    ) as client:
        # Unauthenticated request fails closed with 401.
        unauth = await client.get("/_spike/v1/vault/documents/doc-nonexistent")
        assert unauth.status_code == 401

        upload = await client.post(
            "/_spike/v1/vault/documents",
            content=SYNTH_PDF_BYTES,
            headers={
                "Authorization": f"Bearer {token_a}",
                "Content-Type": "application/pdf",
                "X-Trip-Id": "trip-kyoto-01",
                "X-Document-Category": DocumentCategory.PASSPORT.value,
                "X-Content-SHA256": _sha256(SYNTH_PDF_BYTES),
            },
        )
        assert upload.status_code == 201
        doc_id = upload.json()["document_id"]
        doc = harness.registry.get(doc_id)
        assert doc is not None

        # Account A issues a valid stream grant for itself.
        grant_res = await client.post(
            f"/_spike/v1/vault/documents/{doc_id}/access-grant",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert grant_res.status_code == 200
        grant_a = grant_res.json()["grant_token"]

        # Account B attempts every IDOR path against Account A's document -> generic 403.
        headers_b = {"Authorization": f"Bearer {token_b}"}
        unknown_id = "doc-missing-99"
        meta_b = await client.get(f"/_spike/v1/vault/documents/{doc_id}", headers=headers_b)
        grant_b = await client.post(
            f"/_spike/v1/vault/documents/{doc_id}/access-grant?ttl_seconds=999",
            headers=headers_b,
        )
        # Even with a stolen grant_a token, invalid grant, or missing grant, Account B's responses
        # MUST be identical to an unknown document ID (zero existence oracle).
        stolen_dl_b = await client.get(
            f"/_spike/v1/vault/documents/{doc_id}/download",
            headers={**headers_b, "X-Vault-Grant": grant_a},
        )
        invalid_dl_b = await client.get(
            f"/_spike/v1/vault/documents/{doc_id}/download",
            headers={**headers_b, "X-Vault-Grant": "invalid.grant"},
        )
        missing_grant_dl_b = await client.get(
            f"/_spike/v1/vault/documents/{doc_id}/download",
            headers=headers_b,
        )
        signed_b = await client.post(
            f"/_spike/v1/vault/documents/{doc_id}/signed-url?ttl_seconds=999",
            headers=headers_b,
        )
        revoke_b = await client.post(
            f"/_spike/v1/vault/documents/{doc_id}/revoke", headers=headers_b
        )

        # Mirror probes against a non-existent document ID.
        missing_meta_b = await client.get(
            f"/_spike/v1/vault/documents/{unknown_id}", headers=headers_b
        )
        missing_grant_req_b = await client.post(
            f"/_spike/v1/vault/documents/{unknown_id}/access-grant?ttl_seconds=999",
            headers=headers_b,
        )
        missing_invalid_dl_b = await client.get(
            f"/_spike/v1/vault/documents/{unknown_id}/download",
            headers={**headers_b, "X-Vault-Grant": "invalid.grant"},
        )
        missing_signed_b = await client.post(
            f"/_spike/v1/vault/documents/{unknown_id}/signed-url?ttl_seconds=999",
            headers=headers_b,
        )
        missing_revoke_b = await client.post(
            f"/_spike/v1/vault/documents/{unknown_id}/revoke", headers=headers_b
        )

        all_denied = (
            meta_b,
            grant_b,
            stolen_dl_b,
            invalid_dl_b,
            missing_grant_dl_b,
            signed_b,
            revoke_b,
            missing_meta_b,
            missing_grant_req_b,
            missing_invalid_dl_b,
            missing_signed_b,
            missing_revoke_b,
        )
        for resp in all_denied:
            assert resp.status_code == 403
            body_text = resp.text
            assert doc.locator.object_key not in body_text
            assert doc.owner_account_id not in body_text

        # Existing vs. unknown document IDs MUST return identical error code & detail across every
        # endpoint, including /download with an invalid or stolen X-Vault-Grant header.
        for existing_resp, unknown_resp in (
            (meta_b, missing_meta_b),
            (grant_b, missing_grant_req_b),
            (stolen_dl_b, missing_invalid_dl_b),
            (invalid_dl_b, missing_invalid_dl_b),
            (missing_grant_dl_b, missing_invalid_dl_b),
            (signed_b, missing_signed_b),
            (revoke_b, missing_revoke_b),
        ):
            assert existing_resp.json()["code"] == unknown_resp.json()["code"]
            assert existing_resp.json()["code"] == ErrorCode.FORBIDDEN.value
            assert existing_resp.json()["detail"] == unknown_resp.json()["detail"]

        # Direct calls into foundation AuthorizedStorageService by Account B all fail closed.
        for coro in (
            harness.storage_service.download(
                principal=principal_b,
                locator=doc.locator,
                expected_size=doc.byte_size,
                expected_sha256=doc.sha256,
            ),
            harness.storage_service.stat(principal=principal_b, locator=doc.locator),
            harness.storage_service.create_signed_read_url(
                principal=principal_b, locator=doc.locator, ttl_seconds=60
            ),
            harness.storage_service.delete(
                principal=principal_b,
                locator=doc.locator,
                expected_object_key=doc.locator.object_key,
                expected_size=doc.byte_size,
                expected_sha256=doc.sha256,
            ),
        ):
            with pytest.raises(AppError) as exc_info:
                await coro
            assert exc_info.value.code == ErrorCode.FORBIDDEN


async def test_ac_dc_03_short_lived_download_headers_ttl_expiry_and_adapter_reuse(
    harness: _SpikeHarness,
) -> None:
    token_a, _ = harness.mint_token(subject="user-alpha-001", token_id="jti-a-1")
    auth_a = {"Authorization": f"Bearer {token_a}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=harness.app),
        base_url="http://testserver",
    ) as client:
        # 1. High-sensitivity passport on LocalObjectStorage -> revocable stream grant (<= 60s).
        up_local = await client.post(
            "/_spike/v1/vault/documents",
            content=SYNTH_PDF_BYTES,
            headers={
                **auth_a,
                "Content-Type": "application/pdf",
                "X-Trip-Id": "trip-kyoto-01",
                "X-Document-Category": DocumentCategory.PASSPORT.value,
                "X-Original-Filename": SYNTH_ORIGINAL_FILENAME,
            },
        )
        assert up_local.status_code == 201
        passport_id = up_local.json()["document_id"]

        # TTL > 60s rejected for high-sensitivity passport.
        bad_ttl = await client.post(
            f"/_spike/v1/vault/documents/{passport_id}/access-grant?ttl_seconds=120",
            headers=auth_a,
        )
        assert bad_ttl.status_code == 422

        # Direct provider signed URL forbidden for high-sensitivity passport.
        denied_signed = await client.post(
            f"/_spike/v1/vault/documents/{passport_id}/signed-url?ttl_seconds=60",
            headers=auth_a,
        )
        assert denied_signed.status_code == 403

        # Valid 30s stream grant succeeds before expiry with strict security headers.
        grant_res = await client.post(
            f"/_spike/v1/vault/documents/{passport_id}/access-grant?ttl_seconds=30",
            headers=auth_a,
        )
        assert grant_res.status_code == 200
        grant_token = grant_res.json()["grant_token"]

        dl_res = await client.get(
            f"/_spike/v1/vault/documents/{passport_id}/download",
            headers={**auth_a, "X-Vault-Grant": grant_token},
        )
        assert dl_res.status_code == 200
        assert dl_res.content == SYNTH_PDF_BYTES
        assert dl_res.headers["cache-control"] == "private, no-store, max-age=0"
        assert dl_res.headers["pragma"] == "no-cache"
        assert dl_res.headers["x-content-type-options"] == "nosniff"
        assert dl_res.headers["referrer-policy"] == "no-referrer"
        assert dl_res.headers["content-disposition"] == 'attachment; filename="document.bin"'
        assert SYNTH_ORIGINAL_FILENAME not in dl_res.headers["content-disposition"]
        assert dl_res.headers["x-content-sha256"] == _sha256(SYNTH_PDF_BYTES)

        # Advance clock past 30s TTL -> expired grant rejected with 403.
        harness.clock.advance(timedelta(seconds=31))
        expired_dl = await client.get(
            f"/_spike/v1/vault/documents/{passport_id}/download",
            headers={**auth_a, "X-Vault-Grant": grant_token},
        )
        assert expired_dl.status_code == 403

        # 2. Boarding pass stored via real SupabaseObjectStorage -> short-TTL signed URL (<= 300s).
        up_supa = await client.post(
            "/_spike/v1/vault/documents",
            content=SYNTH_PNG_BYTES,
            headers={
                **auth_a,
                "Content-Type": "image/png",
                "X-Trip-Id": "trip-kyoto-01",
                "X-Document-Category": DocumentCategory.BOARDING_PASS.value,
                "X-Storage-Provider": StorageProviderKind.SUPABASE.value,
            },
        )
        assert up_supa.status_code == 201
        supa_doc_id = up_supa.json()["document_id"]
        assert up_supa.json()["storage_provider"] == StorageProviderKind.SUPABASE.value

        supa_bad_ttl = await client.post(
            f"/_spike/v1/vault/documents/{supa_doc_id}/signed-url?ttl_seconds=301",
            headers=auth_a,
        )
        assert supa_bad_ttl.status_code == 422

        supa_signed = await client.post(
            f"/_spike/v1/vault/documents/{supa_doc_id}/signed-url?ttl_seconds=60",
            headers=auth_a,
        )
        assert supa_signed.status_code == 200
        assert supa_signed.headers["cache-control"] == "private, no-store, max-age=0"
        assert "token=supa-ephemeral-sig-99" in supa_signed.json()["signed_url"]
        assert harness.supabase_backend.sign_requests[-1][1] == 60

        # 3. Boarding pass stored via real S3ObjectStorage -> short-TTL presigned URL (<= 300s).
        up_s3 = await client.post(
            "/_spike/v1/vault/documents",
            content=SYNTH_PNG_BYTES,
            headers={
                **auth_a,
                "Content-Type": "image/png",
                "X-Trip-Id": "trip-kyoto-01",
                "X-Document-Category": DocumentCategory.TICKET.value,
                "X-Storage-Provider": StorageProviderKind.S3.value,
            },
        )
        assert up_s3.status_code == 201
        s3_doc_id = up_s3.json()["document_id"]
        assert up_s3.json()["storage_provider"] == StorageProviderKind.S3.value

        s3_signed = await client.post(
            f"/_spike/v1/vault/documents/{s3_doc_id}/signed-url?ttl_seconds=45",
            headers=auth_a,
        )
        assert s3_signed.status_code == 200
        assert "X-Amz-Expires=45" in s3_signed.json()["signed_url"]
        assert "X-Amz-Signature=s3-ephemeral-sig-88" in s3_signed.json()["signed_url"]
        assert harness.s3_client.presign_calls[-1][1] == 45

        # 4. High-sensitivity passport on S3 still forbids unrevocable direct signed URLs (403).
        up_s3_passport = await client.post(
            "/_spike/v1/vault/documents",
            content=SYNTH_PDF_BYTES,
            headers={
                **auth_a,
                "Content-Type": "application/pdf",
                "X-Trip-Id": "trip-kyoto-01",
                "X-Document-Category": DocumentCategory.PASSPORT.value,
                "X-Storage-Provider": StorageProviderKind.S3.value,
            },
        )
        assert up_s3_passport.status_code == 201
        s3_passport_signed = await client.post(
            f"/_spike/v1/vault/documents/{up_s3_passport.json()['document_id']}/signed-url",
            headers=auth_a,
        )
        assert s3_passport_signed.status_code == 403

        # 5. Non-high-sensitivity doc on LocalObjectStorage cleanly rejects signed URL (422).
        up_local_ticket = await client.post(
            "/_spike/v1/vault/documents",
            content=SYNTH_PNG_BYTES,
            headers={
                **auth_a,
                "Content-Type": "image/png",
                "X-Trip-Id": "trip-kyoto-01",
                "X-Document-Category": DocumentCategory.TICKET.value,
                "X-Storage-Provider": StorageProviderKind.LOCAL.value,
            },
        )
        assert up_local_ticket.status_code == 201
        local_signed = await client.post(
            f"/_spike/v1/vault/documents/{up_local_ticket.json()['document_id']}/signed-url",
            headers=auth_a,
        )
        assert local_signed.status_code == 422


async def test_ac_dc_04_immediate_document_and_session_revocation_with_encrypted_cache_wipe(
    harness: _SpikeHarness,
    tmp_path: Path,
) -> None:
    token_a, principal_a = harness.mint_token(subject="user-alpha-001", token_id="jti-a-1")
    # Also mint a second pre-revocation token that has never been sent to the API yet.
    token_a_unseen, _ = harness.mint_token(subject="user-alpha-001", token_id="jti-a-unseen")
    token_b, _ = harness.mint_token(subject="user-bravo-002", token_id="jti-b-1")
    account_a = derive_actor_key(principal_a)
    auth_a = {"Authorization": f"Bearer {token_a}"}
    auth_b = {"Authorization": f"Bearer {token_b}"}
    client_cache = ClientEncryptedVaultCache(cache_dir=tmp_path / "client-encrypted-cache")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=harness.app),
        base_url="http://testserver",
    ) as client:
        # Upload two private documents for Account A and one for Account B.
        up_a1 = await client.post(
            "/_spike/v1/vault/documents",
            content=SYNTH_PDF_BYTES,
            headers={
                **auth_a,
                "Content-Type": "application/pdf",
                "X-Trip-Id": "trip-kyoto-01",
                "X-Document-Category": DocumentCategory.PASSPORT.value,
            },
        )
        up_a2 = await client.post(
            "/_spike/v1/vault/documents",
            content=SYNTH_PNG_BYTES,
            headers={
                **auth_a,
                "Content-Type": "image/png",
                "X-Trip-Id": "trip-kyoto-01",
                "X-Document-Category": DocumentCategory.VISA.value,
            },
        )
        up_b1 = await client.post(
            "/_spike/v1/vault/documents",
            content=SYNTH_PNG_BYTES,
            headers={
                **auth_b,
                "Content-Type": "image/png",
                "X-Trip-Id": "trip-osaka-02",
                "X-Document-Category": DocumentCategory.BOARDING_PASS.value,
            },
        )
        doc_a1 = up_a1.json()["document_id"]
        doc_a2 = up_a2.json()["document_id"]
        doc_b1 = up_b1.json()["document_id"]

        # Account A gets unexpired grants for doc_a1/doc_a2 and caches doc_a1 encrypted.
        grant_a1 = (
            await client.post(
                f"/_spike/v1/vault/documents/{doc_a1}/access-grant?ttl_seconds=60",
                headers=auth_a,
            )
        ).json()["grant_token"]
        grant_a2 = (
            await client.post(
                f"/_spike/v1/vault/documents/{doc_a2}/access-grant?ttl_seconds=60",
                headers=auth_a,
            )
        ).json()["grant_token"]

        dl_a1 = await client.get(
            f"/_spike/v1/vault/documents/{doc_a1}/download",
            headers={**auth_a, "X-Vault-Grant": grant_a1},
        )
        assert dl_a1.status_code == 200
        cached_blob = client_cache.store(
            account_id=account_a,
            document_id=doc_a1,
            plaintext=dl_a1.content,
        )
        assert cached_blob.exists()
        assert SYNTH_PASSPORT_NUMBER.encode() not in cached_blob.read_bytes()
        assert client_cache.read(account_id=account_a, document_id=doc_a1) == SYNTH_PDF_BYTES

        # 1. Document revocation immediately invalidates STILL-UNEXPIRED grant_a1 and purges object.
        rev_doc = await client.post(
            f"/_spike/v1/vault/documents/{doc_a1}/revoke?purge_object=true",
            headers=auth_a,
        )
        assert rev_doc.status_code == 200
        assert rev_doc.json()["status"] == DocumentStatus.DELETED.value
        assert rev_doc.json()["object_purged"] is True

        # Replaying unexpired grant_a1 fails immediately with 403.
        replay_a1 = await client.get(
            f"/_spike/v1/vault/documents/{doc_a1}/download",
            headers={**auth_a, "X-Vault-Grant": grant_a1},
        )
        assert replay_a1.status_code == 403

        # Client cache cryptographic erasure + unlink removes encrypted blob cleanly.
        assert client_cache.revoke_and_wipe(account_id=account_a, document_id=doc_a1) is True
        assert not cached_blob.exists()
        with pytest.raises(PermissionError):
            client_cache.read(account_id=account_a, document_id=doc_a1)

        # 2. Remote session revocation immediately invalidates Account A's active token & grant_a2.
        rev_sess = await client.post("/_spike/v1/vault/sessions/revoke-all", headers=auth_a)
        assert rev_sess.status_code == 200
        assert rev_sess.json()["session_epoch"] == 2

        replay_a2 = await client.get(
            f"/_spike/v1/vault/documents/{doc_a2}/download",
            headers={**auth_a, "X-Vault-Grant": grant_a2},
        )
        assert replay_a2.status_code == 403
        meta_a2_after = await client.get(f"/_spike/v1/vault/documents/{doc_a2}", headers=auth_a)
        assert meta_a2_after.status_code == 403
        # Previously unseen pre-revocation token for Account A is ALSO immediately denied (403).
        unseen_after = await client.get(
            f"/_spike/v1/vault/documents/{doc_a2}",
            headers={"Authorization": f"Bearer {token_a_unseen}"},
        )
        assert unseen_after.status_code == 403

        # Account B remains completely active and unaffected.
        meta_b1 = await client.get(f"/_spike/v1/vault/documents/{doc_b1}", headers=auth_b)
        assert meta_b1.status_code == 200


async def test_ac_dc_05_sensitive_data_log_redaction_and_signed_url_repr_safety(
    harness: _SpikeHarness,
) -> None:
    token_a, _ = harness.mint_token(subject="user-alpha-001", token_id="jti-a-redaction")
    auth_a = {"Authorization": f"Bearer {token_a}"}
    http_logger = logging.getLogger("travel_partner")
    http_capture = _JsonLogCaptureHandler()
    http_logger.addHandler(http_capture)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=harness.app),
            base_url="http://testserver",
        ) as client:
            up = await client.post(
                "/_spike/v1/vault/documents",
                content=SYNTH_PNG_BYTES,
                headers={
                    **auth_a,
                    "Content-Type": "image/png",
                    "X-Trip-Id": "trip-kyoto-01",
                    "X-Document-Category": DocumentCategory.BOARDING_PASS.value,
                    "X-Storage-Provider": StorageProviderKind.S3.value,
                    "X-Original-Filename": SYNTH_ORIGINAL_FILENAME,
                },
            )
            assert up.status_code == 201
            doc_id = up.json()["document_id"]

            signed_res = await client.post(
                f"/_spike/v1/vault/documents/{doc_id}/signed-url?ttl_seconds=60",
                headers=auth_a,
            )
            assert signed_res.status_code == 200
            signed_url = signed_res.json()["signed_url"]

            grant_res = await client.post(
                f"/_spike/v1/vault/documents/{doc_id}/access-grant?ttl_seconds=60",
                headers=auth_a,
            )
            grant_token = grant_res.json()["grant_token"]
            dl_res = await client.get(
                f"/_spike/v1/vault/documents/{doc_id}/download",
                headers={**auth_a, "X-Vault-Grant": grant_token},
            )
            assert dl_res.status_code == 200
            # Trigger an HTTP 403 error path too so middleware error logs are also verified.
            denied_res = await client.get(
                f"/_spike/v1/vault/documents/{doc_id}/download",
                headers={**auth_a, "X-Vault-Grant": "invalid.grant"},
            )
            assert denied_res.status_code == 403
    finally:
        http_logger.removeHandler(http_capture)

    # Verify foundation SignedAccessUrl repr() never reveals the signed URL.
    signed_obj = SignedAccessUrl(url=signed_url, expires_in_seconds=60)
    assert signed_url not in repr(signed_obj)
    assert "s3-ephemeral-sig-88" not in repr(signed_obj)

    # Verify foundation JsonLogFormatter allowlist drops arbitrary sensitive extras AND scrubs
    # bearer JWTs / signed URLs injected into messages via sanitize_log_text.
    log_event(
        harness.logger,
        logging.WARNING,
        "vault_redaction_probe",
        request_id="req-redact-1",
        route="/_spike/v1/vault/documents/{document_id}/signed-url",
        error_code="FORBIDDEN",
        # Deliberately attempt to pass sensitive extras — JsonLogFormatter must strip them!
        signed_url=signed_url,
        passport_number=SYNTH_PASSPORT_NUMBER,
        booking_code=SYNTH_PNR_CODE,
        qr_payload=SYNTH_QR_PAYLOAD,
        original_filename=SYNTH_ORIGINAL_FILENAME,
        raw_token=token_a,
    )
    sanitized_err = sanitize_log_text(
        f"Upstream error calling {signed_url} with Authorization: Bearer {token_a}"
    )
    assert token_a not in sanitized_err
    assert "s3-ephemeral-sig-88" not in sanitized_err

    # Inspect EVERY captured JSON log line from both Vault routes and FastAPI HTTP middleware.
    all_lines = harness.log_capture.lines + http_capture.lines
    assert len(harness.log_capture.lines) >= 4
    assert len(http_capture.lines) >= 4
    combined_logs = "\n".join(all_lines)
    for forbidden in (
        token_a,
        signed_url,
        "s3-ephemeral-sig-88",
        "supa-ephemeral-sig-99",
        grant_token,
        SYNTH_PASSPORT_NUMBER,
        SYNTH_PNR_CODE,
        SYNTH_QR_PAYLOAD,
        SYNTH_ORIGINAL_FILENAME,
        SYNTH_RAW_MARKER,
    ):
        assert forbidden not in combined_logs

    # Confirm every emitted log line is valid structured JSON using only allowed schema keys.
    for line in all_lines:
        parsed = json.loads(line)
        assert "event" in parsed
        assert "signed_url" not in parsed
        assert "passport_number" not in parsed
        assert "raw_token" not in parsed
