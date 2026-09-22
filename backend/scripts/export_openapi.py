from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import (
    LOCAL_DEFAULT_TRUSTED_HOSTS,
    AppSettings,
    AuthAlgorithm,
    Environment,
    LogLevel,
    StorageProvider,
)

DEFAULT_OUTPUT_PATH = Path(__file__).resolve().parents[2] / "contracts" / "openapi.json"


def _openapi_settings() -> AppSettings:
    """Explicit local settings so ambient TP_* env vars cannot break or skew schema export."""
    return AppSettings(
        _env_file=None,
        environment=Environment.LOCAL,
        debug=False,
        log_level=LogLevel.WARNING,
        cors_origins=(),
        trusted_hosts=LOCAL_DEFAULT_TRUSTED_HOSTS,
        trusted_proxy_cidrs=(),
        database_enabled=False,
        database_url=None,
        auth_enabled=False,
        auth_issuer=None,
        auth_audience=(),
        auth_jwks_url=None,
        auth_algorithms=(AuthAlgorithm.ES256, AuthAlgorithm.RS256),
        storage_provider=StorageProvider.LOCAL,
        supabase_url=None,
        supabase_storage_bucket=None,
        supabase_storage_key=None,
        s3_bucket=None,
        s3_region=None,
        s3_endpoint_url=None,
        s3_kms_key_id=None,
    )


def render_openapi_json() -> str:
    """Render deterministic OpenAPI JSON without loading .env or requiring external credentials."""
    app = create_app(_openapi_settings())
    schema = app.openapi()
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export or verify TravelPartner OpenAPI contract.")
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="Path to the OpenAPI JSON contract snapshot.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify that the existing contract file matches the generated schema.",
    )
    args = parser.parse_args(argv)
    output_path: Path = args.output
    rendered = render_openapi_json()

    if args.check:
        if not output_path.exists():
            print(f"OpenAPI contract file is missing: {output_path}", file=sys.stderr)
            return 1
        existing = output_path.read_text(encoding="utf-8")
        if existing != rendered:
            print(
                f"OpenAPI contract drift detected in {output_path}. "
                "Re-run scripts/export_openapi.py to update.",
                file=sys.stderr,
            )
            return 1
        print(f"OpenAPI contract is up to date: {output_path}")
        return 0

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(rendered, encoding="utf-8", newline="\n")
    print(f"Wrote OpenAPI contract to {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
