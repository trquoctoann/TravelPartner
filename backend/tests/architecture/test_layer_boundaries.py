import ast
import re
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "travel_partner"
BACKEND_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = Path(__file__).resolve().parents[3]

_STATIC_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS static access key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("PEM private key block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
)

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

FORBIDDEN_AWS_STATIC_KEYS = (
    "TP_AWS_ACCESS_KEY_ID",
    "TP_AWS_SECRET_ACCESS_KEY",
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


def test_no_static_secrets_or_private_keys_in_tracked_repo_files() -> None:
    roots = (
        BACKEND_ROOT / "src",
        BACKEND_ROOT / "scripts",
        BACKEND_ROOT / "migrations",
        REPO_ROOT / "infra",
        REPO_ROOT / "contracts",
        REPO_ROOT / ".github",
    )
    checked_files: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            checked_files.append(path)

    for single_file in (
        BACKEND_ROOT / ".env.example",
        BACKEND_ROOT / "Dockerfile",
        REPO_ROOT / "README.md",
        *sorted(REPO_ROOT.glob("docker-compose*.yml")),
    ):
        if single_file.exists():
            checked_files.append(single_file)

    violations: list[str] = []
    for path in checked_files:
        content = path.read_text(encoding="utf-8")
        for label, pattern in _STATIC_SECRET_PATTERNS:
            if pattern.search(content) is not None:
                violations.append(f"{path.relative_to(REPO_ROOT)} matches {label}")
    assert not violations, f"Potential static secret patterns found: {violations}"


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
    guard_lines = [line.strip() for line in repo_guard.splitlines()]
    assert not any(line.startswith(("paths:", "paths-ignore:")) for line in guard_lines)
