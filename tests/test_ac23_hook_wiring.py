"""AC-23: GET /api/workflow reports DP-001 harness hook wiring, checked live, and fails closed.

Happy path (real repo), edge case (hook files removed from a temp root), and injected faults
(missing, malformed, or schema-invalid policy and workflow config) must never return 200 or 500.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Callable

import pytest

from app.config_store import REPO_ROOT
from tests.helpers import edit_json, load_json, rewrite

HOOK_KEYS = ("claude_settings_present", "gemini_settings_present", "guard_script_present")
POLICY = "config/dp001_guard_policy.json"
STAGES = "config/workflow_stages.json"


def _copy_hook_files(root: Path) -> None:
    """Mirror the harness settings and the guard script into a temp root."""
    for rel in (".claude/settings.json", ".gemini/settings.json", "dreamstore/hooks/dp001_pre_tool_guard.py"):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / rel, target)


def _hook_wiring(resp: Any) -> dict:
    assert resp.status_code == 200, resp.get_data(as_text=True)
    wiring = resp.get_json().get("hook_wiring")
    assert isinstance(wiring, dict), "GET /api/workflow must return a hook_wiring object"
    return wiring


def _assert_fail_closed(resp: Any, file: str) -> None:
    assert resp.status_code == 503, (resp.status_code, resp.get_data(as_text=True))
    error = resp.get_json()["error"]
    assert isinstance(error, dict)
    assert isinstance(error.get("taxonomy"), str) and error["taxonomy"].startswith("CONFIG_")
    assert error.get("file") == file


def test_workflow_returns_hook_wiring_status(client):
    wiring = _hook_wiring(client.get("/api/workflow"))
    for key in HOOK_KEYS:
        assert wiring[key] is True, key
    expected = load_json(POLICY)["active_version"]
    assert isinstance(wiring["active_policy_version"], str)
    assert wiring["active_policy_version"] == expected


def test_workflow_hook_wiring_reflects_missing_files(temp_root, temp_client):
    _copy_hook_files(temp_root)
    wiring = _hook_wiring(temp_client.get("/api/workflow"))
    assert all(wiring[key] is True for key in HOOK_KEYS), wiring

    (temp_root / ".gemini" / "settings.json").unlink()
    wiring = _hook_wiring(temp_client.get("/api/workflow"))
    assert wiring["gemini_settings_present"] is False
    assert wiring["claude_settings_present"] is True
    assert wiring["guard_script_present"] is True

    (temp_root / ".claude" / "settings.json").unlink()
    (temp_root / "dreamstore" / "hooks" / "dp001_pre_tool_guard.py").unlink()
    wiring = _hook_wiring(temp_client.get("/api/workflow"))
    assert all(wiring[key] is False for key in HOOK_KEYS), wiring
    assert wiring["active_policy_version"] == load_json(POLICY)["active_version"]

    _copy_hook_files(temp_root)
    wiring = _hook_wiring(temp_client.get("/api/workflow"))
    assert all(wiring[key] is True for key in HOOK_KEYS), "status must recover when files return"


def _drop_active_version(doc: dict) -> None:
    doc.pop("active_version")


def _numeric_active_version(doc: dict) -> None:
    doc["active_version"] = 110


def _drop_wiring_paths(doc: dict) -> None:
    doc.pop("hook_wiring_paths", None)


def _string_wiring_paths(doc: dict) -> None:
    doc["hook_wiring_paths"] = "not-an-object"


def _numeric_wiring_path(doc: dict) -> None:
    paths = doc.get("hook_wiring_paths")
    doc["hook_wiring_paths"] = {key: 7 for key in paths} if isinstance(paths, dict) and paths else []


def _absolute_wiring_path(doc: dict) -> None:
    doc["hook_wiring_paths"]["claude_settings_present"] = "/etc/passwd"


def _traversal_wiring_path(doc: dict) -> None:
    doc["hook_wiring_paths"]["claude_settings_present"] = "../../etc/passwd"


def _extra_wiring_key(doc: dict) -> None:
    doc["hook_wiring_paths"]["extra_key"] = ".claude/settings.json"


def _shadow_active_version_key(doc: dict) -> None:
    doc["hook_wiring_paths"]["active_policy_version"] = ".claude/settings.json"


FAULTS: list[tuple[str, str, Callable[[dict], None] | str | None]] = [
    ("policy-missing", POLICY, None),
    ("policy-malformed", POLICY, '{"active_version": '),
    ("policy-not-object", POLICY, "[]"),
    ("policy-no-active-version", POLICY, _drop_active_version),
    ("policy-numeric-version", POLICY, _numeric_active_version),
    ("stages-missing", STAGES, None),
    ("stages-malformed", STAGES, "{"),
    ("stages-no-wiring-paths", STAGES, _drop_wiring_paths),
    ("stages-string-wiring-paths", STAGES, _string_wiring_paths),
    ("stages-numeric-wiring-path", STAGES, _numeric_wiring_path),
    ("stages-absolute-wiring-path", STAGES, _absolute_wiring_path),
    ("stages-traversal-wiring-path", STAGES, _traversal_wiring_path),
    ("stages-extra-wiring-key", STAGES, _extra_wiring_key),
    ("stages-shadow-version-key", STAGES, _shadow_active_version_key),
]


@pytest.mark.parametrize("label,rel,fault", FAULTS, ids=[f[0] for f in FAULTS])
def test_workflow_hook_wiring_fails_closed_on_invalid_policy(temp_root, temp_client, label, rel, fault):
    _copy_hook_files(temp_root)
    path = temp_root / rel
    saved = path.read_text(encoding="utf-8")
    assert temp_client.get("/api/workflow").status_code == 200

    if fault is None:
        path.unlink()
    elif isinstance(fault, str):
        rewrite(path, fault)
    else:
        edit_json(path, fault)
    _assert_fail_closed(temp_client.get("/api/workflow"), rel)

    rewrite(path, saved)
    _hook_wiring(temp_client.get("/api/workflow"))


def test_workflow_hook_wiring_fails_closed_on_oserror(temp_root, temp_client, monkeypatch):
    _copy_hook_files(temp_root)
    assert temp_client.get("/api/workflow").status_code == 200
    real_is_file = Path.is_file
    resolved_root = temp_root.resolve()

    def _fail_is_file(self: Path) -> bool:
        if self.is_relative_to(resolved_root) and self.name == "settings.json":
            raise PermissionError("simulated permission denied")
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", _fail_is_file)
    resp = temp_client.get("/api/workflow")
    _assert_fail_closed(resp, STAGES)
    assert resp.get_json()["error"]["taxonomy"] == "CONFIG_UNREADABLE"
