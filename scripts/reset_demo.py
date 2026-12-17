#!/usr/bin/env python3
"""Repeatable fail-closed demo reset for osprey-core pinned to demo-baseline-v1."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable


class ResetError(RuntimeError):
    """Typed fail-closed error carrying a structured taxonomy code."""

    def __init__(self, taxonomy: str, detail: str) -> None:
        super().__init__(detail)
        self.taxonomy = taxonomy
        self.detail = detail


def _elapsed_ms(start: float, cfg: dict[str, Any]) -> int:
    return int(round((time.perf_counter() - start) * int(cfg.get("ms_per_second", 1))))


def load_config(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ResetError("CONFIG_MISSING", f"config file not found: {path}")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ResetError("CONFIG_INVALID", f"failed to parse config: {exc}") from exc
    if not isinstance(doc, dict) or not doc.get("repo") or not doc.get("baseline_tag"):
        raise ResetError("CONFIG_SCHEMA", "config must be an object with repo and baseline_tag")
    return doc


def _default_cmd_runner(cmd: list[str], cwd: Path, timeout: int, stdin_text: str | None = None) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(cmd, cwd=cwd, input=stdin_text, capture_output=True, text=True, timeout=timeout, check=False)
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except subprocess.TimeoutExpired as exc:
        raise ResetError("CMD_TIMEOUT", f"command timed out: {' '.join(cmd)}") from exc
    except OSError as exc:
        raise ResetError("CMD_EXEC_ERROR", f"command failed to start: {exc}") from exc


class HubClient:
    """Minimal stdlib REST client for Scion Hub with fail-closed HTTP taxonomy."""

    def __init__(self, base_url: str, token: str, cfg: dict[str, Any]) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token.strip()
        self.cfg = cfg

    def _classify_http(self, code: int) -> str:
        if code == int(self.cfg["http_unauthorized"]):
            return "HUB_HTTP_401"
        if code == int(self.cfg["http_forbidden"]):
            return "HUB_HTTP_403"
        if code == int(self.cfg["http_not_found"]):
            return "HUB_HTTP_404"
        if code == int(self.cfg["http_rate_limited"]):
            return "HUB_HTTP_429"
        return f"HUB_HTTP_{code}"

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = self.token if self.token.lower().startswith("bearer ") else f"Bearer {self.token}"
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=int(self.cfg["http_timeout_seconds"])) as resp:
                raw, status = resp.read().decode("utf-8", errors="replace"), resp.status
        except urllib.error.HTTPError as exc:
            raise ResetError(self._classify_http(exc.code), f"{method} {path} -> HTTP {exc.code}") from exc
        except (TimeoutError, socket.timeout) as exc:
            raise ResetError("HUB_TIMEOUT", f"{method} {path} timed out") from exc
        except urllib.error.URLError as exc:
            kind = "HUB_TIMEOUT" if isinstance(exc.reason, (TimeoutError, socket.timeout)) else "HUB_NETWORK_ERROR"
            raise ResetError(kind, f"{method} {path} failed: {exc.reason}") from exc
        if not (int(self.cfg["http_ok_min"]) <= status <= int(self.cfg["http_ok_max"])):
            raise ResetError(self._classify_http(status), f"{method} {path} -> HTTP {status}")
        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except ValueError as exc:
            raise ResetError("HUB_INVALID_JSON", f"{method} {path} returned invalid JSON") from exc


def _run_ok(runner: Callable[..., tuple[int, str, str]], cmd: list[str], cwd: Path, timeout: int, taxonomy: str, stdin_text: str | None = None) -> str:
    rc, out, err = runner(cmd, cwd, timeout, stdin_text)
    if rc != 0:
        raise ResetError(taxonomy, f"{' '.join(cmd)} failed (rc={rc}): {err or out}")
    return out


def _matches_prefix(name: str, prefixes: list[str]) -> bool:
    return any(name.startswith(prefix) for prefix in prefixes)


def _step_git_baseline(cfg: dict[str, Any], runner: Callable[..., tuple[int, str, str]], repo_root: Path, confirm: bool, reset_main: bool) -> dict[str, Any]:
    start, timeout = time.perf_counter(), int(cfg["cmd_timeout_seconds"])
    repo, tag, remote, main_branch = cfg["repo"], cfg["baseline_tag"], cfg["remote_name"], cfg["main_branch"]
    prefixes, actions, warnings = list(cfg["demo_branch_prefixes"]), [], []

    rc, tag_sha, _ = runner(shlex.split(f"git rev-parse --verify refs/tags/{tag}^{{commit}}"), repo_root, timeout, None)
    if rc != 0 or not tag_sha:
        rc_rem, rem_out, _ = runner(shlex.split(f"git ls-remote --tags {remote} refs/tags/{tag}"), repo_root, timeout, None)
        if rc_rem != 0 or not rem_out:
            raise ResetError("BASELINE_TAG_MISSING", f"baseline tag {tag} not found locally or on {remote}")
        tag_sha = rem_out.split()[0]

    rc_main, main_sha, _ = runner(shlex.split(f"git rev-parse --verify {remote}/{main_branch}"), repo_root, timeout, None)
    if rc_main == 0 and main_sha and main_sha != tag_sha:
        if reset_main and confirm:
            _run_ok(runner, shlex.split(f"git checkout {main_branch}"), repo_root, timeout, "GIT_RESET_FAILED")
            _run_ok(runner, shlex.split(f"git reset --hard {tag}"), repo_root, timeout, "GIT_RESET_FAILED")
            _run_ok(runner, shlex.split(f"git push --force-with-lease {remote} {main_branch}"), repo_root, timeout, "GIT_RESET_FAILED")
            actions.append(f"reset_main:{tag}")
        elif reset_main:
            actions.append(f"plan_reset_main:{tag}")
        else:
            warnings.append(f"main_ahead_of_baseline:{main_sha}!={tag_sha}")

    pr_cmd = shlex.split(f"gh pr list --repo {repo} --state open --limit {cfg['pr_list_limit']} --json number,headRefName")
    for pr in json.loads(_run_ok(runner, pr_cmd, repo_root, timeout, "GH_PR_LIST_FAILED") or "[]"):
        head, num = str(pr.get("headRefName", "")), pr.get("number")
        if _matches_prefix(head, prefixes):
            if confirm:
                _run_ok(runner, shlex.split(f"gh pr close {num} --repo {repo} --delete-branch"), repo_root, timeout, "GH_PR_CLOSE_FAILED")
                actions.append(f"closed_pr:#{num}:{head}")
            else:
                actions.append(f"plan_close_pr:#{num}:{head}")

    for br in json.loads(_run_ok(runner, shlex.split(f"gh api repos/{repo}/branches --paginate"), repo_root, timeout, "GH_BRANCH_LIST_FAILED") or "[]"):
        bname = str(br.get("name", ""))
        if _matches_prefix(bname, prefixes):
            if confirm:
                encoded = urllib.parse.quote(bname, safe="")
                _run_ok(runner, shlex.split(f"gh api -X DELETE repos/{repo}/git/refs/heads/{encoded}"), repo_root, timeout, "GH_BRANCH_DELETE_FAILED")
                actions.append(f"deleted_remote_branch:{bname}")
            else:
                actions.append(f"plan_delete_remote_branch:{bname}")

    local_raw = _run_ok(runner, shlex.split("git branch --format=%(refname:short)"), repo_root, timeout, "GIT_BRANCH_LIST_FAILED")
    for bname in [line.strip() for line in local_raw.splitlines() if line.strip()]:
        if _matches_prefix(bname, prefixes):
            if confirm:
                _run_ok(runner, shlex.split(f"git branch -D {bname}"), repo_root, timeout, "GIT_BRANCH_DELETE_FAILED")
                actions.append(f"deleted_local_branch:{bname}")
            else:
                actions.append(f"plan_delete_local_branch:{bname}")

    return {"status": "PASS", "baseline_tag": tag, "baseline_sha": tag_sha, "actions": actions, "warnings": warnings, "latency_ms": _elapsed_ms(start, cfg)}


def _step_protect_completed(cfg: dict[str, Any], runner: Callable[..., tuple[int, str, str]], repo_root: Path) -> dict[str, Any]:
    start, timeout, repo = time.perf_counter(), int(cfg["cmd_timeout_seconds"]), cfg["repo"]
    default_stages = set(cfg["completed_stage_labels"])
    per_issue = cfg.get("completed_issue_required_labels") or {}
    verified = []
    for num in cfg["completed_issues"]:
        issue = json.loads(_run_ok(runner, shlex.split(f"gh api repos/{repo}/issues/{num}"), repo_root, timeout, "GH_ISSUE_GET_FAILED"))
        state = str(issue.get("state", "")).lower()
        labels = {str(lbl.get("name", "")) for lbl in issue.get("labels", [])}
        required = set(per_issue.get(str(num), default_stages))
        missing = sorted(required - labels)
        if state != "closed" or missing:
            raise ResetError("COMPLETED_ISSUE_TAMPERED", f"issue #{num} state={state} missing_labels={missing}")
        verified.append(int(num))
    return {"status": "PASS", "verified_issues": verified, "latency_ms": _elapsed_ms(start, cfg)}


def _step_restore_uncompleted(cfg: dict[str, Any], runner: Callable[..., tuple[int, str, str]], repo_root: Path, confirm: bool) -> dict[str, Any]:
    start, timeout, repo = time.perf_counter(), int(cfg["cmd_timeout_seconds"]), cfg["repo"]
    default_labels = list(cfg["uncompleted_default_labels"])
    per_issue = cfg.get("uncompleted_issue_labels") or {}
    actions: list[str] = []
    for num in cfg["uncompleted_issues"]:
        target_labels = list(per_issue.get(str(num), default_labels))
        target_set = set(target_labels)
        issue = json.loads(_run_ok(runner, shlex.split(f"gh api repos/{repo}/issues/{num}"), repo_root, timeout, "GH_ISSUE_GET_FAILED"))
        if str(issue.get("state", "")).lower() != "open":
            if confirm:
                _run_ok(runner, shlex.split(f"gh issue reopen {num} --repo {repo}"), repo_root, timeout, "GH_ISSUE_REOPEN_FAILED")
                actions.append(f"reopened_issue:#{num}")
            else:
                actions.append(f"plan_reopen_issue:#{num}")
        comments = json.loads(_run_ok(runner, shlex.split(f"gh api repos/{repo}/issues/{num}/comments --paginate"), repo_root, timeout, "GH_COMMENTS_LIST_FAILED") or "[]")
        for comment in comments:
            cid = comment.get("id")
            if confirm:
                _run_ok(runner, shlex.split(f"gh api -X DELETE repos/{repo}/issues/comments/{cid}"), repo_root, timeout, "GH_COMMENT_DELETE_FAILED")
                actions.append(f"deleted_comment:#{num}:{cid}")
            else:
                actions.append(f"plan_delete_comment:#{num}:{cid}")
        current_labels = {str(lbl.get("name", "")) for lbl in issue.get("labels", [])}
        if current_labels != target_set:
            if confirm:
                _run_ok(runner, shlex.split(f"gh api -X PUT repos/{repo}/issues/{num}/labels --input -"), repo_root, timeout, "GH_LABELS_SET_FAILED", stdin_text=json.dumps({"labels": target_labels}))
                actions.append(f"restored_labels:#{num}")
            else:
                actions.append(f"plan_restore_labels:#{num}")
    return {"status": "PASS", "actions": actions, "latency_ms": _elapsed_ms(start, cfg)}


def _resolve_project_id(hub: HubClient, slug: str) -> str:
    doc = hub.request("GET", "/api/v1/projects")
    projects = doc.get("projects", doc) if isinstance(doc, dict) else doc
    for proj in projects if isinstance(projects, list) else []:
        if (proj.get("slug") == slug or proj.get("name") == slug) and proj.get("id"):
            return str(proj["id"])
    raise ResetError("HUB_PROJECT_NOT_FOUND", f"Hub project not found: {slug}")


def _thread_message_count(hub: HubClient, thread: dict[str, Any]) -> int:
    hint = int(thread["messageCount"]) if isinstance(thread.get("messageCount"), int) else 0
    doc = hub.request("GET", f"/api/v1/chat/conversations/{thread.get('id', '')}/messages?limit=1")
    msgs = doc.get("messages", doc) if isinstance(doc, dict) else doc
    msg_len = len(msgs) if isinstance(msgs, list) else 0
    total = int(doc["totalCount"]) if isinstance(doc, dict) and isinstance(doc.get("totalCount"), int) else 0
    return max(hint, total, msg_len)


def _step_hub_threads(cfg: dict[str, Any], hub: HubClient, project_id: str, confirm: bool) -> dict[str, Any]:
    start = time.perf_counter()
    doc = hub.request("GET", f"/api/v1/chat/spaces/{project_id}/threads")
    threads = doc.get("threads", doc) if isinstance(doc, dict) else doc
    by_name = {str(t.get("name", "")): t for t in (threads if isinstance(threads, list) else [])}
    actions: list[str] = []

    for name in list(cfg["completed_threads"]) + list(cfg["preserved_factory_threads"]):
        if name not in by_name:
            if confirm:
                hub.request("POST", f"/api/v1/chat/spaces/{project_id}/threads", {"name": name})
                actions.append(f"created_preserved_thread:{name}")
            else:
                actions.append(f"plan_create_preserved_thread:{name}")

    for name in cfg["uncompleted_threads"]:
        existing = by_name.get(name)
        if existing is None:
            if confirm:
                hub.request("POST", f"/api/v1/chat/spaces/{project_id}/threads", {"name": name})
                actions.append(f"created_uncompleted_thread:{name}")
            else:
                actions.append(f"plan_create_uncompleted_thread:{name}")
            continue
        msg_count = _thread_message_count(hub, existing)
        if msg_count > 0:
            if confirm:
                hub.request("DELETE", f"/api/v1/chat/topics/{existing.get('id', '')}")
                hub.request("POST", f"/api/v1/chat/spaces/{project_id}/threads", {"name": name})
                actions.append(f"recreated_thread:{name}:cleared={msg_count}")
            else:
                actions.append(f"plan_recreate_thread:{name}:messages={msg_count}")
    return {"status": "PASS", "actions": actions, "latency_ms": _elapsed_ms(start, cfg)}


def _step_runtime_hygiene(cfg: dict[str, Any], hub: HubClient, project_id: str, confirm: bool) -> dict[str, Any]:
    start = time.perf_counter()
    doc = hub.request("GET", f"/api/v1/agents?projectId={project_id}")
    agents = doc.get("agents", doc) if isinstance(doc, dict) else doc
    agent_list = agents if isinstance(agents, list) else []
    protected = set(cfg["protected_agents"])
    prefixes = list(cfg.get("ephemeral_agent_prefixes", cfg["demo_branch_prefixes"]))
    running_phase, actions = str(cfg["running_phase"]).lower(), []
    by_name = {str(a.get("name") or a.get("slug") or ""): a for a in agent_list}
    for pname in sorted(protected):
        agent = by_name.get(pname)
        phase = str((agent or {}).get("phase") or (agent or {}).get("status") or "").lower()
        if agent is None or phase != running_phase:
            raise ResetError("PROTECTED_AGENT_NOT_RUNNING", f"protected agent {pname} phase={phase or 'missing'}")
    for agent in agent_list:
        aname, aid = str(agent.get("name") or agent.get("slug") or ""), str(agent.get("id", ""))
        if aname in protected or not aid or not _matches_prefix(aname, prefixes):
            continue
        if confirm:
            hub.request("DELETE", f"/api/v1/agents/{aid}")
            actions.append(f"removed_ephemeral_agent:{aname}")
        else:
            actions.append(f"plan_remove_ephemeral_agent:{aname}")
    return {"status": "PASS", "protected_verified": sorted(protected), "actions": actions, "latency_ms": _elapsed_ms(start, cfg)}


def run_reset(
    cfg: dict[str, Any],
    *,
    dry_run: bool,
    confirm: bool,
    reset_main: bool = False,
    skip_hub: bool = False,
    hub_url: str | None = None,
    hub_token: str | None = None,
    repo_root: Path | None = None,
    cmd_runner: Callable[..., tuple[int, str, str]] | None = None,
    hub_client: HubClient | None = None,
) -> dict[str, Any]:
    start, trace_id = time.perf_counter(), uuid.uuid4().hex
    root = repo_root or Path(__file__).resolve().parent.parent
    runner = cmd_runner or _default_cmd_runner
    mode = "dry-run" if dry_run else ("execute" if confirm else "refused")
    report: dict[str, Any] = {"trace_id": trace_id, "mode": mode, "repo": cfg["repo"], "steps": {}, "errors": [], "status": "FAIL"}
    try:
        if dry_run and confirm:
            raise ResetError("CONFIRM_CONFLICT", "cannot combine --dry-run and --confirm")
        if not dry_run and not confirm:
            raise ResetError("CONFIRM_REQUIRED", "pass --dry-run to preview or --confirm to mutate")
        report["steps"]["git_baseline"] = _step_git_baseline(cfg, runner, root, confirm, reset_main)
        report["steps"]["protect_completed"] = _step_protect_completed(cfg, runner, root)
        report["steps"]["restore_uncompleted"] = _step_restore_uncompleted(cfg, runner, root, confirm)
        if skip_hub:
            report["steps"]["hub_threads"] = {"status": "SKIPPED", "latency_ms": 0}
            report["steps"]["runtime_hygiene"] = {"status": "SKIPPED", "latency_ms": 0}
        else:
            client = hub_client
            if client is None:
                url = (hub_url or os.environ.get(cfg["hub_url_env"], "")).strip()
                tok = (hub_token or os.environ.get(cfg["hub_token_env"], "")).strip()
                if not url or not tok:
                    raise ResetError("HUB_CONFIG_MISSING", f"set {cfg['hub_url_env']} and {cfg['hub_token_env']} or pass --skip-hub")
                client = HubClient(url, tok, cfg)
            project_id = _resolve_project_id(client, cfg["project_slug"])
            report["steps"]["hub_threads"] = _step_hub_threads(cfg, client, project_id, confirm)
            report["steps"]["runtime_hygiene"] = _step_runtime_hygiene(cfg, client, project_id, confirm)
        report["status"] = "PASS"
    except ResetError as exc:
        report["errors"].append({"taxonomy": exc.taxonomy, "detail": exc.detail})
        report["status"] = "FAIL"
    report["latency_ms"] = _elapsed_ms(start, cfg)
    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Repeatable fail-closed demo reset for osprey-core.")
    parser.add_argument("--config", default="config/demo_reset.json")
    parser.add_argument("--project", default=None)
    parser.add_argument("--baseline-tag", default=None)
    parser.add_argument("--hub-url", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--confirm", action="store_true")
    parser.add_argument("--reset-main", action="store_true")
    parser.add_argument("--skip-hub", action="store_true")
    parser.add_argument("--json", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args, start = parse_args(argv), time.perf_counter()
    try:
        cfg = load_config(Path(args.config))
    except ResetError as exc:
        print(json.dumps({"trace_id": uuid.uuid4().hex, "status": "FAIL", "errors": [{"taxonomy": exc.taxonomy, "detail": exc.detail}]}))
        return 1
    if args.project:
        cfg["project_slug"] = args.project
    if args.baseline_tag:
        cfg["baseline_tag"] = args.baseline_tag
    report = run_reset(cfg, dry_run=args.dry_run, confirm=args.confirm, reset_main=args.reset_main, skip_hub=args.skip_hub, hub_url=args.hub_url)
    report["total_wall_ms"] = _elapsed_ms(start, cfg)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
