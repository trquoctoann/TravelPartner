from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
ENGINEERING_DIR = REPO_ROOT / "engineering"

_MARKDOWN_LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_SOURCE_LINE_ANCHOR_RE = re.compile(r"^L([1-9][0-9]*)(?:-L([1-9][0-9]*))?$")


def _github_heading_anchors(markdown_text: str) -> set[str]:
    """Compute GitHub-style heading anchors while ignoring headings inside fenced code blocks."""
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    in_fence = False
    for line in markdown_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped.startswith("#"):
            continue
        heading_text = stripped.lstrip("#").strip().lower()
        slug = re.sub(r"[^a-z0-9 -]", "", heading_text).strip().replace(" ", "-")
        if not slug:
            continue
        seen = counts.get(slug, 0)
        counts[slug] = seen + 1
        anchors.add(slug if seen == 0 else f"{slug}-{seen}")
    return anchors


def _strip_fenced_code_blocks(markdown_text: str) -> str:
    kept: list[str] = []
    in_fence = False
    for line in markdown_text.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            kept.append(line)
    return "\n".join(kept)


def test_required_operational_documents_exist_and_avoid_local_only_links() -> None:
    required_files = (
        REPO_ROOT / "README.md",
        ENGINEERING_DIR / "reliability-contracts.md",
        ENGINEERING_DIR / "operations-guide.md",
        ENGINEERING_DIR / "base-ready-evidence.md",
        ENGINEERING_DIR / "adr" / "003-postgres-rls-and-data-access.md",
        ENGINEERING_DIR / "adr" / "004-sync-protocol-and-offline-engine.md",
        ENGINEERING_DIR / "spikes" / "auth-01-data-01-plan.md",
        ENGINEERING_DIR / "spikes" / "auth-01-data-01-evidence.md",
        ENGINEERING_DIR / "spikes" / "arch-01-sync-01-plan.md",
        ENGINEERING_DIR / "spikes" / "arch-01-sync-01-evidence.md",
        ENGINEERING_DIR / "runbooks" / "monitoring-and-alerts.md",
        ENGINEERING_DIR / "runbooks" / "failure-recovery.md",
    )
    for doc_path in required_files:
        assert doc_path.is_file(), f"Required operational handoff document missing: {doc_path}"

    tracked_docs = [REPO_ROOT / "README.md", *sorted(ENGINEERING_DIR.rglob("*.md"))]
    anchor_cache: dict[Path, set[str]] = {}

    for doc_path in tracked_docs:
        raw_text = doc_path.read_text(encoding="utf-8")
        prose = _strip_fenced_code_blocks(raw_text)
        for match in _MARKDOWN_LINK_RE.finditer(prose):
            target = match.group(1).strip()
            if target.startswith(("http://", "https://", "mailto:")):
                continue

            if target.startswith("#"):
                target_path = doc_path
                fragment = target[1:]
            elif "#" in target:
                rel_part, fragment = target.split("#", 1)
                target_path = (doc_path.parent / rel_part).resolve()
            else:
                target_path = (doc_path.parent / target).resolve()
                fragment = ""

            rel_to_repo = target_path.relative_to(REPO_ROOT).as_posix()
            assert not (
                rel_to_repo == "docs"
                or rel_to_repo.startswith("docs/")
                or rel_to_repo == ".local"
                or rel_to_repo.startswith(".local/")
            ), f"{doc_path.name} must not link to gitignored local path {rel_to_repo}"
            assert target_path.exists(), (
                f"Broken relative link in {doc_path.relative_to(REPO_ROOT).as_posix()}: {target}"
            )

            if fragment:
                if target_path.suffix.lower() != ".md":
                    line_match = _SOURCE_LINE_ANCHOR_RE.fullmatch(fragment)
                    assert line_match is not None, (
                        f"Unsupported non-markdown anchor #{fragment} in "
                        f"{doc_path.relative_to(REPO_ROOT).as_posix()} -> {rel_to_repo}"
                    )
                    line_count = len(target_path.read_text(encoding="utf-8").splitlines())
                    start_line = int(line_match.group(1))
                    end_line = int(line_match.group(2)) if line_match.group(2) else start_line
                    assert 1 <= start_line <= end_line <= line_count, (
                        f"Out-of-bounds line anchor #{fragment} (file has {line_count} lines) in "
                        f"{doc_path.relative_to(REPO_ROOT).as_posix()} -> {rel_to_repo}"
                    )
                    continue
                if target_path not in anchor_cache:
                    anchor_cache[target_path] = _github_heading_anchors(
                        target_path.read_text(encoding="utf-8")
                    )
                assert fragment in anchor_cache[target_path], (
                    f"Broken anchor #{fragment} in "
                    f"{doc_path.relative_to(REPO_ROOT).as_posix()} -> {rel_to_repo}"
                )


def test_backend_ci_watches_engineering_docs_for_runbook_drift() -> None:
    workflow_text = (REPO_ROOT / ".github" / "workflows" / "backend-ci.yml").read_text(
        encoding="utf-8"
    )
    workflow: dict[Any, Any] = yaml.safe_load(workflow_text)
    triggers: dict[str, Any] = workflow.get("on") or workflow[True]
    for event_name in ("push", "pull_request"):
        assert "engineering/**" in set(triggers[event_name]["paths"])


def test_operational_guides_stay_aligned_with_code_symbols_and_metrics() -> None:
    mobile_config = (REPO_ROOT / "apps" / "mobile" / "src" / "bootstrap" / "config.ts").read_text(
        encoding="utf-8"
    )
    ops_guide = (ENGINEERING_DIR / "operations-guide.md").read_text(encoding="utf-8")
    monitoring_runbook = (ENGINEERING_DIR / "runbooks" / "monitoring-and-alerts.md").read_text(
        encoding="utf-8"
    )
    failure_runbook = (ENGINEERING_DIR / "runbooks" / "failure-recovery.md").read_text(
        encoding="utf-8"
    )

    # Mobile EXPO_PUBLIC_* variables documented in operations-guide.md must match config.ts.
    code_mobile_vars = set(re.findall(r"\bEXPO_PUBLIC_[A-Z0-9_]+\b", mobile_config))
    doc_mobile_vars = set(re.findall(r"\bEXPO_PUBLIC_[A-Z0-9_]+\b", ops_guide))
    assert code_mobile_vars == {
        "EXPO_PUBLIC_ENVIRONMENT",
        "EXPO_PUBLIC_API_BASE_URL",
        "EXPO_PUBLIC_AUTH_BASE_URL",
        "EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY",
        "EXPO_PUBLIC_AUTH_REDIRECT_URL",
        "EXPO_PUBLIC_HTTP_TIMEOUT_MS",
    }
    assert doc_mobile_vars == code_mobile_vars
    assert "defaults to `5000`" in ops_guide

    # Grafana password rotation must document real persisted-DB rotation (not bootstrap env only).
    assert "grafana cli admin reset-admin-password" in ops_guide
    assert "/api/user/password" in ops_guide

    # Readiness and JWKS failure queries and error codes must match actual backend instrumentation.
    assert 'event=~"readiness\\\\..*"' in failure_runbook
    assert 'provider="jwks",outcome=~"timeout|transient_error|error"' in failure_runbook
    assert "UNAUTHENTICATED" in failure_runbook
    assert "DEPENDENCY_UNAVAILABLE" in failure_runbook
    assert "UNAUTHORIZED" not in failure_runbook
    assert "SERVICE_UNAVAILABLE" not in failure_runbook

    # Prometheus cardinality guidance must use TSDB head series rather than scraped samples.
    assert "prometheus_tsdb_head_series" in monitoring_runbook
    assert "sum(scrape_samples_scraped)" not in monitoring_runbook
