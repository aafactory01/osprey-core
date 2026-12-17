"""Tests for GET /api/process/policy read-only Barbell Model policy summary endpoint."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.app import create_app
from app.config_store import ConfigError
from app.process_policy import load_process_policy_summary


def test_api_process_policy_returns_sanitized_summary():
    app = create_app()
    client = app.test_client()
    resp = client.get("/api/process/policy")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["policy_version"] == "v1.0.0"
    assert body["monotonic_inheritance"] is True
    assert body["max_file_loc"] == 400
    assert set(body["playbooks"].keys()) == {"feature", "hotfix", "sre-incident", "ui-polish", "refactor"}
    assert "qa_verdict" in body["trust_boundary_receipts"]
    assert "policy:strict" in body["strictness_ratchet_labels"]
    assert "hmac" not in body


def test_process_policy_loader_fails_closed_when_missing(tmp_path: Path):
    with pytest.raises(ConfigError):
        load_process_policy_summary(tmp_path)


def test_process_policy_loader_fails_closed_on_invalid_json(tmp_path: Path):
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "golden_process_policy.json").write_text("{bad json", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_process_policy_summary(tmp_path)
