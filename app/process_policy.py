"""Read-only sanitized summary loader for config/golden_process_policy.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.config_store import CONFIG_MISSING, CONFIG_SCHEMA, ConfigError, REPO_ROOT

POLICY_REL_PATH = "config/golden_process_policy.json"


def load_process_policy_summary(root: Path | None = None) -> dict[str, Any]:
    """Load golden_process_policy.json and return a sanitized public summary."""
    base = root or REPO_ROOT
    path = base / POLICY_REL_PATH
    if not path.is_file():
        raise ConfigError(CONFIG_MISSING, POLICY_REL_PATH, "golden process policy file not found")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(CONFIG_SCHEMA, POLICY_REL_PATH, f"invalid JSON: {exc}") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("playbooks"), dict):
        raise ConfigError(CONFIG_SCHEMA, POLICY_REL_PATH, "golden process policy missing playbooks object")

    playbooks: dict[str, dict[str, Any]] = {}
    for name, pb in doc["playbooks"].items():
        if isinstance(pb, dict):
            playbooks[name] = {
                "path": pb.get("path"),
                "required_receipts": list(pb.get("required_receipts", [])),
                "requires_tests": bool(pb.get("requires_tests", True)),
                "requires_independent_reviewer": bool(pb.get("requires_independent_reviewer", True)),
                "requires_postmortem": bool(pb.get("requires_postmortem", False)),
                "max_strikes": pb.get("max_strikes"),
            }

    return {
        "schema_version": doc.get("schema_version"),
        "policy_version": doc.get("policy_version"),
        "source_ref": doc.get("source_ref"),
        "monotonic_inheritance": bool(doc.get("monotonic_inheritance", True)),
        "max_file_loc": doc.get("max_file_loc"),
        "trust_boundary_receipts": list(doc.get("trust_boundary_receipts", [])),
        "strictness_ratchet_labels": list(doc.get("strictness_ratchet_labels", [])),
        "playbooks": playbooks,
    }
