from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AppSettings

DEFAULT_OUTPUT_PATH = Path(__file__).resolve().parents[2] / "contracts" / "openapi.json"


def render_openapi_json() -> str:
    """Render deterministic OpenAPI JSON isolated from ambient env vars and dotenv files."""
    app = create_app(AppSettings.for_openapi_export())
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
