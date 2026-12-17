"""3-part test triad for scripts/reset_demo.py (happy path, edge cases, chaos/faults)."""

from __future__ import annotations

import io
import json
import socket
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from scripts import reset_demo as rd

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "demo_reset.json"


def _load_cfg() -> dict[str, Any]:
    return rd.load_config(CONFIG_PATH)


class FakeGitHubRunner:
    """Deterministic in-memory mock for git and gh CLI commands."""

    def __init__(
        self,
        *,
        tag_sha: str | None = "aaa111",
        main_sha: str = "aaa111",
        open_prs: list[dict[str, Any]] | None = None,
        remote_branches: list[str] | None = None,
        local_branches: list[str] | None = None,
        issues: dict[int, dict[str, Any]] | None = None,
        comments: dict[int, list[dict[str, Any]]] | None = None,
        fail_on: str | None = None,
    ) -> None:
        self.tag_sha = tag_sha
        self.main_sha = main_sha
        self.open_prs = open_prs or []
        self.remote_branches = remote_branches or ["main"]
        self.local_branches = local_branches or ["main"]
        self.issues = issues or _clean_issues(_load_cfg())
        self.comments = comments or {}
        self.fail_on = fail_on
        self.calls: list[list[str]] = []
        self.mutations: list[tuple[list[str], str | None]] = []

    def __call__(self, cmd: list[str], cwd: Path, timeout: int, stdin_text: str | None = None) -> tuple[int, str, str]:
        self.calls.append(cmd)
        joined = " ".join(cmd)
        if self.fail_on and self.fail_on in joined:
            return 1, "", f"injected failure on {self.fail_on}"
        if cmd[:3] == ["git", "rev-parse", "--verify"]:
            target = cmd[3]
            if "refs/tags/" in target:
                return (0, self.tag_sha, "") if self.tag_sha else (1, "", "unknown revision")
            return 0, self.main_sha, ""
        if cmd[:3] == ["git", "ls-remote", "--tags"]:
            return (0, f"{self.tag_sha}\trefs/tags/demo-baseline-v1", "") if self.tag_sha else (0, "", "")
        if cmd[:2] == ["git", "checkout"] or cmd[:2] == ["git", "reset"] or cmd[:2] == ["git", "push"]:
            self.mutations.append((cmd, stdin_text))
            return 0, "ok", ""
        if cmd[:2] == ["git", "branch"] and "--format=" in joined:
            return 0, "\n".join(self.local_branches), ""
        if cmd[:3] == ["git", "branch", "-D"]:
            self.mutations.append((cmd, stdin_text))
            return 0, "deleted", ""
        if cmd[:3] == ["gh", "pr", "list"]:
            return 0, json.dumps(self.open_prs), ""
        if cmd[:3] == ["gh", "pr", "close"] or cmd[:3] == ["gh", "issue", "reopen"]:
            self.mutations.append((cmd, stdin_text))
            return 0, "ok", ""
        if cmd[:2] == ["gh", "api"]:
            if "-X" in cmd:
                self.mutations.append((cmd, stdin_text))
                return 0, "{}", ""
            endpoint = cmd[2]
            if endpoint.endswith("/branches"):
                return 0, json.dumps([{"name": b} for b in self.remote_branches]), ""
            if endpoint.endswith("/comments"):
                num = int(endpoint.split("/")[-2])
                return 0, json.dumps(self.comments.get(num, [])), ""
            if "/issues/" in endpoint:
                num = int(endpoint.split("/")[-1])
                return 0, json.dumps(self.issues[num]), ""
        return 1, "", f"unexpected cmd: {joined}"


class FakeHubClient(rd.HubClient):
    """Deterministic in-memory mock for Scion Hub REST API."""

    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        threads: list[dict[str, Any]] | None = None,
        messages_by_tid: dict[str, int] | None = None,
        agents: list[dict[str, Any]] | None = None,
        fault: Exception | None = None,
    ) -> None:
        super().__init__("https://hub.example.invalid", "fake-token", cfg)
        self.threads = threads if threads is not None else _clean_threads(cfg)
        self.messages_by_tid = messages_by_tid or {}
        self.agents = agents if agents is not None else [{"id": "ag-coord", "name": "core-coordinator", "phase": "running"}]
        self.fault = fault
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []
        self.mutations: list[tuple[str, str, dict[str, Any] | None]] = []

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        self.calls.append((method, path, payload))
        if self.fault is not None:
            raise self.fault
        if method != "GET":
            self.mutations.append((method, path, payload))
            return {"status": "ok"}
        if path == "/api/v1/projects":
            return {"projects": [{"id": "pid-core", "slug": "osprey-core", "name": "osprey-core"}]}
        if path == "/api/v1/chat/spaces/pid-core/threads":
            return {"threads": self.threads}
        if path.startswith("/api/v1/chat/conversations/") and path.endswith("/messages?limit=1"):
            tid = path.split("/")[5]
            cnt = self.messages_by_tid.get(tid, 0)
            return {"messages": [{"id": "m1"}] if cnt > 0 else [], "totalCount": cnt}
        if path == "/api/v1/agents?projectId=pid-core":
            return {"agents": self.agents}
        raise rd.ResetError("HUB_HTTP_404", f"unexpected GET {path}")


def _clean_issues(cfg: dict[str, Any]) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}
    comp_map = cfg.get("completed_issue_required_labels") or {}
    open_map = cfg.get("uncompleted_issue_labels") or {}
    for num in cfg["completed_issues"]:
        lbls = comp_map.get(str(num), cfg["completed_stage_labels"])
        out[num] = {"number": num, "state": "closed", "labels": [{"name": lbl} for lbl in lbls]}
    for num in cfg["uncompleted_issues"]:
        lbls = open_map.get(str(num), cfg["uncompleted_default_labels"])
        out[num] = {"number": num, "state": "open", "labels": [{"name": lbl} for lbl in lbls]}
    return out


def _clean_threads(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    names = cfg["completed_threads"] + cfg["uncompleted_threads"] + cfg["preserved_factory_threads"]
    return [{"id": f"tid-{name}", "name": name} for name in names]


def _dirty_fixture(cfg: dict[str, Any]) -> tuple[FakeGitHubRunner, FakeHubClient]:
    issues = _clean_issues(cfg)
    issues[35] = {"number": 35, "state": "closed", "labels": [{"name": "stage:S6_DEPLOY_CLOSE"}]}
    runner = FakeGitHubRunner(
        open_prs=[{"number": 99, "headRefName": "issue-35-cache-control"}],
        remote_branches=["main", "issue-35-cache-control"],
        local_branches=["main", "issue-35-cache-control"],
        issues=issues,
        comments={35: [{"id": 501}, {"id": 502}]},
    )
    hub = FakeHubClient(
        cfg,
        messages_by_tid={"tid-issue-35-cache-control": 4, "tid-issue-29-ac23-hook-wiring": 12},
        agents=[
            {"id": "ag-coord", "name": "core-coordinator", "phase": "running"},
            {"id": "ag-demo", "name": "ac35-builder", "phase": "running"},
        ],
    )
    return runner, hub


def test_happy_path_dry_run_plans_all_five_steps_without_mutations():
    cfg = _load_cfg()
    runner, hub = _dirty_fixture(cfg)
    report = rd.run_reset(cfg, dry_run=True, confirm=False, cmd_runner=runner, hub_client=hub)
    assert report["status"] == "PASS" and report["mode"] == "dry-run"
    assert runner.mutations == [] and hub.mutations == []
    assert "plan_close_pr:#99:issue-35-cache-control" in report["steps"]["git_baseline"]["actions"]
    assert "plan_reopen_issue:#35" in report["steps"]["restore_uncompleted"]["actions"]
    assert "plan_delete_comment:#35:501" in report["steps"]["restore_uncompleted"]["actions"]
    assert "plan_restore_labels:#35" in report["steps"]["restore_uncompleted"]["actions"]
    assert "plan_recreate_thread:issue-35-cache-control:messages=4" in report["steps"]["hub_threads"]["actions"]
    assert "plan_remove_ephemeral_agent:ac35-builder" in report["steps"]["runtime_hygiene"]["actions"]
    assert isinstance(report["latency_ms"], int) and report["latency_ms"] >= 0


def test_happy_path_confirm_restores_dirty_demo_and_preserves_completed():
    cfg = _load_cfg()
    runner, hub = _dirty_fixture(cfg)
    report = rd.run_reset(cfg, dry_run=False, confirm=True, cmd_runner=runner, hub_client=hub)
    assert report["status"] == "PASS" and report["mode"] == "execute"
    assert "closed_pr:#99:issue-35-cache-control" in report["steps"]["git_baseline"]["actions"]
    assert "deleted_remote_branch:issue-35-cache-control" in report["steps"]["git_baseline"]["actions"]
    assert "deleted_local_branch:issue-35-cache-control" in report["steps"]["git_baseline"]["actions"]
    assert "reopened_issue:#35" in report["steps"]["restore_uncompleted"]["actions"]
    assert "deleted_comment:#35:501" in report["steps"]["restore_uncompleted"]["actions"]
    assert "deleted_comment:#35:502" in report["steps"]["restore_uncompleted"]["actions"]
    assert "restored_labels:#35" in report["steps"]["restore_uncompleted"]["actions"]
    assert "recreated_thread:issue-35-cache-control:cleared=4" in report["steps"]["hub_threads"]["actions"]
    assert "removed_ephemeral_agent:ac35-builder" in report["steps"]["runtime_hygiene"]["actions"]
    # Completed issues #29-#33 and preserved threads/agents are never mutated.
    assert not any("/issues/29" in " ".join(c) for c, _ in runner.mutations)
    assert not any("tid-issue-29" in p or "tid-workflows" in p or "ag-coord" in p for _, p, _ in hub.mutations)
    assert ("DELETE", "/api/v1/chat/topics/tid-issue-35-cache-control", None) in hub.mutations
    assert ("POST", "/api/v1/chat/spaces/pid-core/threads", {"name": "issue-35-cache-control"}) in hub.mutations


def test_edge_missing_confirm_refuses_mutations_fail_closed():
    cfg = _load_cfg()
    runner, hub = _dirty_fixture(cfg)
    report = rd.run_reset(cfg, dry_run=False, confirm=False, cmd_runner=runner, hub_client=hub)
    assert report["status"] == "FAIL" and report["errors"][0]["taxonomy"] == "CONFIRM_REQUIRED"
    assert runner.calls == [] and hub.calls == []


def test_edge_missing_config_fails_closed_via_cli(tmp_path, capsys):
    rc = rd.main(["--config", str(tmp_path / "missing.json"), "--dry-run"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["status"] == "FAIL" and out["errors"][0]["taxonomy"] == "CONFIG_MISSING"


def test_edge_clean_baseline_is_idempotent_noop():
    cfg = _load_cfg()
    runner = FakeGitHubRunner()
    hub = FakeHubClient(cfg)
    report = rd.run_reset(cfg, dry_run=False, confirm=True, cmd_runner=runner, hub_client=hub)
    assert report["status"] == "PASS"
    assert runner.mutations == [] and hub.mutations == []
    for step_name in ("git_baseline", "restore_uncompleted", "hub_threads", "runtime_hygiene"):
        assert report["steps"][step_name]["actions"] == []


def test_edge_missing_baseline_tag_fails_closed():
    cfg = _load_cfg()
    runner = FakeGitHubRunner(tag_sha=None)
    hub = FakeHubClient(cfg)
    report = rd.run_reset(cfg, dry_run=True, confirm=False, cmd_runner=runner, hub_client=hub)
    assert report["status"] == "FAIL" and report["errors"][0]["taxonomy"] == "BASELINE_TAG_MISSING"


def test_edge_reopened_completed_issue_29_fails_closed():
    cfg = _load_cfg()
    issues = _clean_issues(cfg)
    issues[29]["state"] = "open"
    runner = FakeGitHubRunner(issues=issues)
    hub = FakeHubClient(cfg)
    report = rd.run_reset(cfg, dry_run=True, confirm=False, cmd_runner=runner, hub_client=hub)
    assert report["status"] == "FAIL" and report["errors"][0]["taxonomy"] == "COMPLETED_ISSUE_TAMPERED"
    assert "#29" in report["errors"][0]["detail"]


def test_edge_main_ahead_warns_without_reset_main_and_resets_with_flag():
    cfg = _load_cfg()
    runner = FakeGitHubRunner(tag_sha="aaa111", main_sha="bbb222")
    hub = FakeHubClient(cfg)
    warn_rep = rd.run_reset(cfg, dry_run=False, confirm=True, reset_main=False, cmd_runner=runner, hub_client=hub)
    assert warn_rep["status"] == "PASS" and warn_rep["steps"]["git_baseline"]["warnings"]
    assert runner.mutations == []
    reset_rep = rd.run_reset(cfg, dry_run=False, confirm=True, reset_main=True, cmd_runner=runner, hub_client=hub)
    assert reset_rep["status"] == "PASS" and "reset_main:demo-baseline-v1" in reset_rep["steps"]["git_baseline"]["actions"]


@pytest.mark.parametrize("code,expected", [(503, "HUB_HTTP_503"), (401, "HUB_HTTP_401")])
def test_chaos_hub_http_errors_fail_closed(monkeypatch, code, expected):
    cfg = _load_cfg()
    def _boom(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, code, "err", {}, io.BytesIO(b""))
    monkeypatch.setattr(rd.urllib.request, "urlopen", _boom)
    client = rd.HubClient("https://hub.example.invalid", "tok", cfg)
    report = rd.run_reset(cfg, dry_run=True, confirm=False, cmd_runner=FakeGitHubRunner(), hub_client=client)
    assert report["status"] == "FAIL" and report["errors"][0]["taxonomy"] == expected


def test_chaos_hub_timeout_fails_closed(monkeypatch):
    cfg = _load_cfg()
    def _timeout(req, timeout=0):
        raise socket.timeout("timed out")
    monkeypatch.setattr(rd.urllib.request, "urlopen", _timeout)
    client = rd.HubClient("https://hub.example.invalid", "tok", cfg)
    report = rd.run_reset(cfg, dry_run=True, confirm=False, cmd_runner=FakeGitHubRunner(), hub_client=client)
    assert report["status"] == "FAIL" and report["errors"][0]["taxonomy"] == "HUB_TIMEOUT"


def test_chaos_gh_nonzero_exit_fails_closed():
    cfg = _load_cfg()
    runner = FakeGitHubRunner(fail_on="gh pr list")
    report = rd.run_reset(cfg, dry_run=True, confirm=False, cmd_runner=runner, hub_client=FakeHubClient(cfg))
    assert report["status"] == "FAIL" and report["errors"][0]["taxonomy"] == "GH_PR_LIST_FAILED"


def test_dual_mode_20_issue_config_and_per_issue_labels():
    cfg = _load_cfg()
    assert len(cfg["completed_issues"]) == 10 and len(cfg["uncompleted_issues"]) == 10
    assert len(cfg["completed_threads"]) == 10 and len(cfg["uncompleted_threads"]) == 10
    issues = _clean_issues(cfg)
    issues[54] = {"number": 54, "state": "closed", "labels": [{"name": "mode:workflow"}]}
    runner = FakeGitHubRunner(issues=issues)
    hub = FakeHubClient(cfg)
    report = rd.run_reset(cfg, dry_run=False, confirm=True, cmd_runner=runner, hub_client=hub)
    assert report["status"] == "PASS"
    assert len(report["steps"]["protect_completed"]["verified_issues"]) == 10
    assert "reopened_issue:#54" in report["steps"]["restore_uncompleted"]["actions"]
    assert "restored_labels:#54" in report["steps"]["restore_uncompleted"]["actions"]
    label_calls = [json.loads(body)["labels"] for cmd, body in runner.mutations if "/issues/54/labels" in " ".join(cmd) and body]
    assert label_calls == [["mode:process", "playbook:feature"]]

