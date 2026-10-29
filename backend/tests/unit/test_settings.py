from __future__ import annotations

import ipaddress
import json
import os
import traceback
from pathlib import Path
from typing import Any

import pytest

from travel_partner.bootstrap.config import (
    AppSettings,
    AuthAlgorithm,
    Environment,
    LogLevel,
    S3AddressingStyle,
    S3ServerSideEncryption,
    SettingsValidationError,
    StorageProvider,
    load_app_settings,
    load_migrator_settings,
    load_worker_settings,
)


def _valid_production_overrides(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "environment": Environment.PRODUCTION,
        "debug": False,
        "trusted_hosts": ("api.travelpartner.example",),
        "cors_origins": ("https://app.travelpartner.example",),
        "trusted_proxy_cidrs": ("10.0.0.0/8",),
        "database_enabled": True,
        "database_url": "postgresql+psycopg://app_user:prod-db-secret@db.internal:5432/travel",
        "auth_enabled": True,
        "auth_issuer": "https://auth.travelpartner.example",
        "auth_audience": ("travel-partner-api",),
        "auth_jwks_url": "https://auth.travelpartner.example/.well-known/jwks.json",
        "auth_algorithms": (AuthAlgorithm.ES256,),
        "storage_provider": StorageProvider.SUPABASE,
        "supabase_url": "https://project.supabase.co",
        "supabase_storage_bucket": "vault-private",
        "supabase_storage_key": "supabase-server-secret-token",
    }
    base.update(extra)
    return base


@pytest.fixture(autouse=True)
def _clean_tp_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("TP_"):
            monkeypatch.delenv(key, raising=False)


def test_local_defaults_require_no_cloud_or_database_credentials(tmp_path: Path) -> None:
    nonexistent_root = tmp_path / "objects-should-not-be-created"
    settings = load_app_settings(env_file=None, storage_local_root=nonexistent_root)

    assert settings.environment == Environment.LOCAL
    assert settings.debug is False
    assert settings.http_host == "127.0.0.1"
    assert settings.http_port == 8000
    assert settings.database_enabled is False
    assert settings.database_url is None
    assert settings.auth_enabled is False
    assert settings.storage_provider == StorageProvider.LOCAL
    assert settings.storage_local_root == nonexistent_root.resolve()
    assert not nonexistent_root.exists()
    assert settings.storage_max_object_bytes == 10_000_000
    assert settings.storage_signed_url_ttl_seconds == 60
    assert settings.auth_algorithms == (AuthAlgorithm.ES256, AuthAlgorithm.RS256)
    assert settings.trusted_hosts == (
        "localhost",
        "127.0.0.1",
        "testserver",
        "host.docker.internal",
    )
    assert settings.log_file_path is None


def test_env_precedence_overrides_over_process_env_over_local_dotenv_over_defaults(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dotenv_path = tmp_path / ".env"
    dotenv_path.write_text(
        "\n".join(
            [
                "TP_HTTP_PORT=8100",
                "TP_LOG_LEVEL=WARNING",
                "TP_TRUSTED_HOSTS=dotenv.local,127.0.0.1",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("TP_HTTP_PORT", "8200")

    settings = load_app_settings(env_file=dotenv_path, log_level=LogLevel.DEBUG)

    assert settings.log_level == LogLevel.DEBUG  # explicit override wins over dotenv
    assert settings.http_port == 8200  # process env wins over dotenv
    assert settings.trusted_hosts == ("dotenv.local", "127.0.0.1")  # dotenv wins over default


def test_production_and_staging_never_auto_load_dotenv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dotenv_path = tmp_path / ".env"
    dotenv_path.write_text(
        "\n".join(
            [
                "TP_DATABASE_ENABLED=true",
                "TP_DATABASE_URL=postgresql+psycopg://app:dotenv-secret@db.internal:5432/travel",
                "TP_AUTH_ENABLED=true",
                "TP_AUTH_ISSUER=https://auth.example.com",
                "TP_AUTH_AUDIENCE=travel-partner",
                "TP_AUTH_JWKS_URL=https://auth.example.com/.well-known/jwks.json",
                "TP_TRUSTED_HOSTS=api.example.com",
                "TP_STORAGE_PROVIDER=s3",
                "TP_S3_BUCKET=bucket",
                "TP_S3_REGION=ap-southeast-1",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("TP_ENVIRONMENT", "production")

    with pytest.raises(SettingsValidationError):
        load_app_settings(env_file=dotenv_path)

    # Also reject a dotenv file attempting to switch the environment to staging/production.
    monkeypatch.delenv("TP_ENVIRONMENT")
    dotenv_path.write_text("TP_ENVIRONMENT=staging\n", encoding="utf-8")
    with pytest.raises(SettingsValidationError):
        load_app_settings(env_file=dotenv_path)


def test_valid_production_settings_supabase_and_s3() -> None:
    supabase_settings = load_app_settings(env_file=None, **_valid_production_overrides())
    assert supabase_settings.environment == Environment.PRODUCTION
    assert supabase_settings.storage_provider == StorageProvider.SUPABASE
    assert supabase_settings.trusted_proxy_cidrs == (ipaddress.IPv4Network("10.0.0.0/8"),)

    s3_overrides = _valid_production_overrides(
        storage_provider=StorageProvider.S3,
        supabase_url=None,
        supabase_storage_bucket=None,
        supabase_storage_key=None,
        s3_bucket="travel-partner-vault-prod",
        s3_region="ap-southeast-1",
        s3_addressing_style=S3AddressingStyle.VIRTUAL,
        s3_sse=S3ServerSideEncryption.AWS_KMS,
        s3_kms_key_id="arn:aws:kms:ap-southeast-1:123456789012:key/test-key",
    )
    s3_settings = load_app_settings(env_file=None, **s3_overrides)
    assert s3_settings.storage_provider == StorageProvider.S3
    assert s3_settings.s3_sse == S3ServerSideEncryption.AWS_KMS


@pytest.mark.parametrize(
    ("bad_override", "expected_fragment"),
    [
        ({"debug": True}, "TP_DEBUG"),
        ({"database_enabled": False}, "TP_DATABASE_ENABLED"),
        ({"database_url": None}, "TP_DATABASE_URL"),
        ({"auth_enabled": False}, "TP_AUTH_ENABLED"),
        ({"auth_issuer": None}, "TP_AUTH_ISSUER"),
        ({"auth_issuer": "http://localhost:9000"}, "HTTPS"),
        ({"auth_audience": ()}, "TP_AUTH_AUDIENCE"),
        ({"auth_jwks_url": None}, "TP_AUTH_JWKS_URL"),
        ({"auth_algorithms": ()}, "TP_AUTH_ALGORITHMS"),
        ({"trusted_hosts": ("localhost", "127.0.0.1")}, "TP_TRUSTED_HOSTS"),
        ({"trusted_hosts": ("*",)}, "wildcards"),
        ({"trusted_hosts": ("api.example.com", "testserver")}, "testserver"),
        ({"trusted_hosts": ("api.example.com", "host.docker.internal")}, "host.docker.internal"),
        ({"cors_origins": ("*",)}, "wildcards"),
        ({"cors_origins": ("http://app.travelpartner.example",)}, "HTTPS"),
        ({"trusted_proxy_cidrs": ("0.0.0.0/0",)}, "wildcard"),
        ({"trusted_proxy_cidrs": ("::/0",)}, "wildcard"),
        ({"trusted_proxy_cidrs": (ipaddress.IPv4Network("0.0.0.0/0"),)}, "wildcard"),
        ({"trusted_proxy_cidrs": (ipaddress.IPv6Network("::/0"),)}, "wildcard"),
        ({"trusted_proxy_cidrs": ipaddress.IPv4Network("0.0.0.0/0")}, "wildcard"),
        (
            {"trusted_proxy_cidrs": ("10.0.0.0/8", ipaddress.IPv4Network("0.0.0.0/0"))},
            "wildcard",
        ),
        ({"storage_provider": StorageProvider.LOCAL}, "TP_STORAGE_PROVIDER"),
        ({"supabase_storage_bucket": None}, "TP_SUPABASE_STORAGE_BUCKET"),
        ({"supabase_storage_key": None}, "TP_SUPABASE_STORAGE_KEY"),
    ],
)
def test_production_validation_rejects_unsafe_or_incomplete_overrides(
    bad_override: dict[str, Any],
    expected_fragment: str,
) -> None:
    overrides = _valid_production_overrides(**bad_override)
    with pytest.raises(SettingsValidationError, match=expected_fragment):
        AppSettings(_env_file=None, **overrides)


def test_s3_validation_rules() -> None:
    with pytest.raises(SettingsValidationError, match="TP_S3_BUCKET"):
        load_app_settings(env_file=None, storage_provider=StorageProvider.S3, s3_region="us-east-1")

    with pytest.raises(SettingsValidationError, match="TP_S3_KMS_KEY_ID"):
        load_app_settings(
            env_file=None,
            storage_provider=StorageProvider.S3,
            s3_bucket="dev-bucket",
            s3_region="ap-southeast-1",
            s3_sse=S3ServerSideEncryption.AWS_KMS,
        )

    # Local S3-compatible emulator may use loopback HTTP; production must use HTTPS.
    local_emulator = load_app_settings(
        env_file=None,
        storage_provider=StorageProvider.S3,
        s3_bucket="dev-bucket",
        s3_region="us-east-1",
        s3_endpoint_url="http://127.0.0.1:9000",
        s3_addressing_style=S3AddressingStyle.PATH,
    )
    assert local_emulator.s3_endpoint_url == "http://127.0.0.1:9000"

    prod_s3_http = _valid_production_overrides(
        storage_provider=StorageProvider.S3,
        supabase_url=None,
        supabase_storage_bucket=None,
        supabase_storage_key=None,
        s3_bucket="prod-bucket",
        s3_region="ap-southeast-1",
        s3_endpoint_url="http://127.0.0.1:9000",
    )
    with pytest.raises(SettingsValidationError, match="HTTPS"):
        load_app_settings(env_file=None, **prod_s3_http)


def test_auth_algorithm_rejects_none_and_symmetric_algorithms() -> None:
    for forbidden in ("none", "HS256", "HS512"):
        with pytest.raises(SettingsValidationError):
            load_app_settings(env_file=None, auth_algorithms=forbidden)


def _assert_error_never_leaks(exc: SettingsValidationError, *secrets: str) -> None:
    assert exc.__cause__ is None
    assert exc.__context__ is None
    views = [
        str(exc),
        repr(exc),
        json.dumps(exc.errors()),
        exc.to_json(),
        "".join(traceback.format_exception(exc)),
    ]
    for view in views:
        for secret in secrets:
            assert secret not in view


def test_secrets_are_redacted_in_repr_str_dumps_summary_and_validation_errors() -> None:
    db_secret = "s3cr3t"
    supa_secret = "k3y"
    settings = load_app_settings(
        env_file=None,
        **_valid_production_overrides(
            database_url=f"postgresql+psycopg://app_role:{db_secret}@db.internal:5432/travel",
            supabase_storage_key=supa_secret,
        ),
    )

    serialized_views = [
        repr(settings),
        str(settings),
        json.dumps(settings.model_dump(mode="json")),
        settings.model_dump_json(),
        json.dumps(settings.redacted_summary()),
    ]
    for view in serialized_views:
        assert db_secret not in view
        assert supa_secret not in view

    # Short credentials in an invalid DSN must never leak in str, errors(), JSON, or tracebacks.
    with pytest.raises(SettingsValidationError) as dsn_exc:
        load_app_settings(
            env_file=None,
            database_enabled=True,
            database_url=f"mysql://u:{db_secret}@h/db",
        )
    _assert_error_never_leaks(dsn_exc.value, db_secret)

    # Unrelated validation failure when valid secrets are present must never leak credentials.
    with pytest.raises(SettingsValidationError) as unrelated_exc:
        load_app_settings(
            env_file=None,
            **_valid_production_overrides(
                debug=True,
                database_url=f"postgresql+psycopg://u:{db_secret}@h/db",
                supabase_storage_key=supa_secret,
            ),
        )
    _assert_error_never_leaks(unrelated_exc.value, db_secret, supa_secret)

    # Field-level failure on an unrelated field with short secrets supplied must also stay clean.
    with pytest.raises(SettingsValidationError) as field_exc:
        AppSettings(
            _env_file=None,
            http_port="not-a-port",
            database_url=f"postgresql+psycopg://u:{db_secret}@h/db",
            supabase_storage_key=supa_secret,
        )
    _assert_error_never_leaks(field_exc.value, db_secret, supa_secret)

    # Migrator invalid DSN must also redact short credentials across every error view.
    with pytest.raises(SettingsValidationError) as mig_exc:
        load_migrator_settings(env_file=None, db_migrator_url=f"mysql://m:{db_secret}@h/db")
    _assert_error_never_leaks(mig_exc.value, db_secret)


@pytest.mark.parametrize(
    "bad_dsn",
    [
        "postgresql+psycopg://u:DEMO_PASS\uff20@h/db",
        "postgresql+psycopg://u:DEMO_PASS@h:badport/db",
        "postgresql+psycopg://u:DEMO_PASS@[::1/db",
    ],
)
def test_dsn_parser_failures_never_leak_credentials(bad_dsn: str) -> None:
    with pytest.raises(SettingsValidationError, match="TP_DATABASE_URL") as app_exc:
        load_app_settings(env_file=None, database_enabled=True, database_url=bad_dsn)
    _assert_error_never_leaks(app_exc.value, "DEMO_PASS")

    with pytest.raises(SettingsValidationError, match="TP_DB_MIGRATOR_URL") as mig_exc:
        load_migrator_settings(env_file=None, db_migrator_url=bad_dsn)
    _assert_error_never_leaks(mig_exc.value, "DEMO_PASS")


def test_url_parser_failures_never_leak_embedded_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "DEMO_PASS"
    supa_secret = "k3y"
    bad_issuer = f"https://u:{secret}\uff20@h/issuer"
    bad_supa_url = f"https://u:{secret}\uff20@h"

    with pytest.raises(SettingsValidationError, match="TP_AUTH_ISSUER") as issuer_exc:
        load_app_settings(
            env_file=None,
            auth_enabled=True,
            auth_issuer=bad_issuer,
            auth_audience=("travel-partner",),
            auth_jwks_url="https://auth.example.com/.well-known/jwks.json",
        )
    _assert_error_never_leaks(issuer_exc.value, secret)

    monkeypatch.setenv("TP_SUPABASE_STORAGE_KEY", supa_secret)
    with pytest.raises(SettingsValidationError, match="TP_SUPABASE_URL") as supa_exc:
        load_app_settings(
            env_file=None,
            storage_provider=StorageProvider.SUPABASE,
            supabase_url=bad_supa_url,
            supabase_storage_bucket="vault",
        )
    _assert_error_never_leaks(supa_exc.value, secret, supa_secret)


def test_migrator_and_api_settings_are_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    migrator_secret = "migrator-only-secret-000"
    monkeypatch.setenv(
        "TP_DB_MIGRATOR_URL",
        f"postgresql+psycopg://migrator_role:{migrator_secret}@db.internal:5432/travel",
    )

    app_settings = load_app_settings(env_file=None)
    assert not hasattr(app_settings, "db_migrator_url")
    assert migrator_secret not in repr(app_settings)

    migrator_settings = load_migrator_settings(env_file=None)
    assert migrator_settings.db_migrator_url.get_secret_value().startswith("postgresql+psycopg://")
    assert migrator_secret not in repr(migrator_settings)


def test_worker_settings_backoff_bounds() -> None:
    worker = load_worker_settings(env_file=None)
    assert worker.worker_poll_seconds == 2.0
    assert worker.worker_batch_size == 10
    assert worker.worker_lease_seconds == 60
    assert worker.worker_max_attempts == 8

    with pytest.raises(SettingsValidationError, match="TP_WORKER_BACKOFF_MAX_SECONDS"):
        load_worker_settings(
            env_file=None,
            worker_backoff_base_seconds=30,
            worker_backoff_max_seconds=10,
        )


def test_for_openapi_export_ignores_all_ambient_environment_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TP_HTTP_PORT", "not-a-port")
    monkeypatch.setenv("TP_DB_POOL_SIZE", "not-an-int")
    monkeypatch.setenv("TP_ENVIRONMENT", "production")
    monkeypatch.setenv("TP_DATABASE_ENABLED", "true")
    monkeypatch.setenv("TP_STORAGE_PROVIDER", "s3")

    isolated = AppSettings.for_openapi_export()
    assert isolated.environment == Environment.LOCAL
    assert isolated.http_port == 8000
    assert isolated.database_enabled is False
    assert isolated.storage_provider == StorageProvider.LOCAL


def test_env_example_contains_no_real_secrets_and_loads_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_example = Path(__file__).resolve().parents[2] / ".env.example"
    assert env_example.exists()
    settings = load_app_settings(env_file=env_example)
    assert settings.environment == Environment.LOCAL
    assert settings.database_enabled is False
    assert settings.auth_enabled is False
    assert settings.storage_provider == StorageProvider.LOCAL
