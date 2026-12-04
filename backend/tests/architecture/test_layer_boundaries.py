import ast
import subprocess
import sys
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "travel_partner"
BACKEND_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = Path(__file__).resolve().parents[3]
HYGIENE_SCRIPT = BACKEND_ROOT / "scripts" / "check_repo_hygiene.py"

CORE_FORBIDDEN_IMPORTS = {
    "alembic",
    "boto3",
    "botocore",
    "cryptography",
    "fastapi",
    "httpx",
    "jwt",
    "prometheus_client",
    "psycopg",
    "pydantic",
    "pydantic_settings",
    "sqlalchemy",
    "starlette",
    "uvicorn",
    "travel_partner.api",
    "travel_partner.bootstrap",
    "travel_partner.platform",
}

API_FORBIDDEN_IMPORTS = {
    "alembic",
    "boto3",
    "botocore",
    "psycopg",
    "sqlalchemy",
    "travel_partner.bootstrap",
}

MODULE_DOMAIN_FORBIDDEN_IMPORTS = CORE_FORBIDDEN_IMPORTS | {
    "travel_partner.modules.accounts.application",
    "travel_partner.modules.accounts.infrastructure",
    "travel_partner.modules.accounts.presentation",
}

MODULE_APPLICATION_FORBIDDEN_IMPORTS = CORE_FORBIDDEN_IMPORTS | {
    "travel_partner.modules.accounts.infrastructure",
    "travel_partner.modules.accounts.presentation",
}

_TP_AWS_ENV_PREFIX = "TP_AWS_"
FORBIDDEN_AWS_STATIC_KEYS = (
    f"{_TP_AWS_ENV_PREFIX}ACCESS_KEY_ID",
    f"{_TP_AWS_ENV_PREFIX}SECRET_ACCESS_KEY",
)


def _iter_imported_modules(file_path: Path) -> set[str]:
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            modules.add(node.module)
    return modules


def _matches_forbidden(imported: str, forbidden: set[str]) -> bool:
    return any(imported == prefix or imported.startswith(f"{prefix}.") for prefix in forbidden)


def test_core_layer_has_no_framework_or_outer_layer_imports() -> None:
    core_dir = SRC_ROOT / "core"
    violations: list[str] = []
    for py_file in sorted(core_dir.rglob("*.py")):
        for imported in sorted(_iter_imported_modules(py_file)):
            if _matches_forbidden(imported, CORE_FORBIDDEN_IMPORTS):
                violations.append(f"{py_file.relative_to(SRC_ROOT)} imports {imported}")
    assert not violations, f"Core dependency boundary violations: {violations}"


def test_api_layer_does_not_import_persistence_sdks_or_bootstrap() -> None:
    api_dir = SRC_ROOT / "api"
    if not api_dir.exists():
        return
    violations: list[str] = []
    for py_file in sorted(api_dir.rglob("*.py")):
        for imported in sorted(_iter_imported_modules(py_file)):
            if _matches_forbidden(imported, API_FORBIDDEN_IMPORTS):
                violations.append(f"{py_file.relative_to(SRC_ROOT)} imports {imported}")
    assert not violations, f"API dependency boundary violations: {violations}"


def test_module_domain_and_application_layers_have_no_framework_or_outer_imports() -> None:
    modules_dir = SRC_ROOT / "modules"
    assert modules_dir.exists(), "Expected modular monolith packages under travel_partner/modules"

    violations: list[str] = []
    for module_dir in sorted(p for p in modules_dir.iterdir() if p.is_dir()):
        domain_dir = module_dir / "domain"
        if domain_dir.exists():
            for py_file in sorted(domain_dir.rglob("*.py")):
                for imported in sorted(_iter_imported_modules(py_file)):
                    if _matches_forbidden(imported, MODULE_DOMAIN_FORBIDDEN_IMPORTS) or any(
                        part in {"application", "infrastructure", "presentation"}
                        for part in imported.split(".")
                    ):
                        violations.append(f"{py_file.relative_to(SRC_ROOT)} imports {imported}")

        app_dir = module_dir / "application"
        if app_dir.exists():
            for py_file in sorted(app_dir.rglob("*.py")):
                for imported in sorted(_iter_imported_modules(py_file)):
                    if _matches_forbidden(imported, MODULE_APPLICATION_FORBIDDEN_IMPORTS) or any(
                        part in {"infrastructure", "presentation"} for part in imported.split(".")
                    ):
                        violations.append(f"{py_file.relative_to(SRC_ROOT)} imports {imported}")

    assert not violations, f"Module layer boundary violations: {violations}"

    platform_models = SRC_ROOT / "platform" / "models.py"
    for imported in sorted(_iter_imported_modules(platform_models)):
        assert not _matches_forbidden(imported, {"travel_partner.modules"}), (
            f"platform/models.py must stay decoupled from feature modules, found: {imported}"
        )


def test_no_static_aws_credential_keys_in_backend_source_or_templates() -> None:
    checked_files = list(SRC_ROOT.rglob("*.py"))
    for extra in (BACKEND_ROOT / ".env.example", BACKEND_ROOT / "Dockerfile"):
        if extra.exists():
            checked_files.append(extra)
    checked_files.extend(sorted(REPO_ROOT.glob("docker-compose*.yml")))

    violations: list[str] = []
    for path in checked_files:
        content = path.read_text(encoding="utf-8")
        for forbidden_key in FORBIDDEN_AWS_STATIC_KEYS:
            if forbidden_key in content:
                violations.append(f"{path.relative_to(REPO_ROOT)} contains {forbidden_key}")
    assert not violations, f"Forbidden static AWS key names found: {violations}"


def test_no_static_secrets_or_private_keys_in_tracked_repo_files(tmp_path: Path) -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(HYGIENE_SCRIPT)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"Repo hygiene check failed:\n{result.stdout}\n{result.stderr}"

    # Verify the scanner positively rejects secrets in README, workflows, and config files.
    synthetic_cases = {
        "README.md": "Example leaked key: " + "AKIA" + "0123456789ABCDEF",
        ".github/workflows/example.yml": (
            "key: |\n  -----BEGIN " + "RSA PRIVATE KEY-----\n  fake\n"
        ),
        "backend/.env.example": f"{_TP_AWS_ENV_PREFIX}SECRET_ACCESS_KEY=fake\n",
    }
    for rel_path, body in synthetic_cases.items():
        case_root = tmp_path / rel_path.replace("/", "_").replace(".", "_")
        target = case_root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
        probe = subprocess.run(  # noqa: S603
            [sys.executable, str(HYGIENE_SCRIPT), "--scan-dir", str(case_root)],
            check=False,
            capture_output=True,
            text=True,
        )
        assert probe.returncode == 1, f"Hygiene guard failed to reject {rel_path}: {probe.stdout}"


def test_ci_enforces_locked_dependencies_and_always_on_local_doc_guard() -> None:
    backend_ci = (REPO_ROOT / ".github" / "workflows" / "backend-ci.yml").read_text(
        encoding="utf-8"
    )
    assert "uv sync --locked" in backend_ci
    assert "uv sync --frozen" not in backend_ci
    for line in backend_ci.splitlines():
        stripped = line.strip()
        if "uv run " in stripped:
            assert "uv run --no-sync " in stripped, f"CI uv run must pass --no-sync: {stripped}"

    repo_guard = (REPO_ROOT / ".github" / "workflows" / "repo-guard.yml").read_text(
        encoding="utf-8"
    )
    assert "git ls-files docs .local" in repo_guard
    assert "backend/scripts/check_repo_hygiene.py" in repo_guard
    guard_lines = [line.strip() for line in repo_guard.splitlines()]
    assert not any(line.startswith(("paths:", "paths-ignore:")) for line in guard_lines)


def test_mobile_contract_and_ci_boundaries() -> None:
    # Backend source must never import from the mobile workspace.
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        for imported in sorted(_iter_imported_modules(py_file)):
            assert not _matches_forbidden(imported, {"apps"}), (
                f"{py_file.relative_to(SRC_ROOT)} imports mobile package {imported}"
            )

    generated_types = REPO_ROOT / "contracts" / "generated" / "openapi.d.ts"
    assert generated_types.exists(), "Generated TypeScript OpenAPI contract is missing"
    header = generated_types.read_text(encoding="utf-8").splitlines()[0]
    assert header == "// GENERATED FILE — DO NOT EDIT MANUALLY."

    mobile_ci = (REPO_ROOT / ".github" / "workflows" / "mobile-ci.yml").read_text(encoding="utf-8")
    assert "pnpm install --frozen-lockfile" in mobile_ci
    assert "pnpm run check:api-drift" in mobile_ci
    assert "pnpm run typecheck" in mobile_ci
    assert "pnpm test" in mobile_ci
    assert "pnpm run check:bundle:android" in mobile_ci
    assert "version: 9.15.4" in mobile_ci
