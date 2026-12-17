"""3-part test triad (happy path, edge cases, chaos/fail-closed) for scripts/policy_check.py."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.config_store import REPO_ROOT
from app.receipts import sign
from scripts import policy_check

TEST_HMAC_KEY = "osprey-core-test-hmac-key-0123456789abcdef"
HEAD_SHA = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
POLICY_PATH = REPO_ROOT / "config" / "golden_process_policy.json"
SCRIPT_PATH = REPO_ROOT / "scripts" / "policy_check.py"


def _make_receipt(receipt_type: str, head_sha: str = HEAD_SHA, verdict: str = "PASS", key: str = TEST_HMAC_KEY) -> dict:
    body = {
        "receipt_type": receipt_type,
        "verdict": verdict,
        "head_sha": head_sha,
        "actor": f"actor-{receipt_type}",
        "issued_at": "2026-12-17T18:00:00Z",
    }
    return {"receipt": body, "signature": sign(key.encode("utf-8"), body)}


def _build_packet(
    playbook: str = "feature",
    labels: list[str] | None = None,
    receipt_types: list[str] | None = None,
    head_sha: str = HEAD_SHA,
    postmortem_present: bool = False,
) -> dict:
    golden = policy_check.load_golden_policy(POLICY_PATH)
    effective_labels = labels if labels is not None else ["mode:process"]
    req = receipt_types if receipt_types is not None else policy_check.compute_effective_receipts(golden, playbook, effective_labels)
    receipts = [
        _make_receipt(rt, head_sha=head_sha, verdict="APPROVED" if rt == "human_release_approval" else "PASS")
        for rt in req
    ]
    return {
        "issue": {
            "number": 42,
            "playbook": playbook,
            "rationale": f"Selected {playbook} playbook for issue #42.",
            "labels": effective_labels,
        },
        "pr": {
            "number": 101,
            "author": "core-api-builder",
            "reviewer": "core-reviewer-opus",
            "review_verdict": "APPROVED",
            "review_commit_sha": head_sha,
            "head_sha": head_sha,
        },
        "tests": {"status": "PASS", "passed": 50, "failed": 0},
        "hygiene": {
            "lint_clean": True,
            "ast_clean": True,
            "changed_texts": ["def hello():\n    return 'ok'\n"],
            "max_changed_file_loc": 180,
            "postmortem_present": postmortem_present,
        },
        "receipts": receipts,
        "execution": {"strikes": 0, "models_used": ["Gemini 4 Neon (High)", "claude-opus-5-5@default"]},
    }


def _run_cli(args: list[str], env: dict[str, str] | None = None) -> tuple[int, dict]:
    run_env = {**os.environ, "AUDIT_HMAC_KEY": TEST_HMAC_KEY}
    if env is not None:
        run_env = env
    proc = subprocess.run([sys.executable, str(SCRIPT_PATH), *args], capture_output=True, text=True, env=run_env, cwd=REPO_ROOT)
    return proc.returncode, json.loads(proc.stdout)


# --- 1. Happy Path: all 5 playbooks pass with valid signed boundary receipts ---


@pytest.mark.parametrize("playbook", ["feature", "hotfix", "sre-incident", "ui-polish", "refactor"])
def test_happy_path_all_five_playbooks_pass(playbook, tmp_path):
    pkt = _build_packet(playbook=playbook, postmortem_present=(playbook == "sre-incident"))
    pkt_file = tmp_path / f"{playbook}.json"
    pkt_file.write_text(json.dumps(pkt), encoding="utf-8")

    rc, report = _run_cli(["--packet", str(pkt_file), "--format", "json"])
    assert rc == 0, report
    assert report["status"] == "PASS"
    assert report["playbook"] == playbook
    assert report["failures"] == []
    assert isinstance(report["trace_id"], str) and len(report["trace_id"]) == 16
    assert isinstance(report["latency_ms"], int) and report["latency_ms"] >= 0
    assert all(check["ok"] is True for check in report["checks"].values())
    assert len(report["checks"]) == 6


def test_happy_path_split_json_flags_and_monotonic_tightening(tmp_path):
    pkt = _build_packet(playbook="feature", receipt_types=["qa_verdict", "security_audit", "human_release_approval"])
    issue_p = tmp_path / "issue.json"
    pr_p = tmp_path / "pr.json"
    rec_p = tmp_path / "receipts.json"
    base_p = tmp_path / "base.json"
    local_p = tmp_path / "local_policy.json"

    issue_p.write_text(json.dumps(pkt["issue"]), encoding="utf-8")
    pr_p.write_text(json.dumps(pkt["pr"]), encoding="utf-8")
    rec_p.write_text(json.dumps(pkt["receipts"]), encoding="utf-8")
    base_p.write_text(json.dumps({"tests": pkt["tests"], "hygiene": pkt["hygiene"], "execution": pkt["execution"]}), encoding="utf-8")
    local_p.write_text(json.dumps({
        "max_file_loc": 350,
        "playbooks": {"feature": {"required_receipts": ["qa_verdict", "human_release_approval", "security_audit"], "max_strikes": 2}},
    }), encoding="utf-8")

    rc, report = _run_cli([
        "--packet", str(base_p),
        "--issue-json", str(issue_p),
        "--pr-json", str(pr_p),
        "--receipts-json", str(rec_p),
        "--local-policy", str(local_p),
    ])
    assert rc == 0, report
    assert report["status"] == "PASS"
    assert "security_audit" in report["effective_required_receipts"]


def test_golden_policy_and_playbooks_exist_on_disk():
    golden = policy_check.load_golden_policy(POLICY_PATH)
    assert golden["schema_version"] == "1.0.0"
    assert golden["policy_version"] == "v1.0.0"
    assert golden["monotonic_inheritance"] is True
    assert set(golden["playbooks"]) == {"feature", "hotfix", "sre-incident", "ui-polish", "refactor"}
    for name, pb in golden["playbooks"].items():
        assert (REPO_ROOT / pb["path"]).is_file(), name
    assert (REPO_ROOT / "PROCESS.md").is_file()


# --- 2. Edge Cases: separation of duties, stale SHA, ratchet, monotonic floor, HMAC, postmortem, strikes ---


def test_self_approval_rejected():
    golden = policy_check.load_golden_policy(POLICY_PATH)
    pkt = _build_packet("feature")
    pkt["pr"]["reviewer"] = pkt["pr"]["author"]
    report = policy_check.evaluate_packet(pkt, golden, {"AUDIT_HMAC_KEY": TEST_HMAC_KEY})
    assert report["status"] == "FAIL"
    assert report["checks"]["separation_of_duties"]["ok"] is False


def test_stale_commit_sha_in_review_and_receipt_rejected():
    golden = policy_check.load_golden_policy(POLICY_PATH)
    pkt = _build_packet("feature")
    pkt["pr"]["review_commit_sha"] = "deadbeef" * 5
    pkt["receipts"][0] = _make_receipt("qa_verdict", head_sha="deadbeef" * 5)
    report = policy_check.evaluate_packet(pkt, golden, {"AUDIT_HMAC_KEY": TEST_HMAC_KEY})
    assert report["status"] == "FAIL"
    assert report["checks"]["separation_of_duties"]["ok"] is False
    assert report["checks"]["trust_boundary_receipts"]["ok"] is False


def test_missing_required_receipt_rejected():
    golden = policy_check.load_golden_policy(POLICY_PATH)
    pkt = _build_packet("hotfix", receipt_types=["qa_verdict", "human_release_approval"])
    report = policy_check.evaluate_packet(pkt, golden, {"AUDIT_HMAC_KEY": TEST_HMAC_KEY})
    assert report["status"] == "FAIL"
    assert "prod_deploy" in report["checks"]["trust_boundary_receipts"]["detail"]


def test_ratchet_label_elevates_required_receipts_and_rejects_if_missing():
    golden = policy_check.load_golden_policy(POLICY_PATH)
    pkt = _build_packet("feature", labels=["mode:process", "policy:strict"], receipt_types=["qa_verdict", "human_release_approval"])
    report = policy_check.evaluate_packet(pkt, golden, {"AUDIT_HMAC_KEY": TEST_HMAC_KEY})
    assert report["status"] == "FAIL"
    assert "security_audit" in report["effective_required_receipts"]
    assert report["checks"]["trust_boundary_receipts"]["ok"] is False

    pkt_ok = _build_packet("feature", labels=["mode:process", "policy:strict"])
    report_ok = policy_check.evaluate_packet(pkt_ok, golden, {"AUDIT_HMAC_KEY": TEST_HMAC_KEY})
    assert report_ok["status"] == "PASS"


@pytest.mark.parametrize("bad_override", [
    {"max_file_loc": 500},
    {"monotonic_inheritance": False},
    {"strictness_ratchet_labels": ["policy:strict"]},
    {"trust_boundary_receipts": ["qa_verdict"]},
    {"playbooks": {"feature": {"requires_independent_reviewer": False}}},
    {"playbooks": {"feature": {"required_receipts": ["qa_verdict"]}}},
    {"playbooks": {"feature": {"max_strikes": 5}}},
    {"playbooks": {"sre-incident": {"requires_postmortem": False}}},
    {"banned_models": ["auto"]},
    {"forbidden_patterns": []},
])
def test_monotonic_local_override_relaxation_fails_closed(bad_override):
    golden = policy_check.load_golden_policy(POLICY_PATH)
    pkt = _build_packet("feature")
    report = policy_check.evaluate_packet(pkt, golden, {"AUDIT_HMAC_KEY": TEST_HMAC_KEY}, local_override=bad_override)
    assert report["status"] == "FAIL"
    assert report["checks"]["monotonic_policy_floor"]["ok"] is False
    assert any(f["code"] == "POLICY_FLOOR_RELAXATION_DENIED" for f in report["failures"])


def test_tampered_hmac_signature_fails_closed():
    golden = policy_check.load_golden_policy(POLICY_PATH)
    pkt = _build_packet("feature")
    tampered = copy.deepcopy(pkt)
    tampered["receipts"][0]["receipt"]["actor"] = "forged-actor"
    report = policy_check.evaluate_packet(tampered, golden, {"AUDIT_HMAC_KEY": TEST_HMAC_KEY})
    assert report["status"] == "FAIL"
    assert report["checks"]["trust_boundary_receipts"]["ok"] is False
    assert "invalid HMAC-SHA256 signature" in report["checks"]["trust_boundary_receipts"]["detail"]


def test_sre_incident_missing_postmortem_fails_closed():
    golden = policy_check.load_golden_policy(POLICY_PATH)
    pkt = _build_packet("sre-incident", postmortem_present=False)
    report = policy_check.evaluate_packet(pkt, golden, {"AUDIT_HMAC_KEY": TEST_HMAC_KEY})
    assert report["status"] == "FAIL"
    assert report["checks"]["tests_and_hygiene"]["ok"] is False
    assert "postmortem" in report["checks"]["tests_and_hygiene"]["detail"]


def test_strikes_exceeding_max_and_banned_model_fail_closed():
    golden = policy_check.load_golden_policy(POLICY_PATH)
    pkt = _build_packet("feature")
    pkt["execution"]["strikes"] = 4
    report = policy_check.evaluate_packet(pkt, golden, {"AUDIT_HMAC_KEY": TEST_HMAC_KEY})
    assert report["status"] == "FAIL"
    assert report["checks"]["bounded_execution"]["ok"] is False

    pkt_model = _build_packet("feature")
    pkt_model["execution"]["models_used"] = ["auto"]
    report_model = policy_check.evaluate_packet(pkt_model, golden, {"AUDIT_HMAC_KEY": TEST_HMAC_KEY})
    assert report_model["status"] == "FAIL"
    assert "banned model" in report_model["checks"]["bounded_execution"]["detail"]


def test_secret_pattern_hit_fails_closed():
    golden = policy_check.load_golden_policy(POLICY_PATH)
    pkt = _build_packet("feature")
    pkt["hygiene"]["changed_texts"] = ["-----BEGIN " + "RSA PRIVATE " + "KEY-----\n"]
    report = policy_check.evaluate_packet(pkt, golden, {"AUDIT_HMAC_KEY": TEST_HMAC_KEY})
    assert report["status"] == "FAIL"
    assert "private_key_header" in report["checks"]["tests_and_hygiene"]["detail"]


# --- 3. Chaos / Fail-Closed: malformed JSON, missing key, missing config, empty packet ---


def test_chaos_malformed_json_exits_nonzero_with_structured_fail(tmp_path):
    bad = tmp_path / "broken.json"
    bad.write_text("{not valid json", encoding="utf-8")
    rc, report = _run_cli(["--packet", str(bad)])
    assert rc == 1
    assert report["status"] == "FAIL"
    assert report["failures"][0]["code"] == "INVALID_INPUT"


def test_chaos_missing_hmac_key_fails_closed(tmp_path):
    pkt_file = tmp_path / "pkt.json"
    pkt_file.write_text(json.dumps(_build_packet("feature")), encoding="utf-8")
    clean_env = {k: v for k, v in os.environ.items() if k != "AUDIT_HMAC_KEY"}
    rc, report = _run_cli(["--packet", str(pkt_file)], env=clean_env)
    assert rc == 1
    assert report["status"] == "FAIL"
    assert any(f["code"] == "MISSING_HMAC_KEY" for f in report["failures"])


def test_chaos_missing_config_file_fails_closed(tmp_path):
    pkt_file = tmp_path / "pkt.json"
    pkt_file.write_text(json.dumps(_build_packet("feature")), encoding="utf-8")
    rc, report = _run_cli(["--packet", str(pkt_file), "--policy", str(tmp_path / "nope.json")])
    assert rc == 1
    assert report["status"] == "FAIL"
    assert report["failures"][0]["code"] == "CONFIG_ERROR"


def test_chaos_empty_packet_fails_closed(tmp_path):
    pkt_file = tmp_path / "empty.json"
    pkt_file.write_text("{}", encoding="utf-8")
    rc, report = _run_cli(["--packet", str(pkt_file)])
    assert rc == 1
    assert report["status"] == "FAIL"
    assert any(f["code"] == "INVALID_INPUT" for f in report["failures"])


def test_hotfix_normalizes_whitespace_in_playbook_and_labels():
    golden = policy_check.load_golden_policy(POLICY_PATH)
    pkt = _build_packet("hotfix", labels=[" ", "policy:strict "])
    pkt["issue"]["playbook"] = "  hotfix  "
    report = policy_check.evaluate_packet(pkt, golden, {"AUDIT_HMAC_KEY": TEST_HMAC_KEY})
    assert report["playbook"] == "hotfix"
    assert "security_audit" in report["effective_required_receipts"]
    assert report["status"] == "PASS"


def test_refactor_normalize_labels_characterization():
    assert policy_check._normalize_labels(None) == []
    assert policy_check._normalize_labels("not-a-list") == []
    assert policy_check._normalize_labels([" ", "policy:strict ", "policy:strict", 42, "type:security"]) == [
        "policy:strict",
        "type:security",
    ]


