from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel, Field

from travel_partner.api.dependencies import get_current_principal
from travel_partner.core.auth import (
    AuthorizationDecision,
    AuthorizationRequest,
    Principal,
    derive_actor_key,
    derive_external_identity_hash,
    require_authorized,
)
from travel_partner.core.clock import Clock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.storage import (
    ObjectLocator,
    SignedAccessUrl,
    StorageProviderKind,
    StorageTooLargeError,
    StorageUnsupportedCapabilityError,
    read_verified_bytes,
    validate_opaque_object_key,
)
from travel_partner.platform.observability import log_event
from travel_partner.platform.storage.service import AuthorizedStorageService

MAX_DOCUMENT_BYTES = 10_000_000  # 10 MB hard per-file limit (AC-05.3 / BR-05.4)
HIGH_SENSITIVITY_MAX_GRANT_TTL_SECONDS = 60
STANDARD_MAX_GRANT_TTL_SECONDS = 300
ALLOWED_MIME_TYPES: frozenset[str] = frozenset({"application/pdf", "image/jpeg", "image/png"})


class DocumentCategory(StrEnum):
    PASSPORT = "PASSPORT"
    VISA = "VISA"
    ID_CARD = "ID_CARD"
    INSURANCE = "INSURANCE"
    BOARDING_PASS = "BOARDING_PASS"
    HOTEL_VOUCHER = "HOTEL_VOUCHER"
    TICKET = "TICKET"
    OTHER = "OTHER"


HIGH_SENSITIVITY_CATEGORIES: frozenset[DocumentCategory] = frozenset(
    {
        DocumentCategory.PASSPORT,
        DocumentCategory.VISA,
        DocumentCategory.ID_CARD,
        DocumentCategory.INSURANCE,
    }
)


class DocumentVisibility(StrEnum):
    PRIVATE = "PRIVATE"
    TRIP_SHARED = "TRIP_SHARED"


class DocumentStatus(StrEnum):
    ACTIVE = "ACTIVE"
    REVOKED = "REVOKED"
    DELETED = "DELETED"


class DocumentScanStatus(StrEnum):
    """Explicit R1 feasibility scan state: never falsely marks unscanned files as SAFE."""

    ACCEPTED_UNSCANNED = "ACCEPTED_UNSCANNED"


def verify_magic_bytes(*, mime_type: str, data: bytes) -> bool:
    """Verify binary file header magic bytes match the declared allowlisted MIME type."""
    if mime_type == "application/pdf":
        return data.startswith(b"%PDF-")
    if mime_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    return False


async def _bytes_stream(data: bytes, *, chunk_size: int = 16384) -> AsyncIterator[bytes]:
    for idx in range(0, len(data), chunk_size):
        yield data[idx : idx + chunk_size]


@dataclass(slots=True)
class VaultDocument:
    document_id: str
    owner_account_id: str
    trip_id: str
    category: DocumentCategory
    visibility: DocumentVisibility
    status: DocumentStatus
    scan_status: DocumentScanStatus
    access_epoch: int
    content_type: str
    byte_size: int
    sha256: str
    locator: ObjectLocator
    created_at: datetime


class SessionRegistry:
    """Tracks per-account session epochs and token bindings for immediate remote logout.

    Keys sessions by canonical `(issuer, subject)` external identity hash so principals match
    identically whether or not a route enriches `internal_account_id` (e.g. RLS sync routes).
    """

    def __init__(self) -> None:
        self._epochs: dict[str, int] = {}
        self._token_bindings: dict[str, tuple[str, int]] = {}

    @staticmethod
    def session_key_for_principal(principal: Principal) -> str:
        return derive_external_identity_hash(principal.issuer, principal.subject)

    def current_epoch(self, account_id: str) -> int:
        return self._epochs.get(account_id, 1)

    def register_session_token(self, account_id: str, token_id: str) -> int:
        epoch = self.current_epoch(account_id)
        self._token_bindings[token_id] = (account_id, epoch)
        return epoch

    def is_principal_active(self, principal: Principal) -> bool:
        session_key = self.session_key_for_principal(principal)
        active_epoch = self.current_epoch(session_key)
        if principal.token_id is None:
            return active_epoch == 1
        binding = self._token_bindings.get(principal.token_id)
        if binding is None:
            if active_epoch > 1:
                return False
            self._token_bindings[principal.token_id] = (session_key, 1)
            return True
        return binding == (session_key, active_epoch)

    def revoke_all_sessions(self, account_id: str) -> int:
        next_epoch = self.current_epoch(account_id) + 1
        self._epochs[account_id] = next_epoch
        return next_epoch


class VaultRegistry:
    """In-memory isolated metadata index for DOC-00 feasibility verification."""

    def __init__(self) -> None:
        self._by_id: dict[str, VaultDocument] = {}
        self._by_object_key: dict[str, VaultDocument] = {}
        self._reserved_upload_owners: dict[str, str] = {}

    def reserve_upload_key(self, object_key: str, owner_account_id: str) -> None:
        self._reserved_upload_owners[object_key] = owner_account_id

    def release_upload_reservation(self, object_key: str) -> None:
        self._reserved_upload_owners.pop(object_key, None)

    def reserved_owner_for(self, object_key: str) -> str | None:
        return self._reserved_upload_owners.get(object_key)

    def add(self, doc: VaultDocument) -> None:
        self._by_id[doc.document_id] = doc
        self._by_object_key[doc.locator.object_key] = doc
        self._reserved_upload_owners.pop(doc.locator.object_key, None)

    def get(self, document_id: str) -> VaultDocument | None:
        return self._by_id.get(document_id)

    def get_by_object_key(self, object_key: str) -> VaultDocument | None:
        return self._by_object_key.get(object_key)


class VaultObjectAuthorizer:
    """Deny-by-default Authorizer plugged directly into foundation AuthorizedStorageService."""

    def __init__(self, *, registry: VaultRegistry, sessions: SessionRegistry) -> None:
        self._registry = registry
        self._sessions = sessions

    async def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        if not self._sessions.is_principal_active(request.principal):
            return AuthorizationDecision(allowed=False, reason="Session has been revoked.")

        caller_account_id = derive_actor_key(request.principal)
        if request.owner_account_id is not None and request.owner_account_id != caller_account_id:
            return AuthorizationDecision(
                allowed=False,
                reason="Caller does not match resource owner.",
            )

        if request.action == "storage.object.put":
            if "vault:write" not in request.principal.scopes:
                return AuthorizationDecision(allowed=False, reason="Missing vault:write scope.")
            if request.resource_id is None:
                return AuthorizationDecision(allowed=False, reason="Missing object key.")
            reserved_owner = self._registry.reserved_owner_for(request.resource_id)
            if reserved_owner != caller_account_id:
                return AuthorizationDecision(
                    allowed=False,
                    reason="Object key is not reserved for caller.",
                )
            return AuthorizationDecision(allowed=True, reason="Owner vault upload authorized.")

        if request.action in {
            "storage.object.read",
            "storage.object.stat",
            "storage.object.sign_read",
            "storage.object.delete",
            "vault.document.read",
            "vault.document.revoke",
        }:
            required_scope = (
                "vault:write"
                if request.action in {"storage.object.delete", "vault.document.revoke"}
                else "vault:read"
            )
            if required_scope not in request.principal.scopes:
                return AuthorizationDecision(
                    allowed=False,
                    reason=f"Missing required scope {required_scope}.",
                )
            if request.resource_id is None:
                return AuthorizationDecision(allowed=False, reason="Missing resource identifier.")

            doc = (
                self._registry.get(request.resource_id)
                if request.resource_type == "vault_document"
                else self._registry.get_by_object_key(request.resource_id)
            )
            if doc is None:
                return AuthorizationDecision(allowed=False, reason="Document not found.")
            if doc.owner_account_id != caller_account_id:
                return AuthorizationDecision(allowed=False, reason="Cross-account access denied.")
            if (
                request.action not in {"storage.object.delete", "vault.document.revoke"}
                and doc.status != DocumentStatus.ACTIVE
            ):
                return AuthorizationDecision(allowed=False, reason="Document is not active.")
            if (
                request.action == "storage.object.sign_read"
                and doc.category in HIGH_SENSITIVITY_CATEGORIES
            ):
                return AuthorizationDecision(
                    allowed=False,
                    reason="High-sensitivity documents must use revocable authorized streaming.",
                )
            return AuthorizationDecision(allowed=True, reason="Owner vault access authorized.")

        return AuthorizationDecision(allowed=False, reason="Action denied by default.")


@dataclass(frozen=True, slots=True)
class IssuedStreamGrant:
    grant_token: str
    expires_in_seconds: int
    expires_at_epoch: int
    doc_access_epoch: int
    session_epoch: int


class StreamGrantSigner:
    """Short-lived HMAC-SHA256 grant bound to document, owner, doc epoch, and session epoch."""

    def __init__(self, secret_key: bytes) -> None:
        if len(secret_key) < 32:
            raise ValueError("Stream grant signing key must be at least 32 bytes.")
        self._secret_key = secret_key

    def _sign(self, payload_b64: str) -> str:
        sig = hmac.new(self._secret_key, payload_b64.encode("ascii"), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")

    def issue(
        self,
        *,
        doc: VaultDocument,
        account_id: str,
        session_epoch: int,
        ttl_seconds: int,
        now: datetime,
    ) -> IssuedStreamGrant:
        max_ttl = (
            HIGH_SENSITIVITY_MAX_GRANT_TTL_SECONDS
            if doc.category in HIGH_SENSITIVITY_CATEGORIES
            else STANDARD_MAX_GRANT_TTL_SECONDS
        )
        if ttl_seconds < 1 or ttl_seconds > max_ttl:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail=f"Download grant TTL must be between 1 and {max_ttl} seconds.",
            )
        exp_ts = int(now.timestamp()) + ttl_seconds
        payload = {
            "gid": uuid4().hex[:16],
            "doc_id": doc.document_id,
            "acct": account_id,
            "doc_epoch": doc.access_epoch,
            "sess_epoch": session_epoch,
            "exp": exp_ts,
        }
        payload_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        payload_b64 = base64.urlsafe_b64encode(payload_bytes).rstrip(b"=").decode("ascii")
        sig_b64 = self._sign(payload_b64)
        return IssuedStreamGrant(
            grant_token=f"{payload_b64}.{sig_b64}",
            expires_in_seconds=ttl_seconds,
            expires_at_epoch=exp_ts,
            doc_access_epoch=doc.access_epoch,
            session_epoch=session_epoch,
        )

    def verify(
        self,
        *,
        grant_token: str,
        doc: VaultDocument,
        caller_account_id: str,
        current_session_epoch: int,
        now: datetime,
    ) -> None:
        parts = grant_token.split(".")
        if len(parts) != 2:
            raise AppError(
                code=ErrorCode.FORBIDDEN,
                detail="Download access grant is invalid, expired, or revoked.",
            )
        payload_b64, provided_sig = parts
        expected_sig = self._sign(payload_b64)
        if not hmac.compare_digest(provided_sig, expected_sig):
            raise AppError(
                code=ErrorCode.FORBIDDEN,
                detail="Download access grant is invalid, expired, or revoked.",
            )
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        try:
            payload: dict[str, Any] = json.loads(base64.urlsafe_b64decode(padded))
        except Exception as exc:
            raise AppError(
                code=ErrorCode.FORBIDDEN,
                detail="Download access grant is invalid, expired, or revoked.",
            ) from exc

        now_ts = int(now.timestamp())
        if (
            doc.status != DocumentStatus.ACTIVE
            or payload.get("doc_id") != doc.document_id
            or payload.get("acct") != caller_account_id
            or payload.get("doc_epoch") != doc.access_epoch
            or payload.get("sess_epoch") != current_session_epoch
            or not isinstance(payload.get("exp"), int)
            or now_ts >= payload["exp"]
        ):
            raise AppError(
                code=ErrorCode.FORBIDDEN,
                detail="Download access grant is invalid, expired, or revoked.",
            )


class DocumentMetadataResponse(BaseModel):
    document_id: str
    trip_id: str
    category: DocumentCategory
    visibility: DocumentVisibility
    status: DocumentStatus
    scan_status: DocumentScanStatus
    access_epoch: int
    content_type: str
    byte_size: int
    sha256: str
    storage_provider: StorageProviderKind


class StreamGrantResponse(BaseModel):
    document_id: str
    grant_token: str
    expires_in_seconds: int
    access_mode: str = Field(default="AUTHORIZED_STREAM")


class SignedUrlResponse(BaseModel):
    document_id: str
    signed_url: str
    expires_in_seconds: int
    storage_provider: StorageProviderKind


class RevokeDocumentResponse(BaseModel):
    document_id: str
    status: DocumentStatus
    access_epoch: int
    object_purged: bool


class RevokeSessionsResponse(BaseModel):
    session_epoch: int


NO_STORE_HEADERS: dict[str, str] = {
    "Cache-Control": "private, no-store, max-age=0",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
}


def create_spike_vault_router(
    *,
    storage_service: AuthorizedStorageService,
    provider_upload_services: dict[StorageProviderKind, AuthorizedStorageService],
    authorizer: VaultObjectAuthorizer,
    registry: VaultRegistry,
    sessions: SessionRegistry,
    grant_signer: StreamGrantSigner,
    clock: Clock,
    logger: logging.Logger,
) -> APIRouter:
    """Create isolated DOC-00 FastAPI router exercising real auth, storage & log boundaries."""
    router = APIRouter(prefix="/_spike/v1/vault", tags=["SpikeVaultDOC00"])

    @router.post("/documents", status_code=201, response_model=DocumentMetadataResponse)
    async def upload_document(
        request: Request,
        response: Response,
        principal: Annotated[Principal, Depends(get_current_principal)],
        x_trip_id: Annotated[str, Header(alias="X-Trip-Id")],
        x_document_category: Annotated[DocumentCategory, Header(alias="X-Document-Category")],
        x_content_sha256: Annotated[str | None, Header(alias="X-Content-SHA256")] = None,
        x_visibility: Annotated[DocumentVisibility | None, Header(alias="X-Visibility")] = None,
        x_explicit_share_confirm: Annotated[bool, Header(alias="X-Explicit-Share-Confirm")] = False,
        x_storage_provider: Annotated[
            StorageProviderKind | None, Header(alias="X-Storage-Provider")
        ] = None,
        x_original_filename: Annotated[str | None, Header(alias="X-Original-Filename")] = None,
    ) -> DocumentMetadataResponse:
        # Original filename is intentionally ignored from object keys, logs, and download headers.
        _ = x_original_filename
        caller_account_id = derive_actor_key(principal)
        if not sessions.is_principal_active(principal):
            raise AppError(
                code=ErrorCode.FORBIDDEN,
                detail="You do not have permission to perform this action.",
            )

        # Enforce BR-05.2: Passport, Visa, ID_CARD, INSURANCE default server-side to PRIVATE.
        if x_visibility is None:
            resolved_visibility = DocumentVisibility.PRIVATE
        elif (
            x_document_category in HIGH_SENSITIVITY_CATEGORIES
            and x_visibility == DocumentVisibility.TRIP_SHARED
            and not x_explicit_share_confirm
        ):
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail=(
                    "High-sensitivity documents default to PRIVATE and require explicit share "
                    "confirmation."
                ),
            )
        else:
            resolved_visibility = x_visibility

        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type not in ALLOWED_MIME_TYPES:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail="Unsupported document content type.",
            )

        body = await request.body()
        if len(body) == 0:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail="Document body must not be empty.",
            )
        if len(body) > MAX_DOCUMENT_BYTES:
            raise AppError(
                code=ErrorCode.PAYLOAD_TOO_LARGE,
                detail=f"Document exceeds maximum allowed size of {MAX_DOCUMENT_BYTES} bytes.",
            )
        if not verify_magic_bytes(mime_type=content_type, data=body):
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail="Document binary header does not match declared MIME type.",
            )

        computed_sha256 = hashlib.sha256(body).hexdigest()
        if x_content_sha256 is not None and x_content_sha256.lower() != computed_sha256:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail="Declared SHA-256 digest does not match uploaded bytes.",
            )

        opaque_object_key = validate_opaque_object_key(f"v1/vault/{uuid4().hex}")
        target_service = (
            provider_upload_services[x_storage_provider]
            if x_storage_provider is not None
            else storage_service
        )
        registry.reserve_upload_key(opaque_object_key, caller_account_id)
        try:
            stored = await target_service.put(
                principal=principal,
                object_key=opaque_object_key,
                stream=_bytes_stream(body),
                expected_size=len(body),
                expected_sha256=computed_sha256,
                content_type=content_type,
            )
        except StorageTooLargeError as exc:
            registry.release_upload_reservation(opaque_object_key)
            raise AppError(
                code=ErrorCode.PAYLOAD_TOO_LARGE,
                detail="Document exceeds maximum allowed storage size.",
            ) from exc
        except Exception:
            registry.release_upload_reservation(opaque_object_key)
            raise

        doc = VaultDocument(
            document_id=f"doc-{uuid4().hex[:16]}",
            owner_account_id=caller_account_id,
            trip_id=x_trip_id,
            category=x_document_category,
            visibility=resolved_visibility,
            status=DocumentStatus.ACTIVE,
            scan_status=DocumentScanStatus.ACCEPTED_UNSCANNED,
            access_epoch=1,
            content_type=content_type,
            byte_size=stored.byte_size,
            sha256=stored.sha256,
            locator=stored.locator,
            created_at=clock.now(),
        )
        registry.add(doc)
        for header_name, header_value in NO_STORE_HEADERS.items():
            response.headers[header_name] = header_value

        log_event(
            logger,
            logging.INFO,
            "vault_document_uploaded",
            request_id=getattr(request.state, "request_id", None),
            route="/_spike/v1/vault/documents",
            method="POST",
            status_code=201,
            actor_id=caller_account_id,
        )
        return DocumentMetadataResponse(
            document_id=doc.document_id,
            trip_id=doc.trip_id,
            category=doc.category,
            visibility=doc.visibility,
            status=doc.status,
            scan_status=doc.scan_status,
            access_epoch=doc.access_epoch,
            content_type=doc.content_type,
            byte_size=doc.byte_size,
            sha256=doc.sha256,
            storage_provider=doc.locator.provider,
        )

    @router.get("/documents/{document_id}", response_model=DocumentMetadataResponse)
    async def get_document_metadata(
        document_id: str,
        request: Request,
        response: Response,
        principal: Annotated[Principal, Depends(get_current_principal)],
    ) -> DocumentMetadataResponse:
        doc = registry.get(document_id)
        await require_authorized(
            authorizer,
            AuthorizationRequest(
                principal=principal,
                action="vault.document.read",
                resource_type="vault_document",
                resource_id=document_id,
                owner_account_id=doc.owner_account_id if doc is not None else None,
            ),
        )
        assert doc is not None
        for header_name, header_value in NO_STORE_HEADERS.items():
            response.headers[header_name] = header_value

        log_event(
            logger,
            logging.INFO,
            "vault_document_metadata_read",
            request_id=getattr(request.state, "request_id", None),
            route="/_spike/v1/vault/documents/{document_id}",
            method="GET",
            status_code=200,
            actor_id=derive_actor_key(principal),
        )
        return DocumentMetadataResponse(
            document_id=doc.document_id,
            trip_id=doc.trip_id,
            category=doc.category,
            visibility=doc.visibility,
            status=doc.status,
            scan_status=doc.scan_status,
            access_epoch=doc.access_epoch,
            content_type=doc.content_type,
            byte_size=doc.byte_size,
            sha256=doc.sha256,
            storage_provider=doc.locator.provider,
        )

    @router.post("/documents/{document_id}/access-grant", response_model=StreamGrantResponse)
    async def issue_stream_grant(
        document_id: str,
        request: Request,
        response: Response,
        principal: Annotated[Principal, Depends(get_current_principal)],
        ttl_seconds: Annotated[int, Query()] = 60,
    ) -> StreamGrantResponse:
        doc = registry.get(document_id)
        await require_authorized(
            authorizer,
            AuthorizationRequest(
                principal=principal,
                action="vault.document.read",
                resource_type="vault_document",
                resource_id=document_id,
                owner_account_id=doc.owner_account_id if doc is not None else None,
            ),
        )
        assert doc is not None
        caller_account_id = derive_actor_key(principal)
        issued = grant_signer.issue(
            doc=doc,
            account_id=caller_account_id,
            session_epoch=sessions.current_epoch(caller_account_id),
            ttl_seconds=ttl_seconds,
            now=clock.now(),
        )
        for header_name, header_value in NO_STORE_HEADERS.items():
            response.headers[header_name] = header_value

        log_event(
            logger,
            logging.INFO,
            "vault_stream_grant_issued",
            request_id=getattr(request.state, "request_id", None),
            route="/_spike/v1/vault/documents/{document_id}/access-grant",
            method="POST",
            status_code=200,
            actor_id=caller_account_id,
        )
        return StreamGrantResponse(
            document_id=doc.document_id,
            grant_token=issued.grant_token,
            expires_in_seconds=issued.expires_in_seconds,
        )

    @router.get("/documents/{document_id}/download")
    async def download_document_stream(
        document_id: str,
        request: Request,
        principal: Annotated[Principal, Depends(get_current_principal)],
        x_vault_grant: Annotated[str | None, Header(alias="X-Vault-Grant")] = None,
    ) -> Response:
        doc = registry.get(document_id)
        # Authorize document ownership BEFORE validating the stream grant so non-owners receive
        # the exact same generic 403 error for existing vs. unknown document IDs (no oracle).
        await require_authorized(
            authorizer,
            AuthorizationRequest(
                principal=principal,
                action="vault.document.read",
                resource_type="vault_document",
                resource_id=document_id,
                owner_account_id=doc.owner_account_id if doc is not None else None,
            ),
        )
        assert doc is not None
        if x_vault_grant is None:
            raise AppError(
                code=ErrorCode.FORBIDDEN,
                detail="You do not have permission to perform this action.",
            )
        caller_account_id = derive_actor_key(principal)
        grant_signer.verify(
            grant_token=x_vault_grant,
            doc=doc,
            caller_account_id=caller_account_id,
            current_session_epoch=sessions.current_epoch(caller_account_id),
            now=clock.now(),
        )
        download = await storage_service.download(
            principal=principal,
            locator=doc.locator,
            expected_size=doc.byte_size,
            expected_sha256=doc.sha256,
        )
        verified_bytes = await read_verified_bytes(download)

        log_event(
            logger,
            logging.INFO,
            "vault_document_downloaded",
            request_id=getattr(request.state, "request_id", None),
            route="/_spike/v1/vault/documents/{document_id}/download",
            method="GET",
            status_code=200,
            actor_id=caller_account_id,
        )
        return Response(
            content=verified_bytes,
            media_type=doc.content_type,
            headers={
                **NO_STORE_HEADERS,
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": 'attachment; filename="document.bin"',
                "X-Content-SHA256": doc.sha256,
            },
        )

    @router.post("/documents/{document_id}/signed-url", response_model=SignedUrlResponse)
    async def create_provider_signed_url(
        document_id: str,
        request: Request,
        response: Response,
        principal: Annotated[Principal, Depends(get_current_principal)],
        ttl_seconds: Annotated[int, Query()] = 60,
    ) -> SignedUrlResponse:
        doc = registry.get(document_id)
        # Authorize document ownership first so non-owners receive uniform 403 responses for
        # existing vs. unknown document IDs regardless of TTL or storage provider.
        await require_authorized(
            authorizer,
            AuthorizationRequest(
                principal=principal,
                action="vault.document.read",
                resource_type="vault_document",
                resource_id=document_id,
                owner_account_id=doc.owner_account_id if doc is not None else None,
            ),
        )
        assert doc is not None
        try:
            signed: SignedAccessUrl = await storage_service.create_signed_read_url(
                principal=principal,
                locator=doc.locator,
                ttl_seconds=ttl_seconds,
            )
        except ValueError as exc:
            raise AppError(code=ErrorCode.VALIDATION_ERROR, detail=str(exc)) from exc
        except StorageUnsupportedCapabilityError as exc:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail=(
                    "Configured storage provider requires authorized streaming instead of "
                    "signed URLs."
                ),
            ) from exc

        for header_name, header_value in NO_STORE_HEADERS.items():
            response.headers[header_name] = header_value

        # Explicitly omit signed.url from logs; log only route template and actor ID.
        log_event(
            logger,
            logging.INFO,
            "vault_signed_url_issued",
            request_id=getattr(request.state, "request_id", None),
            route="/_spike/v1/vault/documents/{document_id}/signed-url",
            method="POST",
            status_code=200,
            actor_id=derive_actor_key(principal),
        )
        return SignedUrlResponse(
            document_id=doc.document_id,
            signed_url=signed.url,
            expires_in_seconds=signed.expires_in_seconds,
            storage_provider=doc.locator.provider,
        )

    @router.post("/documents/{document_id}/revoke", response_model=RevokeDocumentResponse)
    async def revoke_document(
        document_id: str,
        request: Request,
        response: Response,
        principal: Annotated[Principal, Depends(get_current_principal)],
        purge_object: Annotated[bool, Query()] = False,
    ) -> RevokeDocumentResponse:
        doc = registry.get(document_id)
        await require_authorized(
            authorizer,
            AuthorizationRequest(
                principal=principal,
                action="vault.document.revoke",
                resource_type="vault_document",
                resource_id=document_id,
                owner_account_id=doc.owner_account_id if doc is not None else None,
            ),
        )
        assert doc is not None
        doc.access_epoch += 1
        doc.status = DocumentStatus.REVOKED

        purged = False
        if purge_object:
            await storage_service.delete(
                principal=principal,
                locator=doc.locator,
                expected_object_key=doc.locator.object_key,
                expected_size=doc.byte_size,
                expected_sha256=doc.sha256,
            )
            doc.status = DocumentStatus.DELETED
            purged = True

        for header_name, header_value in NO_STORE_HEADERS.items():
            response.headers[header_name] = header_value

        log_event(
            logger,
            logging.INFO,
            "vault_document_revoked",
            request_id=getattr(request.state, "request_id", None),
            route="/_spike/v1/vault/documents/{document_id}/revoke",
            method="POST",
            status_code=200,
            actor_id=derive_actor_key(principal),
        )
        return RevokeDocumentResponse(
            document_id=doc.document_id,
            status=doc.status,
            access_epoch=doc.access_epoch,
            object_purged=purged,
        )

    @router.post("/sessions/revoke-all", response_model=RevokeSessionsResponse)
    async def revoke_all_sessions(
        request: Request,
        response: Response,
        principal: Annotated[Principal, Depends(get_current_principal)],
    ) -> RevokeSessionsResponse:
        if not sessions.is_principal_active(principal):
            raise AppError(
                code=ErrorCode.FORBIDDEN,
                detail="You do not have permission to perform this action.",
            )
        caller_account_id = derive_actor_key(principal)
        next_epoch = sessions.revoke_all_sessions(caller_account_id)
        for header_name, header_value in NO_STORE_HEADERS.items():
            response.headers[header_name] = header_value

        log_event(
            logger,
            logging.INFO,
            "vault_sessions_revoked",
            request_id=getattr(request.state, "request_id", None),
            route="/_spike/v1/vault/sessions/revoke-all",
            method="POST",
            status_code=200,
            actor_id=caller_account_id,
        )
        return RevokeSessionsResponse(session_epoch=next_epoch)

    return router


@dataclass(slots=True)
class ClientEncryptedVaultCache:
    """Host-side AEAD encrypted cache helper verifying end-to-end download -> cache -> revoke."""

    cache_dir: Path
    _keys: dict[tuple[str, str], bytes] = field(default_factory=dict)
    _paths: dict[tuple[str, str], tuple[Path, str]] = field(default_factory=dict)

    def store(self, *, account_id: str, document_id: str, plaintext: bytes) -> Path:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        dek = os.urandom(32)
        nonce = os.urandom(12)
        sha256 = hashlib.sha256(plaintext).hexdigest()
        aad = f"doc00-cache|v1|{account_id}|{document_id}|{sha256}".encode()
        ciphertext = AESGCM(dek).encrypt(nonce, plaintext, aad)
        blob_path = self.cache_dir / f"{uuid4().hex}.enc"
        blob_path.write_bytes(b"\x01" + nonce + ciphertext)
        self._keys[(account_id, document_id)] = dek
        self._paths[(account_id, document_id)] = (blob_path, sha256)
        return blob_path

    def read(self, *, account_id: str, document_id: str) -> bytes:
        entry = self._paths.get((account_id, document_id))
        dek = self._keys.get((account_id, document_id))
        if entry is None or dek is None:
            raise PermissionError("Cached document key or entry is unavailable.")
        blob_path, sha256 = entry
        raw = blob_path.read_bytes()
        if len(raw) < 1 + 12 + 16 or raw[0] != 1:
            raise ValueError("Invalid encrypted cache blob.")
        nonce = raw[1:13]
        ciphertext = raw[13:]
        aad = f"doc00-cache|v1|{account_id}|{document_id}|{sha256}".encode()
        plaintext = AESGCM(dek).decrypt(nonce, ciphertext, aad)
        if hashlib.sha256(plaintext).hexdigest() != sha256:
            raise ValueError("Decrypted blob checksum mismatch.")
        return plaintext

    def revoke_and_wipe(self, *, account_id: str, document_id: str) -> bool:
        # Cryptographic erasure FIRST, then unlink ciphertext blob.
        self._keys.pop((account_id, document_id), None)
        entry = self._paths.pop((account_id, document_id), None)
        if entry is None:
            return False
        blob_path, _ = entry
        if blob_path.exists():
            blob_path.unlink()
            return True
        return False
