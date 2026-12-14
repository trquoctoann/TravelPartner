from __future__ import annotations

import ipaddress
import json
import os
import re
from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlparse

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

LOCAL_DEFAULT_TRUSTED_HOSTS: tuple[str, ...] = (
    "localhost",
    "127.0.0.1",
    "testserver",
    "host.docker.internal",
)
_LOCAL_LOOPBACK_HOSTS: frozenset[str] = frozenset(
    {"localhost", "127.0.0.1", "::1", "testserver", "host.docker.internal"}
)
_PROXY_WILDCARD_NETWORKS: frozenset[ipaddress.IPv4Network | ipaddress.IPv6Network] = frozenset(
    {
        ipaddress.IPv4Network("0.0.0.0/0"),
        ipaddress.IPv6Network("::/0"),
    }
)
_SECRET_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "database_url",
        "db_migrator_url",
        "supabase_storage_key",
        "geoapify_api_key",
        "ors_api_key",
        "booking_ref_encryption_key",
    }
)
_PG_ROLE_IDENTIFIER_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_OPERATOR_IDENTITY_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{1,63}$")
_FORBIDDEN_WORKER_DB_ROLES: frozenset[str] = frozenset({"tp_app", "tp_migrator", "postgres"})
_FORBIDDEN_API_DB_ROLES: frozenset[str] = frozenset({"tp_worker", "tp_migrator", "postgres"})


class Environment(StrEnum):
    LOCAL = "local"
    STAGING = "staging"
    PRODUCTION = "production"


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class AuthAlgorithm(StrEnum):
    ES256 = "ES256"
    RS256 = "RS256"


class StorageProvider(StrEnum):
    LOCAL = "local"
    SUPABASE = "supabase"
    S3 = "s3"


class S3AddressingStyle(StrEnum):
    AUTO = "auto"
    PATH = "path"
    VIRTUAL = "virtual"


class S3ServerSideEncryption(StrEnum):
    AES256 = "AES256"
    AWS_KMS = "aws:kms"


class MapProvider(StrEnum):
    NONE = "none"
    GEOAPIFY = "geoapify"
    PHOTON = "photon"
    NOMINATIM = "nominatim"


class RoutingProvider(StrEnum):
    NONE = "none"
    GEOAPIFY = "geoapify"
    ORS = "ors"


type ProxyNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


class SettingsValidationError(ValueError):
    """Sanitized startup configuration error that never exposes raw secret inputs."""

    def __init__(self, *, model_name: str, issues: tuple[dict[str, Any], ...]) -> None:
        self.model_name = model_name
        self._issues = issues
        lines = [f"{len(issues)} validation error(s) for {model_name}"]
        for issue in issues:
            loc_parts = issue["loc"]
            loc = ".".join(str(part) for part in loc_parts) if loc_parts else "__root__"
            lines.append(f"  {loc}: {issue['msg']} [type={issue['type']}]")
        super().__init__("\n".join(lines))

    def errors(self) -> list[dict[str, Any]]:
        return [dict(issue) for issue in self._issues]

    def to_json(self) -> str:
        return json.dumps(self.errors(), sort_keys=True)


def _sanitize_validation_error(model_name: str, exc: ValidationError) -> SettingsValidationError:
    """Strip raw input dicts, contexts, and untrusted root/secret parser messages."""
    sanitized_issues: list[dict[str, Any]] = []
    for raw in exc.errors(include_input=False, include_context=False, include_url=False):
        loc = list(raw.get("loc", ()))
        error_type = str(raw.get("type", "value_error"))
        msg = str(raw.get("msg", "Invalid configuration value."))
        is_secret_field = any(str(part) in _SECRET_FIELD_NAMES for part in loc)
        is_root_error = not loc
        is_vetted_rule_msg = msg.startswith("Value error, TP_") or msg == "Field required"
        if is_secret_field and not is_vetted_rule_msg:
            msg = "Invalid secret configuration value."
        elif is_root_error and not is_vetted_rule_msg:
            msg = "Invalid configuration value."
        sanitized_issues.append({"loc": loc, "type": error_type, "msg": msg})
    return SettingsValidationError(model_name=model_name, issues=tuple(sanitized_issues))


def _parse_string_sequence(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return ()
        if stripped.startswith("["):
            parsed = json.loads(stripped)
            if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
                raise ValueError("Expected a JSON list of strings.")
            return tuple(item.strip() for item in parsed if item.strip())
        return tuple(part.strip() for part in stripped.split(",") if part.strip())
    if isinstance(value, (list, tuple, set, frozenset)):
        items: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("Expected string items.")
            cleaned = item.strip()
            if cleaned:
                items.append(cleaned)
        return tuple(items)
    raise ValueError("Expected a string or sequence of strings.")


def _normalize_proxy_networks(value: Any) -> tuple[ProxyNetwork, ...]:
    """Normalize string and typed network inputs first so wildcard rules apply uniformly."""
    if value is None:
        return ()
    raw_items: Sequence[Any]
    if isinstance(value, (ipaddress.IPv4Network, ipaddress.IPv6Network)):
        raw_items = (value,)
    elif isinstance(value, str):
        raw_items = _parse_string_sequence(value)
    elif isinstance(value, (list, tuple, set, frozenset)):
        raw_items = tuple(value)
    else:
        raise ValueError("TP_TRUSTED_PROXY_CIDRS must be a CIDR string or sequence.")

    networks: list[ProxyNetwork] = []
    for item in raw_items:
        if isinstance(item, (ipaddress.IPv4Network, ipaddress.IPv6Network)):
            network: ProxyNetwork = item
        elif isinstance(item, str):
            cleaned = item.strip()
            if not cleaned:
                continue
            network = ipaddress.ip_network(cleaned, strict=False)
        else:
            raise ValueError("TP_TRUSTED_PROXY_CIDRS entries must be CIDR strings or networks.")
        if network.prefixlen == 0 or network in _PROXY_WILDCARD_NETWORKS:
            raise ValueError("TP_TRUSTED_PROXY_CIDRS must not include wildcard ranges.")
        networks.append(network)
    return tuple(networks)


def _validate_http_url(
    url: str,
    *,
    field_name: str,
    allow_local_http: bool,
    origin_only: bool = False,
) -> str:
    cleaned = url.strip()
    parse_failed = False
    scheme = ""
    hostname: str | None = None
    username: str | None = None
    password: str | None = None
    path = ""
    query = ""
    fragment = ""
    try:
        parsed = urlparse(cleaned)
        scheme = parsed.scheme
        hostname = parsed.hostname
        username = parsed.username
        password = parsed.password
        path = parsed.path
        query = parsed.query
        fragment = parsed.fragment
        _ = parsed.port
    except ValueError:
        parse_failed = True
    if parse_failed:
        # Raise outside except so urllib parser details cannot retain credentials in __context__.
        raise ValueError(f"{field_name} must be a valid HTTP(S) URL with a hostname.")
    if scheme not in {"http", "https"} or not hostname:
        raise ValueError(f"{field_name} must be a valid HTTP(S) URL with a hostname.")
    if username or password:
        raise ValueError(f"{field_name} must not embed credentials in the URL.")
    if scheme == "http":
        is_loopback = hostname.lower() in {"localhost", "127.0.0.1", "::1"}
        if not (allow_local_http and is_loopback):
            raise ValueError(f"{field_name} must use HTTPS.")
    if origin_only and (path not in {"", "/"} or query or fragment):
        raise ValueError(f"{field_name} entries must be origin URLs without path or query.")
    return cleaned.rstrip("/") if origin_only else cleaned


def _extract_postgres_dsn_username(secret_dsn: SecretStr, *, field_name: str) -> str | None:
    """Return the DSN username without exposing credentials if parsing fails."""
    raw = secret_dsn.get_secret_value().strip()
    parse_failed = False
    username: str | None = None
    try:
        parsed = urlparse(raw)
        username = parsed.username
    except ValueError:
        parse_failed = True
    if parse_failed:
        raise ValueError(f"{field_name} must be a valid PostgreSQL DSN.")
    return username


def _validate_postgres_dsn(secret_dsn: SecretStr, *, field_name: str) -> None:
    """Validate DSN after SecretStr wrapping and scrub parser errors before raising."""
    raw = secret_dsn.get_secret_value().strip()
    if not raw:
        raise ValueError(f"{field_name} must not be empty.")
    parse_failed = False
    scheme = ""
    hostname: str | None = None
    path = ""
    try:
        parsed = urlparse(raw)
        scheme = parsed.scheme
        hostname = parsed.hostname
        path = parsed.path
        _ = parsed.port
    except ValueError:
        parse_failed = True
    if parse_failed:
        # Raise outside except so urllib parser details cannot retain credentials in __context__.
        raise ValueError(f"{field_name} must be a valid PostgreSQL DSN.")
    if scheme != "postgresql+psycopg":
        raise ValueError(f"{field_name} must use the 'postgresql+psycopg' scheme.")
    if not hostname:
        raise ValueError(f"{field_name} must include a database host.")
    if not path or path == "/":
        raise ValueError(f"{field_name} must include a database name.")


def _resolve_dotenv_path(
    *,
    overrides: dict[str, Any],
    env_file: Path | str | None,
) -> Path | str | None:
    """Disable dotenv auto-loading outside local development."""
    raw_env = overrides.get("environment")
    if raw_env is None:
        raw_env = os.environ.get("TP_ENVIRONMENT")
    if raw_env is not None and str(raw_env).strip().lower() != Environment.LOCAL.value:
        return None
    return env_file


class _BaseTravelPartnerSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TP_",
        extra="ignore",
        case_sensitive=False,
        env_file_encoding="utf-8",
        hide_input_in_errors=True,
    )

    environment: Environment = Environment.LOCAL
    log_level: LogLevel = LogLevel.INFO

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        sanitized: SettingsValidationError | None = None
        try:
            super().__init__(*args, **kwargs)
        except ValidationError as exc:
            sanitized = _sanitize_validation_error(type(self).__name__, exc)
        if sanitized is not None:
            # Raise outside the except handler so Python does not retain raw inputs in __context__.
            raise sanitized

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value


class _RuntimeSharedSettings(_BaseTravelPartnerSettings):
    """Settings shared by API and worker processes; excludes migrator credentials."""

    metrics_enabled: bool = True
    log_file_path: Path | None = None
    log_file_max_bytes: int = Field(default=10_000_000, ge=1024)
    log_file_backup_count: int = Field(default=3, ge=1, le=20)

    database_enabled: bool = False
    database_url: SecretStr | None = None
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=0, ge=0)
    db_connect_timeout_seconds: float = Field(default=3.0, gt=0)
    ready_timeout_seconds: float = Field(default=2.0, gt=0)

    http_connect_timeout_seconds: float = Field(default=3.0, gt=0)
    http_read_timeout_seconds: float = Field(default=10.0, gt=0)

    storage_provider: StorageProvider = StorageProvider.LOCAL
    storage_local_root: Path = Path(".data/objects")
    storage_max_object_bytes: int = Field(default=10_000_000, gt=0)
    storage_signed_url_ttl_seconds: int = Field(default=60, ge=1, le=300)

    supabase_url: str | None = None
    supabase_storage_bucket: str | None = None
    supabase_storage_key: SecretStr | None = None

    s3_bucket: str | None = None
    s3_region: str | None = None
    s3_endpoint_url: str | None = None
    s3_addressing_style: S3AddressingStyle = S3AddressingStyle.AUTO
    s3_sse: S3ServerSideEncryption = S3ServerSideEncryption.AES256
    s3_kms_key_id: str | None = None

    @field_validator("database_url", "supabase_storage_key", mode="before")
    @classmethod
    def _blank_secret_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("log_file_path", mode="before")
    @classmethod
    def _blank_log_file_path_to_none(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip()
            return Path(cleaned) if cleaned else None
        return value

    @field_validator(
        "supabase_url",
        "supabase_storage_bucket",
        "s3_bucket",
        "s3_region",
        "s3_endpoint_url",
        "s3_kms_key_id",
        mode="before",
    )
    @classmethod
    def _blank_str_to_none(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value

    @model_validator(mode="after")
    def _validate_runtime_shared(self) -> _RuntimeSharedSettings:
        is_deployed = self.environment in {Environment.STAGING, Environment.PRODUCTION}

        if is_deployed and not self.database_enabled:
            raise ValueError("TP_DATABASE_ENABLED must be true in staging and production.")
        if self.database_enabled:
            if self.database_url is None:
                raise ValueError("TP_DATABASE_URL is required when TP_DATABASE_ENABLED is true.")
            _validate_postgres_dsn(self.database_url, field_name="TP_DATABASE_URL")
        elif self.database_url is not None:
            _validate_postgres_dsn(self.database_url, field_name="TP_DATABASE_URL")

        if is_deployed and self.storage_provider == StorageProvider.LOCAL:
            raise ValueError(
                "TP_STORAGE_PROVIDER cannot be 'local' in staging or production; "
                "select 'supabase' or 's3'."
            )

        if self.log_file_path is not None:
            # Resolve without creating parent directories so config loading stays pure.
            self.log_file_path = self.log_file_path.expanduser().resolve()

        if self.storage_provider == StorageProvider.LOCAL:
            # Resolve without creating directories so config load and OpenAPI export stay pure.
            self.storage_local_root = self.storage_local_root.expanduser().resolve()
        elif self.storage_provider == StorageProvider.SUPABASE:
            if self.supabase_url is None:
                raise ValueError("TP_SUPABASE_URL is required when TP_STORAGE_PROVIDER=supabase.")
            self.supabase_url = _validate_http_url(
                self.supabase_url,
                field_name="TP_SUPABASE_URL",
                allow_local_http=False,
            )
            if self.supabase_storage_bucket is None:
                raise ValueError(
                    "TP_SUPABASE_STORAGE_BUCKET is required when TP_STORAGE_PROVIDER=supabase."
                )
            if self.supabase_storage_key is None or not (
                self.supabase_storage_key.get_secret_value().strip()
            ):
                raise ValueError(
                    "TP_SUPABASE_STORAGE_KEY is required when TP_STORAGE_PROVIDER=supabase."
                )
        elif self.storage_provider == StorageProvider.S3:
            if self.s3_bucket is None:
                raise ValueError("TP_S3_BUCKET is required when TP_STORAGE_PROVIDER=s3.")
            if self.s3_region is None:
                raise ValueError("TP_S3_REGION is required when TP_STORAGE_PROVIDER=s3.")
            if self.s3_endpoint_url is not None:
                self.s3_endpoint_url = _validate_http_url(
                    self.s3_endpoint_url,
                    field_name="TP_S3_ENDPOINT_URL",
                    allow_local_http=not is_deployed,
                )
            if self.s3_sse == S3ServerSideEncryption.AWS_KMS and self.s3_kms_key_id is None:
                raise ValueError("TP_S3_KMS_KEY_ID is required when TP_S3_SSE=aws:kms.")

        return self


class AppSettings(_RuntimeSharedSettings):
    """Typed configuration contract for the FastAPI HTTP process."""

    debug: bool = False
    http_host: str = Field(default="127.0.0.1", min_length=1)
    http_port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: Annotated[tuple[str, ...], NoDecode] = ()
    trusted_hosts: Annotated[tuple[str, ...], NoDecode] = LOCAL_DEFAULT_TRUSTED_HOSTS
    trusted_proxy_cidrs: Annotated[tuple[ProxyNetwork, ...], NoDecode] = ()

    auth_enabled: bool = False
    auth_issuer: str | None = None
    auth_audience: Annotated[tuple[str, ...], NoDecode] = ()
    auth_jwks_url: str | None = None
    auth_algorithms: Annotated[tuple[AuthAlgorithm, ...], NoDecode] = (
        AuthAlgorithm.ES256,
        AuthAlgorithm.RS256,
    )
    auth_session_id_claims: Annotated[tuple[str, ...], NoDecode] = ("session_id", "sid")
    auth_jwks_ttl_seconds: int = Field(default=300, ge=1)
    auth_jwks_refresh_cooldown_seconds: int = Field(default=30, ge=1)
    auth_clock_skew_seconds: int = Field(default=30, ge=0, le=60)

    map_provider: MapProvider = MapProvider.NONE
    routing_provider: RoutingProvider = RoutingProvider.NONE
    geoapify_api_key: SecretStr | None = None
    ors_api_key: SecretStr | None = None
    booking_ref_encryption_key: SecretStr | None = None
    map_provider_timeout_seconds: float = Field(default=4.0, gt=0, le=30.0)
    map_provider_daily_quota_limit: int = Field(default=3000, ge=1)
    map_provider_rate_limit_max_requests: int = Field(default=30, ge=1)
    map_provider_rate_limit_window_seconds: int = Field(default=60, ge=1)
    map_nominatim_user_agent: str = Field(
        default="TravelPartner/0.1 (local-dev; contact@travelpartner.invalid)",
        min_length=1,
        max_length=200,
    )

    @classmethod
    def for_openapi_export(cls) -> AppSettings:
        """Build local AppSettings completely isolated from process environment and dotenv."""
        return _EnvIsolatedAppSettings(
            environment=Environment.LOCAL,
            log_level=LogLevel.WARNING,
        )

    @field_validator("http_host", mode="before")
    @classmethod
    def _strip_host(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("auth_issuer", "auth_jwks_url", mode="before")
    @classmethod
    def _blank_auth_url_to_none(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value

    @field_validator("geoapify_api_key", "ors_api_key", "booking_ref_encryption_key", mode="before")
    @classmethod
    def _blank_map_secret_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("booking_ref_encryption_key", mode="after")
    @classmethod
    def _validate_booking_ref_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        from travel_partner.platform.crypto import parse_booking_ref_key_bytes

        parse_booking_ref_key_bytes(value.get_secret_value())
        return value

    @field_validator("map_nominatim_user_agent", mode="before")
    @classmethod
    def _strip_nominatim_ua(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator(
        "cors_origins",
        "trusted_hosts",
        "auth_audience",
        "auth_session_id_claims",
        mode="before",
    )
    @classmethod
    def _parse_str_tuple_fields(cls, value: Any) -> tuple[str, ...]:
        return _parse_string_sequence(value)

    @field_validator("auth_algorithms", mode="before")
    @classmethod
    def _parse_auth_algorithms(cls, value: Any) -> tuple[AuthAlgorithm, ...]:
        if isinstance(value, (list, tuple, set, frozenset)) and all(
            isinstance(item, AuthAlgorithm) for item in value
        ):
            return tuple(value)
        raw_items = _parse_string_sequence(value)
        return tuple(AuthAlgorithm(item) for item in raw_items)

    @field_validator("trusted_proxy_cidrs", mode="before")
    @classmethod
    def _parse_proxy_cidrs(cls, value: Any) -> tuple[ProxyNetwork, ...]:
        return _normalize_proxy_networks(value)

    @model_validator(mode="after")
    def _validate_app_contract(self) -> AppSettings:
        is_deployed = self.environment in {Environment.STAGING, Environment.PRODUCTION}

        if is_deployed and self.debug:
            raise ValueError("TP_DEBUG must be false in staging and production.")

        normalized_origins: list[str] = []
        for origin in self.cors_origins:
            if "*" in origin:
                raise ValueError("TP_CORS_ORIGINS must not contain wildcards.")
            normalized_origins.append(
                _validate_http_url(
                    origin,
                    field_name="TP_CORS_ORIGINS",
                    allow_local_http=not is_deployed,
                    origin_only=True,
                )
            )
        self.cors_origins = tuple(normalized_origins)

        if not self.trusted_hosts:
            raise ValueError("TP_TRUSTED_HOSTS must contain at least one host.")
        for host in self.trusted_hosts:
            if "*" in host:
                raise ValueError("TP_TRUSTED_HOSTS must not contain wildcards.")
            if is_deployed and host.lower() in {"testserver", "host.docker.internal"}:
                raise ValueError(
                    f"TP_TRUSTED_HOSTS must not include '{host.lower()}' outside local."
                )
        if is_deployed and all(
            host.lower() in _LOCAL_LOOPBACK_HOSTS for host in self.trusted_hosts
        ):
            raise ValueError(
                "TP_TRUSTED_HOSTS must configure explicit deployment hostnames "
                "in staging and production."
            )

        if not self.auth_algorithms:
            raise ValueError("TP_AUTH_ALGORITHMS must not be empty.")
        if not self.auth_session_id_claims:
            raise ValueError("TP_AUTH_SESSION_ID_CLAIMS must not be empty.")
        for claim_name in self.auth_session_id_claims:
            if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in claim_name):
                raise ValueError(
                    "TP_AUTH_SESSION_ID_CLAIMS entries must not contain whitespace or "
                    "control characters."
                )

        if is_deployed and not self.auth_enabled:
            raise ValueError("TP_AUTH_ENABLED must be true in staging and production.")

        if self.auth_enabled:
            if self.auth_issuer is None:
                raise ValueError("TP_AUTH_ISSUER is required when TP_AUTH_ENABLED is true.")
            self.auth_issuer = _validate_http_url(
                self.auth_issuer,
                field_name="TP_AUTH_ISSUER",
                allow_local_http=not is_deployed,
            )
            if not self.auth_audience:
                raise ValueError("TP_AUTH_AUDIENCE is required when TP_AUTH_ENABLED is true.")
            if self.auth_jwks_url is None:
                raise ValueError("TP_AUTH_JWKS_URL is required when TP_AUTH_ENABLED is true.")
            self.auth_jwks_url = _validate_http_url(
                self.auth_jwks_url,
                field_name="TP_AUTH_JWKS_URL",
                allow_local_http=not is_deployed,
            )

        if is_deployed and self.map_provider in {MapProvider.PHOTON, MapProvider.NOMINATIM}:
            raise ValueError(
                "TP_MAP_PROVIDER cannot be 'photon' or 'nominatim' in staging or production; "
                "select 'geoapify' or 'none'."
            )
        if (
            self.map_provider == MapProvider.GEOAPIFY
            or self.routing_provider == RoutingProvider.GEOAPIFY
        ) and (
            self.geoapify_api_key is None or not self.geoapify_api_key.get_secret_value().strip()
        ):
            raise ValueError(
                "TP_GEOAPIFY_API_KEY is required when TP_MAP_PROVIDER=geoapify "
                "or TP_ROUTING_PROVIDER=geoapify."
            )
        if self.routing_provider == RoutingProvider.ORS and (
            self.ors_api_key is None or not self.ors_api_key.get_secret_value().strip()
        ):
            raise ValueError("TP_ORS_API_KEY is required when TP_ROUTING_PROVIDER=ors.")

        if self.database_url is not None:
            api_db_user = _extract_postgres_dsn_username(
                self.database_url,
                field_name="TP_DATABASE_URL",
            )
            if api_db_user is not None and api_db_user in _FORBIDDEN_API_DB_ROLES:
                raise ValueError(
                    "TP_DATABASE_URL for API must not authenticate as tp_worker, "
                    "tp_migrator, or postgres."
                )

        return self

    def redacted_summary(self) -> dict[str, Any]:
        """Return an allowlisted diagnostic view that never exposes secret values."""
        return {
            "environment": self.environment.value,
            "debug": self.debug,
            "http_host": self.http_host,
            "http_port": self.http_port,
            "log_level": self.log_level.value,
            "log_file_configured": self.log_file_path is not None,
            "metrics_enabled": self.metrics_enabled,
            "database_enabled": self.database_enabled,
            "database_url_configured": self.database_url is not None,
            "auth_enabled": self.auth_enabled,
            "auth_algorithms": [alg.value for alg in self.auth_algorithms],
            "auth_session_id_claims": list(self.auth_session_id_claims),
            "storage_provider": self.storage_provider.value,
            "supabase_storage_key_configured": self.supabase_storage_key is not None,
            "s3_sse": self.s3_sse.value if self.storage_provider == StorageProvider.S3 else None,
            "map_provider": self.map_provider.value,
            "routing_provider": self.routing_provider.value,
            "geoapify_api_key_configured": self.geoapify_api_key is not None,
            "ors_api_key_configured": self.ors_api_key is not None,
            "booking_ref_encryption_key_configured": self.booking_ref_encryption_key is not None,
        }


class _EnvIsolatedAppSettings(AppSettings):
    """AppSettings variant restricted strictly to init kwargs for deterministic OpenAPI export."""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        _ = (settings_cls, env_settings, dotenv_settings, file_secret_settings)
        return (init_settings,)


_CANONICAL_WORKER_SCHEDULES: tuple[str, ...] = (
    "trip.lifecycle.catchup_sweep",
    "sync.changes.compact",
    "temporal.tzdb_upgrade_audit",
    "retention.purge_expired_operational_records",
)


class WorkerSettings(_RuntimeSharedSettings):
    """Typed configuration contract for the background worker process."""

    worker_db_role: str = Field(default="tp_worker", min_length=1, max_length=63)
    worker_poll_seconds: float = Field(default=2.0, gt=0)
    worker_batch_size: int = Field(default=10, ge=1)
    worker_lease_seconds: int = Field(default=60, ge=1)
    worker_max_attempts: int = Field(default=8, ge=1)
    worker_backoff_base_seconds: float = Field(default=2.0, gt=0)
    worker_backoff_max_seconds: float = Field(default=300.0, gt=0)
    worker_metrics_host: str = Field(default="127.0.0.1", min_length=1)
    worker_metrics_port: int | None = Field(default=None, ge=1, le=65535)
    worker_operator_allowlist: Annotated[tuple[str, ...], NoDecode] = ()
    worker_operator_identity: str | None = Field(default=None, max_length=64)
    worker_enabled_schedules: Annotated[tuple[str, ...], NoDecode] = _CANONICAL_WORKER_SCHEDULES
    worker_sync_retention_days: int = Field(default=30, ge=1, le=3650)
    worker_queue_retention_days: int = Field(default=30, ge=1, le=3650)
    worker_catchup_page_limit: int = Field(default=100, ge=1, le=500)
    worker_catchup_max_pages: int = Field(default=10, ge=1, le=100)
    worker_tzdb_page_limit: int = Field(default=50, ge=1, le=200)
    worker_tzdb_max_pages: int = Field(default=10, ge=1, le=100)
    worker_purge_batch_limit: int = Field(default=500, ge=1, le=1000)
    worker_purge_max_batches: int = Field(default=20, ge=1, le=100)
    worker_tzdb_version_override: str | None = Field(default=None, max_length=64)

    @field_validator("worker_db_role", mode="before")
    @classmethod
    def _strip_worker_db_role(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("worker_operator_allowlist", mode="before")
    @classmethod
    def _parse_worker_operator_allowlist(cls, value: Any) -> tuple[str, ...]:
        if value is None or (isinstance(value, str) and not value.strip()):
            return ()
        return _parse_string_sequence(value)

    @field_validator("worker_enabled_schedules", mode="before")
    @classmethod
    def _parse_worker_enabled_schedules(cls, value: Any) -> tuple[str, ...]:
        if value is None:
            return ()
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped or stripped.lower() == "none":
                return ()
            return _parse_string_sequence(stripped)
        return _parse_string_sequence(value)

    @field_validator("worker_tzdb_version_override", mode="before")
    @classmethod
    def _blank_tzdb_override_to_none(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value

    @field_validator("worker_operator_identity", mode="before")
    @classmethod
    def _blank_worker_operator_identity_to_none(cls, value: Any) -> Any:
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value

    @field_validator("worker_metrics_host", mode="before")
    @classmethod
    def _strip_worker_metrics_host(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("worker_metrics_port", mode="before")
    @classmethod
    def _blank_worker_metrics_port_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _validate_worker_backoff(self) -> WorkerSettings:
        if (
            not _PG_ROLE_IDENTIFIER_RE.fullmatch(self.worker_db_role)
            or self.worker_db_role in _FORBIDDEN_WORKER_DB_ROLES
        ):
            raise ValueError(
                "TP_WORKER_DB_ROLE must be a dedicated worker PostgreSQL role name "
                "(not tp_app, tp_migrator, or postgres)."
            )
        if self.database_url is not None:
            worker_db_user = _extract_postgres_dsn_username(
                self.database_url,
                field_name="TP_DATABASE_URL",
            )
            if (
                worker_db_user is None
                or worker_db_user in _FORBIDDEN_WORKER_DB_ROLES
                or worker_db_user != self.worker_db_role
            ):
                raise ValueError(
                    "TP_DATABASE_URL for worker must authenticate as the configured dedicated "
                    "worker role, not tp_app, tp_migrator, or postgres."
                )
        if self.worker_backoff_max_seconds < self.worker_backoff_base_seconds:
            raise ValueError(
                "TP_WORKER_BACKOFF_MAX_SECONDS must be greater than or equal to "
                "TP_WORKER_BACKOFF_BASE_SECONDS."
            )
        for op_id in self.worker_operator_allowlist:
            if not _OPERATOR_IDENTITY_RE.fullmatch(op_id):
                raise ValueError(
                    "TP_WORKER_OPERATOR_ALLOWLIST entries must match "
                    "'^[a-z0-9][a-z0-9._:-]{1,63}$'."
                )
        if self.worker_operator_identity is not None and not _OPERATOR_IDENTITY_RE.fullmatch(
            self.worker_operator_identity
        ):
            raise ValueError(
                "TP_WORKER_OPERATOR_IDENTITY must match '^[a-z0-9][a-z0-9._:-]{1,63}$'."
            )
        unknown_schedules = sorted(
            set(self.worker_enabled_schedules) - set(_CANONICAL_WORKER_SCHEDULES)
        )
        if unknown_schedules:
            raise ValueError(
                "TP_WORKER_ENABLED_SCHEDULES contains unknown schedule key(s): "
                f"{', '.join(unknown_schedules)}."
            )
        return self

    def redacted_summary(self) -> dict[str, Any]:
        """Return an allowlisted diagnostic view for worker startup logs without secrets."""
        return {
            "environment": self.environment.value,
            "log_level": self.log_level.value,
            "log_file_configured": self.log_file_path is not None,
            "metrics_enabled": self.metrics_enabled,
            "worker_metrics_host": self.worker_metrics_host,
            "worker_metrics_port": self.worker_metrics_port,
            "database_enabled": self.database_enabled,
            "database_url_configured": self.database_url is not None,
            "worker_db_role": self.worker_db_role,
            "worker_operator_allowlist_count": len(self.worker_operator_allowlist),
            "worker_operator_identity_configured": self.worker_operator_identity is not None,
            "worker_enabled_schedules": list(self.worker_enabled_schedules),
            "worker_sync_retention_days": self.worker_sync_retention_days,
            "worker_queue_retention_days": self.worker_queue_retention_days,
            "worker_poll_seconds": self.worker_poll_seconds,
            "worker_batch_size": self.worker_batch_size,
            "worker_lease_seconds": self.worker_lease_seconds,
            "worker_max_attempts": self.worker_max_attempts,
            "worker_backoff_base_seconds": self.worker_backoff_base_seconds,
            "worker_backoff_max_seconds": self.worker_backoff_max_seconds,
            "storage_provider": self.storage_provider.value,
        }


class MigratorSettings(_BaseTravelPartnerSettings):
    """Isolated settings for migration CLI; does not require API, auth, or storage secrets."""

    db_migrator_url: SecretStr
    db_connect_timeout_seconds: float = Field(default=3.0, gt=0)

    @model_validator(mode="after")
    def _validate_migrator_dsn(self) -> MigratorSettings:
        _validate_postgres_dsn(self.db_migrator_url, field_name="TP_DB_MIGRATOR_URL")
        return self


def load_app_settings(
    *,
    env_file: Path | str | None = ".env",
    **overrides: Any,
) -> AppSettings:
    """Load AppSettings honoring override > process env > local-only dotenv > defaults."""
    effective_env_file = _resolve_dotenv_path(overrides=overrides, env_file=env_file)
    settings = AppSettings(_env_file=effective_env_file, **overrides)
    if effective_env_file is not None and settings.environment != Environment.LOCAL:
        raise SettingsValidationError(
            model_name="AppSettings",
            issues=(
                {
                    "loc": ["environment"],
                    "type": "value_error",
                    "msg": (
                        "Dotenv files are permitted only in local development; set TP_ENVIRONMENT "
                        "via process environment in staging and production."
                    ),
                },
            ),
        )
    return settings


def load_worker_settings(
    *,
    env_file: Path | str | None = ".env",
    **overrides: Any,
) -> WorkerSettings:
    """Load WorkerSettings honoring override > process env > local-only dotenv > defaults."""
    effective_env_file = _resolve_dotenv_path(overrides=overrides, env_file=env_file)
    settings = WorkerSettings(_env_file=effective_env_file, **overrides)
    if effective_env_file is not None and settings.environment != Environment.LOCAL:
        raise SettingsValidationError(
            model_name="WorkerSettings",
            issues=(
                {
                    "loc": ["environment"],
                    "type": "value_error",
                    "msg": (
                        "Dotenv files are permitted only in local development; set TP_ENVIRONMENT "
                        "via process environment in staging and production."
                    ),
                },
            ),
        )
    return settings


def load_migrator_settings(
    *,
    env_file: Path | str | None = ".env",
    **overrides: Any,
) -> MigratorSettings:
    """Load MigratorSettings with migrator credentials only."""
    effective_env_file = _resolve_dotenv_path(overrides=overrides, env_file=env_file)
    settings = MigratorSettings(_env_file=effective_env_file, **overrides)
    if effective_env_file is not None and settings.environment != Environment.LOCAL:
        raise SettingsValidationError(
            model_name="MigratorSettings",
            issues=(
                {
                    "loc": ["environment"],
                    "type": "value_error",
                    "msg": (
                        "Dotenv files are permitted only in local development; set TP_ENVIRONMENT "
                        "via process environment in staging and production."
                    ),
                },
            ),
        )
    return settings
