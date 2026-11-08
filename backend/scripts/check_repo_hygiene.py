from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# Assemble static AWS env key names dynamically so this scanner scans 100% of tracked files
# (including itself) with zero path carve-outs.
_TP_AWS_ENV_PREFIX = "TP_AWS_"
FORBIDDEN_AWS_STATIC_KEYS: tuple[str, ...] = (
    f"{_TP_AWS_ENV_PREFIX}ACCESS_KEY_ID",
    f"{_TP_AWS_ENV_PREFIX}SECRET_ACCESS_KEY",
)
STATIC_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS static access key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("PEM private key block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
)
FORBIDDEN_TRACKED_PREFIXES: tuple[str, ...] = ("docs/", ".local/")


def _git_bin() -> str:
    binary = shutil.which("git")
    if binary is None:
        raise RuntimeError("Git CLI not found in PATH.")
    return binary


def _iter_git_tracked_files(repo_root: Path) -> list[Path]:
    result = subprocess.run(  # noqa: S603
        [_git_bin(), "-C", str(repo_root), "ls-files", "-z"],
        check=True,
        capture_output=True,
    )
    paths: list[Path] = []
    for raw_entry in result.stdout.split(b"\x00"):
        if not raw_entry:
            continue
        rel_path = raw_entry.decode("utf-8", errors="surrogateescape")
        full_path = repo_root / rel_path
        if full_path.is_file():
            paths.append(full_path)
    return paths


def _iter_directory_files(scan_root: Path) -> list[Path]:
    paths: list[Path] = []
    for path in sorted(scan_root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in {".git", "__pycache__", ".venv"} for part in path.parts):
            continue
        paths.append(path)
    return paths


def scan_paths(paths: list[Path], *, base_dir: Path) -> list[str]:
    """Scan files for forbidden local paths, static AWS credential env keys, and private keys."""
    violations: list[str] = []
    for path in paths:
        rel_posix = path.relative_to(base_dir).as_posix()
        for prefix in FORBIDDEN_TRACKED_PREFIXES:
            if rel_posix == prefix.rstrip("/") or rel_posix.startswith(prefix):
                violations.append(f"{rel_posix}: forbidden local-only path is tracked")

        raw_bytes = path.read_bytes()
        if b"\x00" in raw_bytes:
            # Skip binary blobs cleanly; text/config/code/markdown files are decoded as UTF-8.
            continue
        content = raw_bytes.decode("utf-8", errors="replace")

        for forbidden_key in FORBIDDEN_AWS_STATIC_KEYS:
            if forbidden_key in content:
                violations.append(f"{rel_posix}: contains forbidden static key {forbidden_key}")
        for label, pattern in STATIC_SECRET_PATTERNS:
            if pattern.search(content) is not None:
                violations.append(f"{rel_posix}: matches {label}")
    return violations


def run_repo_hygiene_check(*, scan_dir: Path | None = None) -> list[str]:
    if scan_dir is not None:
        resolved_dir = scan_dir.resolve()
        return scan_paths(_iter_directory_files(resolved_dir), base_dir=resolved_dir)
    return scan_paths(_iter_git_tracked_files(REPO_ROOT), base_dir=REPO_ROOT)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Check tracked repository files for local-only paths and forbidden credential patterns."
        )
    )
    parser.add_argument(
        "--scan-dir",
        type=Path,
        default=None,
        help="Optional directory to scan recursively instead of Git tracked files.",
    )
    args = parser.parse_args(argv)
    violations = run_repo_hygiene_check(scan_dir=args.scan_dir)
    if violations:
        print("Repository hygiene guard failed:", file=sys.stderr)
        for item in violations:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print("Repository hygiene guard passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
