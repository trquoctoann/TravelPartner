from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import resources


@dataclass(frozen=True, slots=True)
class SchemaManifest:
    """Build-packaged Alembic revision compatibility set used by readiness checks."""

    compatible_revisions: frozenset[str]
    minimum_revision: str


def load_schema_manifest() -> SchemaManifest:
    """Load the reviewed Alembic schema compatibility manifest packaged with this build."""
    raw_text = (
        resources.files("travel_partner.platform")
        .joinpath("schema_manifest.json")
        .read_text(encoding="utf-8")
    )
    payload = json.loads(raw_text)
    if not isinstance(payload, dict):
        raise ValueError("Schema manifest must be a JSON object.")

    raw_revisions = payload.get("compatible_revisions")
    minimum_revision = payload.get("minimum_revision")
    if (
        not isinstance(raw_revisions, list)
        or not raw_revisions
        or not all(isinstance(rev, str) and rev.strip() for rev in raw_revisions)
    ):
        raise ValueError("Schema manifest compatible_revisions must be a non-empty list.")
    if not isinstance(minimum_revision, str) or not minimum_revision.strip():
        raise ValueError("Schema manifest minimum_revision must be a non-empty string.")

    revisions = frozenset(rev.strip() for rev in raw_revisions)
    if minimum_revision.strip() not in revisions:
        raise ValueError("Schema manifest minimum_revision must appear in compatible_revisions.")

    return SchemaManifest(
        compatible_revisions=revisions,
        minimum_revision=minimum_revision.strip(),
    )
