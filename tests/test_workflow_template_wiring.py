"""Template-driven WORKFLOW.md contract and committed harness hook wiring tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from app.config_store import REPO_ROOT


def test_harness_hook_settings_are_committed_and_invoke_dp001():
    claude = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    gemini = json.loads((REPO_ROOT / ".gemini" / "settings.json").read_text(encoding="utf-8"))

    claude_entries = claude["hooks"]["PreToolUse"]
    gemini_entries = gemini["hooks"]["BeforeTool"]
    assert len(claude_entries) == 1 and "Bash" in claude_entries[0]["matcher"]
    assert len(gemini_entries) == 1 and "run_shell_command" in gemini_entries[0]["matcher"]

    claude_cmd = claude_entries[0]["hooks"][0]["command"]
    gemini_cmd = gemini_entries[0]["hooks"][0]["command"]
    assert "dreamstore/hooks/dp001_pre_tool_guard.py" in claude_cmd
    assert "dreamstore/hooks/dp001_pre_tool_guard.py" in gemini_cmd


def test_committed_dp001_hook_blocks_deploy_in_s3_and_allows_in_s6():
    guard = REPO_ROOT / "dreamstore" / "hooks" / "dp001_pre_tool_guard.py"
    payload = json.dumps({
        "tool_name": "Bash",
        "tool_input": {"command": "python3 scripts/s6_deploy.py --packet .workflow/evidence/s5_release_packet.json"},
    })
    env_s3 = {**os.environ, "WORKFLOW_STAGE": "S3_BUILD"}
    blocked = subprocess.run([sys.executable, str(guard)], input=payload, text=True, capture_output=True, env=env_s3, cwd=REPO_ROOT)
    assert blocked.returncode == 2 and "S6_DEPLOY_CLOSE" in blocked.stderr

    env_s6 = {**os.environ, "WORKFLOW_STAGE": "S6_DEPLOY_CLOSE"}
    allowed = subprocess.run([sys.executable, str(guard)], input=payload, text=True, capture_output=True, env=env_s6, cwd=REPO_ROOT)
    assert allowed.returncode == 0, allowed.stderr


def test_workflow_and_agents_docs_specify_issue_triggered_template_driver():
    workflow_md = (REPO_ROOT / "WORKFLOW.md").read_text(encoding="utf-8")
    agents_md = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")

    for needle in ("Issue-triggered execution", "Scion triggers", "WORKFLOW_STAGE", ".claude/settings.json", ".gemini/settings.json"):
        assert needle in workflow_md, needle
    for needle in ("Scion triggers", "WORKFLOW.md", ".workflow/workflow.yaml", "WORKFLOW_STAGE"):
        assert needle in agents_md, needle
