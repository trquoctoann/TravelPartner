from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
ENGINEERING_DIR = REPO_ROOT / "engineering"

_MARKDOWN_LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")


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
