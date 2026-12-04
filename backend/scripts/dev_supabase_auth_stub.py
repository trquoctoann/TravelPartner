"""Dev-only local Supabase Auth (GoTrue) + ES256 JWKS parity stub (plan v1.5 §2.5).

Strictly lives outside `backend/src/` and binds loopback only (`127.0.0.1:8001` by default).
Implements the exact GoTrue REST endpoints consumed by `SupabaseAuthClient` and mints real
asymmetric `ES256` JWTs verified by production `JwksTokenVerifier`:
  - GET  /auth/v1/.well-known/jwks.json
  - POST /auth/v1/signup
  - POST /auth/v1/token?grant_type=password|refresh_token
  - POST /auth/v1/recover
  - PUT  /auth/v1/user
  - POST /auth/v1/logout?scope=local|global|others
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.responses import JSONResponse

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_PUBLISHABLE_KEY = "local-dev-publishable-key"
DEFAULT_ACCESS_TOKEN_TTL_SECONDS = 3600
MIN_PASSWORD_LENGTH = 8


def _b64url_uint(value: int, length: int) -> str:
    raw = value.to_bytes(length, byteorder="big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _hash_password(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)


def _gotrue_error(status_code: int, error_code: str, msg: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "code": status_code,
            "error_code": error_code,
            "error": error_code,
            "msg": msg,
            "error_description": msg,
        },
    )


@dataclass
class _StubUser:
    user_id: str
    email: str
    password_salt: bytes
    password_hash: bytes
    confirmed: bool = True


@dataclass
class _StubRefreshRecord:
    token: str
    user_id: str
    session_id: str
    revoked: bool = False
    used: bool = False


@dataclass
class _StubRecoveryRecord:
    token: str
    user_id: str
    email: str
    expires_at: int
    used: bool = False


@dataclass
class DevAuthStubState:
    issuer: str
    publishable_key: str = DEFAULT_PUBLISHABLE_KEY
    access_token_ttl_seconds: int = DEFAULT_ACCESS_TOKEN_TTL_SECONDS
    require_email_confirmation: bool = False
    kid: str = field(default_factory=lambda: f"dev-es256-{secrets.token_hex(6)}")
    private_key: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP256R1())
    )
    users_by_email: dict[str, _StubUser] = field(default_factory=dict)
    users_by_id: dict[str, _StubUser] = field(default_factory=dict)
    refresh_tokens: dict[str, _StubRefreshRecord] = field(default_factory=dict)
    recovery_tokens: dict[str, _StubRecoveryRecord] = field(default_factory=dict)
    last_recovery_callbacks: dict[str, str] = field(default_factory=dict)
    clock_offset_seconds: int = 0

    def now_epoch(self) -> int:
        return int(time.time()) + self.clock_offset_seconds

    def public_jwks(self) -> dict[str, Any]:
        pub_numbers = self.private_key.public_key().public_numbers()
        return {
            "keys": [
                {
                    "kty": "EC",
                    "crv": "P-256",
                    "use": "sig",
                    "alg": "ES256",
                    "kid": self.kid,
                    "x": _b64url_uint(pub_numbers.x, 32),
                    "y": _b64url_uint(pub_numbers.y, 32),
                }
            ]
        }

    def mint_access_token(
        self,
        *,
        user: _StubUser,
        session_id: str,
        ttl_seconds: int | None = None,
    ) -> tuple[str, int, int]:
        now = self.now_epoch()
        ttl = ttl_seconds if ttl_seconds is not None else self.access_token_ttl_seconds
        exp = now + ttl
        payload = {
            "iss": self.issuer,
            "sub": user.user_id,
            "aud": "authenticated",
            "role": "authenticated",
            "email": user.email,
            "session_id": session_id,
            "iat": now,
            "exp": exp,
        }
        token = jwt.encode(
            payload,
            self.private_key,
            algorithm="ES256",
            headers={"kid": self.kid, "typ": "JWT"},
        )
        return token, ttl, exp

    def decode_bearer_token(self, token: str) -> dict[str, Any] | None:
        try:
            decoded = jwt.decode(
                token,
                self.private_key.public_key(),
                algorithms=["ES256"],
                audience="authenticated",
                issuer=self.issuer,
                options={"verify_exp": False},
            )
            return dict(decoded)
        except jwt.PyJWTError:
            return None

    def issue_session(
        self,
        *,
        user: _StubUser,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        sid = session_id or str(uuid.uuid4())
        access_token, expires_in, expires_at = self.mint_access_token(
            user=user,
            session_id=sid,
        )
        refresh_token = f"rt_dev_{secrets.token_urlsafe(32)}"
        self.refresh_tokens[refresh_token] = _StubRefreshRecord(
            token=refresh_token,
            user_id=user.user_id,
            session_id=sid,
        )
        return {
            "access_token": access_token,
            "token_type": "bearer",
            "expires_in": expires_in,
            "expires_at": expires_at,
            "refresh_token": refresh_token,
            "user": {
                "id": user.user_id,
                "email": user.email,
            },
        }


def assert_loopback_host(host: str) -> str:
    normalized = host.strip().lower()
    if normalized not in LOOPBACK_HOSTS:
        raise ValueError(
            f"dev_supabase_auth_stub.py only permits loopback hosts ({sorted(LOOPBACK_HOSTS)}), "
            f"refusing to bind {host!r}."
        )
    return normalized


def create_dev_auth_stub_app(
    *,
    issuer: str = "http://127.0.0.1:8001/auth/v1",
    publishable_key: str = DEFAULT_PUBLISHABLE_KEY,
    access_token_ttl_seconds: int = DEFAULT_ACCESS_TOKEN_TTL_SECONDS,
    require_email_confirmation: bool = False,
) -> tuple[FastAPI, DevAuthStubState]:
    state = DevAuthStubState(
        issuer=issuer.rstrip("/"),
        publishable_key=publishable_key,
        access_token_ttl_seconds=access_token_ttl_seconds,
        require_email_confirmation=require_email_confirmation,
    )
    app = FastAPI(title="TravelPartner Local Dev Auth Parity Stub", docs_url=None, redoc_url=None)

    def _require_apikey(apikey: str | None) -> JSONResponse | None:
        if not apikey or not hmac.compare_digest(apikey.strip(), state.publishable_key):
            return _gotrue_error(401, "invalid_api_key", "Missing or invalid publishable apikey.")
        return None

    async def _read_json_dict(request: Request) -> dict[str, Any] | None:
        try:
            body = await request.json()
        except ValueError, json.JSONDecodeError:
            return None
        return body if isinstance(body, dict) else None

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "issuer": state.issuer}

    @app.get("/auth/v1/.well-known/jwks.json")
    @app.get("/.well-known/jwks.json")
    def jwks() -> dict[str, Any]:
        return state.public_jwks()

    @app.post("/auth/v1/signup")
    async def signup(
        request: Request,
        apikey: str | None = Header(default=None, alias="apikey"),
        redirect_to: str | None = Query(default=None),
    ) -> Response:
        del redirect_to
        if err := _require_apikey(apikey):
            return err
        body = await _read_json_dict(request)
        if body is None:
            return _gotrue_error(400, "invalid_request", "Expected JSON object body.")
        raw_email = body.get("email")
        raw_password = body.get("password")
        if not isinstance(raw_email, str) or "@" not in raw_email.strip():
            return _gotrue_error(422, "validation_failed", "A valid email address is required.")
        if not isinstance(raw_password, str) or len(raw_password) < MIN_PASSWORD_LENGTH:
            return _gotrue_error(
                422,
                "weak_password",
                f"Password should be at least {MIN_PASSWORD_LENGTH} characters.",
            )

        email = raw_email.strip().lower()
        if email in state.users_by_email:
            return _gotrue_error(422, "user_already_exists", "User already registered.")

        salt = secrets.token_bytes(16)
        user = _StubUser(
            user_id=str(uuid.uuid4()),
            email=email,
            password_salt=salt,
            password_hash=_hash_password(raw_password, salt),
            confirmed=not state.require_email_confirmation,
        )
        state.users_by_email[email] = user
        state.users_by_id[user.user_id] = user

        if not user.confirmed:
            return JSONResponse(
                status_code=200,
                content={
                    "id": user.user_id,
                    "email": user.email,
                    "confirmation_sent_at": time.strftime(
                        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(state.now_epoch())
                    ),
                },
            )

        return JSONResponse(status_code=200, content=state.issue_session(user=user))

    @app.post("/auth/v1/token")
    async def token(
        request: Request,
        grant_type: str = Query(...),
        apikey: str | None = Header(default=None, alias="apikey"),
    ) -> Response:
        if err := _require_apikey(apikey):
            return err
        body = await _read_json_dict(request)
        if body is None:
            return _gotrue_error(400, "invalid_request", "Expected JSON object body.")

        if grant_type == "password":
            raw_email = body.get("email")
            raw_password = body.get("password")
            if not isinstance(raw_email, str) or not isinstance(raw_password, str):
                return _gotrue_error(400, "invalid_credentials", "Invalid login credentials.")
            user = state.users_by_email.get(raw_email.strip().lower())
            if user is None:
                return _gotrue_error(400, "invalid_credentials", "Invalid login credentials.")
            candidate_hash = _hash_password(raw_password, user.password_salt)
            if not hmac.compare_digest(candidate_hash, user.password_hash):
                return _gotrue_error(400, "invalid_credentials", "Invalid login credentials.")
            if not user.confirmed:
                return _gotrue_error(400, "email_not_confirmed", "Email not confirmed.")
            return JSONResponse(status_code=200, content=state.issue_session(user=user))

        if grant_type == "refresh_token":
            raw_rt = body.get("refresh_token")
            if not isinstance(raw_rt, str) or not raw_rt.strip():
                return _gotrue_error(400, "refresh_token_not_found", "Invalid Refresh Token.")
            record = state.refresh_tokens.get(raw_rt.strip())
            if record is None:
                return _gotrue_error(400, "refresh_token_not_found", "Invalid Refresh Token.")
            if record.used:
                return _gotrue_error(
                    400,
                    "refresh_token_already_used",
                    "Invalid Refresh Token: Already Used.",
                )
            if record.revoked:
                return _gotrue_error(
                    400,
                    "session_not_found",
                    "Invalid Refresh Token: Session Revoked.",
                )
            user = state.users_by_id.get(record.user_id)
            if user is None:
                return _gotrue_error(400, "session_not_found", "User session no longer exists.")

            record.used = True
            return JSONResponse(
                status_code=200,
                content=state.issue_session(user=user, session_id=record.session_id),
            )

        return _gotrue_error(400, "unsupported_grant_type", "Unsupported grant_type.")

    @app.post("/auth/v1/recover")
    async def recover(
        request: Request,
        apikey: str | None = Header(default=None, alias="apikey"),
        redirect_to: str = Query(default="travelpartner://auth/callback"),
    ) -> Response:
        if err := _require_apikey(apikey):
            return err
        body = await _read_json_dict(request)
        if body is None or not isinstance(body.get("email"), str):
            return _gotrue_error(400, "invalid_request", "Email is required.")
        email = body["email"].strip().lower()
        user = state.users_by_email.get(email)
        if user is not None:
            recovery_token = f"rec_dev_{secrets.token_urlsafe(24)}"
            state.recovery_tokens[recovery_token] = _StubRecoveryRecord(
                token=recovery_token,
                user_id=user.user_id,
                email=user.email,
                expires_at=state.now_epoch() + 900,
            )
            state.last_recovery_callbacks[email] = (
                f"{redirect_to}#access_token={recovery_token}&type=recovery"
            )
        # Always return 200 to prevent account enumeration (matching Supabase Auth).
        return JSONResponse(status_code=200, content={})

    @app.put("/auth/v1/user")
    async def update_user(
        request: Request,
        apikey: str | None = Header(default=None, alias="apikey"),
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> Response:
        if err := _require_apikey(apikey):
            return err
        if not authorization or not authorization.startswith("Bearer "):
            return _gotrue_error(401, "invalid_jwt", "Missing bearer token.")
        bearer = authorization[len("Bearer ") :].strip()
        body = await _read_json_dict(request)
        if body is None:
            return _gotrue_error(400, "invalid_request", "Expected JSON object body.")
        new_password = body.get("password")
        if not isinstance(new_password, str) or len(new_password) < MIN_PASSWORD_LENGTH:
            return _gotrue_error(
                422,
                "weak_password",
                f"Password should be at least {MIN_PASSWORD_LENGTH} characters.",
            )

        user: _StubUser | None = None
        rec = state.recovery_tokens.get(bearer)
        if rec is not None:
            if rec.used or rec.expires_at < state.now_epoch():
                return _gotrue_error(401, "otp_expired", "Recovery link has expired.")
            user = state.users_by_id.get(rec.user_id)
            rec.used = True
        else:
            claims = state.decode_bearer_token(bearer)
            if claims and isinstance(claims.get("sub"), str):
                exp = claims.get("exp")
                if isinstance(exp, int) and exp >= state.now_epoch():
                    user = state.users_by_id.get(claims["sub"])

        if user is None:
            return _gotrue_error(401, "invalid_jwt", "Invalid or expired token.")

        salt = secrets.token_bytes(16)
        user.password_salt = salt
        user.password_hash = _hash_password(new_password, salt)
        return JSONResponse(status_code=200, content={"id": user.user_id, "email": user.email})

    @app.post("/auth/v1/logout")
    async def logout(
        apikey: str | None = Header(default=None, alias="apikey"),
        authorization: str | None = Header(default=None, alias="Authorization"),
        scope: str = Query(default="global"),
    ) -> Response:
        if err := _require_apikey(apikey):
            return err
        if not authorization or not authorization.startswith("Bearer "):
            return _gotrue_error(401, "invalid_jwt", "Missing bearer token.")
        bearer = authorization[len("Bearer ") :].strip()
        claims = state.decode_bearer_token(bearer)
        if claims is None or not isinstance(claims.get("sub"), str):
            return _gotrue_error(401, "invalid_jwt", "Invalid access token.")
        user_id = claims["sub"]
        caller_sid = claims.get("session_id")

        if scope not in {"local", "global", "others"}:
            return _gotrue_error(400, "invalid_request", "Unsupported logout scope.")

        for record in state.refresh_tokens.values():
            if record.user_id != user_id:
                continue
            should_revoke = (
                scope == "global"
                or (scope == "local" and record.session_id == caller_sid)
                or (scope == "others" and record.session_id != caller_sid)
            )
            if should_revoke:
                record.revoked = True

        return Response(status_code=204)

    return app, state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run TravelPartner local dev Supabase Auth (GoTrue) + ES256 JWKS parity stub."
    )
    parser.add_argument(
        "--host", default="127.0.0.1", help="Loopback bind host (default 127.0.0.1)"
    )
    parser.add_argument("--port", type=int, default=8001, help="Bind port (default 8001)")
    parser.add_argument(
        "--publishable-key",
        default=DEFAULT_PUBLISHABLE_KEY,
        help="Expected non-secret apikey header",
    )
    parser.add_argument(
        "--access-token-ttl",
        type=int,
        default=DEFAULT_ACCESS_TOKEN_TTL_SECONDS,
        help="Access JWT lifetime in seconds (default 3600)",
    )
    parser.add_argument(
        "--require-confirmation",
        action="store_true",
        help="Simulate email confirmation required on /signup",
    )
    args = parser.parse_args(argv)
    safe_host = assert_loopback_host(args.host)
    issuer = f"http://{safe_host}:{args.port}/auth/v1"

    app, _state = create_dev_auth_stub_app(
        issuer=issuer,
        publishable_key=args.publishable_key,
        access_token_ttl_seconds=args.access_token_ttl,
        require_email_confirmation=args.require_confirmation,
    )
    import uvicorn

    uvicorn.run(app, host=safe_host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
