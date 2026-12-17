#!/usr/bin/env python3
"""Deterministic merge-time outcome gate for the Barbell Model (PROCESS.md).

Evaluates a PR/issue delivery packet against config/golden_process_policy.json
(with optional monotonic strictness-only local override) and verifies canonical
HMAC-SHA256 trust-boundary receipts via app.receipts. Exits 0 only on PASS.
"""

from __future__ import annotations

import argparse
import copy
import hmac
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Mapping

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config_store import REPO_ROOT  # noqa: E402
from app.errors import AuditKeyError  # noqa: E402
from app.receipts import load_key, sign  # noqa: E402

DEFAULT_POLICY_REL = "config/golden_process_policy.json"
PASS = "PASS"
FAIL = "FAIL"
BOOL_FLOOR_KEYS = ("requires_tests", "requires_independent_reviewer", "requires_linked_issue")


class PolicyCheckError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _read_json_file(path: Path, code: str) -> Any:
    if not path.is_file():
        raise PolicyCheckError(code, f"file not found: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PolicyCheckError(code, f"invalid JSON in {path}: {exc}") from exc


def load_golden_policy(policy_path: Path) -> dict[str, Any]:
    doc = _read_json_file(policy_path, "CONFIG_ERROR")
    if not isinstance(doc, dict) or not isinstance(doc.get("playbooks"), dict):
        raise PolicyCheckError("CONFIG_ERROR", "golden policy must be a JSON object with playbooks")
    return doc


def _merge_str_list(base: list[str], override: Any, field: str, deny: str) -> list[str]:
    if not isinstance(override, list) or not all(isinstance(x, str) and x.strip() for x in override):
        raise PolicyCheckError(deny, f"{field} override must be a list of non-empty strings")
    missing = [item for item in base if item not in override]
    if missing:
        raise PolicyCheckError(deny, f"cannot remove {field} floor entries: {missing}")
    return list(dict.fromkeys([*base, *override]))


def _merge_playbook(name: str, base_pb: Mapping[str, Any], ov_pb: Any, deny: str) -> dict[str, Any]:
    if not isinstance(ov_pb, dict):
        raise PolicyCheckError(deny, f"playbook {name} override must be an object")
    merged = copy.deepcopy(dict(base_pb))
    if "required_receipts" in ov_pb:
        merged["required_receipts"] = _merge_str_list(
            list(base_pb["required_receipts"]), ov_pb["required_receipts"], f"playbooks.{name}.required_receipts", deny
        )
    for flag in (*BOOL_FLOOR_KEYS, "requires_postmortem"):
        if flag in ov_pb:
            if not isinstance(ov_pb[flag], bool):
                raise PolicyCheckError(deny, f"playbooks.{name}.{flag} must be boolean")
            if base_pb.get(flag) is True and ov_pb[flag] is False:
                raise PolicyCheckError(deny, f"cannot relax playbooks.{name}.{flag} from true to false")
            merged[flag] = ov_pb[flag]
    for cap in ("max_strikes", "budget_warn_pct"):
        if cap in ov_pb:
            val = ov_pb[cap]
            if not _is_int(val) or val <= 0 or val > base_pb[cap]:
                raise PolicyCheckError(deny, f"cannot relax playbooks.{name}.{cap} above {base_pb[cap]}")
            merged[cap] = val
    return merged


def apply_local_override(golden: Mapping[str, Any], override: Any) -> dict[str, Any]:
    deny = golden["error_codes"]["policy_floor_relaxation_denied"]
    if not isinstance(override, dict):
        raise PolicyCheckError(deny, "local policy override must be a JSON object")
    eff = copy.deepcopy(dict(golden))
    if "monotonic_inheritance" in override and override["monotonic_inheritance"] is not True:
        raise PolicyCheckError(deny, "cannot disable monotonic_inheritance")
    if "max_file_loc" in override:
        val = override["max_file_loc"]
        if not _is_int(val) or val <= 0 or val > golden["max_file_loc"]:
            raise PolicyCheckError(deny, f"cannot raise max_file_loc above {golden['max_file_loc']}")
        eff["max_file_loc"] = val
    for key in ("trust_boundary_receipts", "strictness_ratchet_labels", "banned_models"):
        if key in override:
            eff[key] = _merge_str_list(list(golden[key]), override[key], key, deny)
    if "ratchet_added_receipts" in override:
        ov_map = override["ratchet_added_receipts"]
        if not isinstance(ov_map, dict):
            raise PolicyCheckError(deny, "ratchet_added_receipts override must be an object")
        for label, base_reqs in golden["ratchet_added_receipts"].items():
            if label in ov_map:
                eff["ratchet_added_receipts"][label] = _merge_str_list(
                    list(base_reqs), ov_map[label], f"ratchet_added_receipts.{label}", deny
                )
        for label, extra in ov_map.items():
            if label not in eff["ratchet_added_receipts"]:
                eff["ratchet_added_receipts"][label] = _merge_str_list([], extra, f"ratchet_added_receipts.{label}", deny)
    if "forbidden_patterns" in override:
        ov_pats = override["forbidden_patterns"]
        if not isinstance(ov_pats, list) or not all(isinstance(p, dict) and "id" in p and "regex" in p for p in ov_pats):
            raise PolicyCheckError(deny, "forbidden_patterns override must be a list of {id, regex}")
        ov_ids = {p["id"] for p in ov_pats}
        missing_ids = [p["id"] for p in golden["forbidden_patterns"] if p["id"] not in ov_ids]
        if missing_ids:
            raise PolicyCheckError(deny, f"cannot remove forbidden_patterns floor entries: {missing_ids}")
        eff["forbidden_patterns"] = copy.deepcopy(ov_pats)
    if "playbooks" in override:
        ov_pbs = override["playbooks"]
        if not isinstance(ov_pbs, dict):
            raise PolicyCheckError(deny, "playbooks override must be an object")
        for name, base_pb in golden["playbooks"].items():
            if name in ov_pbs:
                eff["playbooks"][name] = _merge_playbook(name, base_pb, ov_pbs[name], deny)
    return eff


def _normalize_labels(raw_labels: Any) -> list[str]:
    if not isinstance(raw_labels, list):
        return []
    return list(dict.fromkeys(x.strip() for x in raw_labels if isinstance(x, str) and x.strip()))


def compute_effective_receipts(policy: Mapping[str, Any], playbook_name: str, labels: list[str]) -> list[str]:
    pb = policy["playbooks"].get(playbook_name)
    if not isinstance(pb, dict):
        return []
    required = list(pb.get("required_receipts", []))
    ratchet_set = set(policy.get("strictness_ratchet_labels", []))
    ratchet_map = policy.get("ratchet_added_receipts", {})
    for label in _normalize_labels(labels):
        if label in ratchet_set:
            for rec in ratchet_map.get(label, []):
                if rec not in required:
                    required.append(rec)
    return required


def _check_linked_issue(packet: Mapping[str, Any], policy: Mapping[str, Any]) -> tuple[bool, str, str]:
    issue = packet.get("issue") if isinstance(packet.get("issue"), dict) else {}
    num = issue.get("number")
    playbook = issue.get("playbook", packet.get("playbook"))
    rationale = issue.get("rationale", packet.get("rationale"))
    if not _is_int(num) or num <= 0:
        return False, "missing or invalid linked issue number", str(playbook or "")
    if isinstance(playbook, str):
        playbook = playbook.strip()
    if not isinstance(playbook, str) or playbook not in policy["playbooks"]:
        return False, f"unknown or missing playbook: {playbook!r}", str(playbook or "")
    if not isinstance(rationale, str) or not rationale.strip():
        return False, "missing non-empty playbook selection rationale", playbook
    return True, f"issue #{num} linked with playbook '{playbook}'", playbook


def _check_separation_of_duties(packet: Mapping[str, Any], pb_cfg: Mapping[str, Any], policy: Mapping[str, Any]) -> tuple[bool, str]:
    pr = packet.get("pr") if isinstance(packet.get("pr"), dict) else {}
    head_sha = pr.get("head_sha", packet.get("head_sha"))
    author, reviewer = pr.get("author"), pr.get("reviewer")
    review_sha, verdict = pr.get("review_commit_sha"), pr.get("review_verdict")
    if not isinstance(head_sha, str) or not head_sha.strip():
        return False, "missing PR head_sha"
    if not isinstance(author, str) or not author.strip() or not isinstance(reviewer, str) or not reviewer.strip():
        return False, "missing PR author or independent reviewer"
    if pb_cfg.get("requires_independent_reviewer", True) and author.strip().lower() == reviewer.strip().lower():
        return False, f"self-approval denied: author and reviewer are both '{author}'"
    if review_sha != head_sha:
        return False, f"stale review commit SHA: review={review_sha!r} != head={head_sha!r}"
    if verdict not in policy["accepted_verdicts"]:
        return False, f"review verdict {verdict!r} not in accepted verdicts"
    return True, f"independent reviewer '{reviewer}' approved head_sha {head_sha}"


def _check_tests_and_hygiene(packet: Mapping[str, Any], pb_cfg: Mapping[str, Any], policy: Mapping[str, Any]) -> tuple[bool, str]:
    tests = packet.get("tests") if isinstance(packet.get("tests"), dict) else {}
    hygiene = packet.get("hygiene") if isinstance(packet.get("hygiene"), dict) else {}
    if pb_cfg.get("requires_tests", True):
        passed, failed = tests.get("passed"), tests.get("failed")
        if tests.get("status") != PASS or not _is_int(passed) or not _is_int(failed) or passed <= 0 or failed != 0:
            return False, f"test suite did not pass: status={tests.get('status')!r}, passed={passed!r}, failed={failed!r}"
    if hygiene.get("lint_clean") is not True or hygiene.get("ast_clean") is not True:
        return False, "lint_clean and ast_clean must both be true"
    max_loc = hygiene.get("max_changed_file_loc")
    if max_loc is not None and (not _is_int(max_loc) or max_loc > policy["max_file_loc"]):
        return False, f"changed file LOC {max_loc!r} exceeds cap {policy['max_file_loc']}"
    texts = [t for t in hygiene.get("changed_texts", []) if isinstance(t, str)] if isinstance(hygiene.get("changed_texts"), list) else []
    if isinstance(hygiene.get("diff_text"), str):
        texts.append(hygiene["diff_text"])
    for pat in policy.get("forbidden_patterns", []):
        if any(re.search(pat["regex"], blob) for blob in texts):
            return False, f"forbidden secret pattern matched: {pat['id']}"
    if pb_cfg.get("requires_postmortem", False) and hygiene.get("postmortem_present") is not True:
        return False, "playbook requires a blameless postmortem (postmortem_present must be true)"
    return True, "tests, lint/AST, secret hygiene, LOC cap, and postmortem checks passed"


def _check_receipts(packet: Mapping[str, Any], required: list[str], policy: Mapping[str, Any], key: bytes) -> tuple[bool, str]:
    pr = packet.get("pr") if isinstance(packet.get("pr"), dict) else {}
    head_sha = pr.get("head_sha", packet.get("head_sha"))
    if not isinstance(head_sha, str) or not head_sha.strip():
        return False, "missing head_sha for receipt verification"
    raw_items = packet.get("receipts")
    if not isinstance(raw_items, list):
        return False, "packet receipts must be a list"
    accepted, verified, problems = set(policy["accepted_verdicts"]), set(), []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        body, sig = item.get("receipt"), item.get("signature")
        if not isinstance(body, dict) or not isinstance(sig, str):
            problems.append("malformed receipt entry")
            continue
        rtype = body.get("receipt_type")
        if rtype not in required:
            continue
        try:
            expected_sig = sign(key, body)
        except (TypeError, ValueError) as exc:
            problems.append(f"{rtype}: canonicalization error ({type(exc).__name__})")
            continue
        if not hmac.compare_digest(expected_sig.encode("utf-8"), sig.encode("utf-8")):
            problems.append(f"{rtype}: invalid HMAC-SHA256 signature")
            continue
        if body.get("head_sha") != head_sha:
            problems.append(f"{rtype}: stale head_sha ({body.get('head_sha')!r} != {head_sha!r})")
            continue
        if body.get("verdict") not in accepted:
            problems.append(f"{rtype}: verdict {body.get('verdict')!r} not accepted")
            continue
        verified.add(rtype)
    missing = [req for req in required if req not in verified]
    if missing:
        suffix = f" ({'; '.join(problems)})" if problems else ""
        return False, f"missing or invalid required receipts: {missing}{suffix}"
    return True, f"verified {len(required)} signed trust-boundary receipts for {head_sha}"


def _check_bounded_execution(packet: Mapping[str, Any], pb_cfg: Mapping[str, Any], policy: Mapping[str, Any]) -> tuple[bool, str]:
    exe = packet.get("execution") if isinstance(packet.get("execution"), dict) else {}
    strikes, max_strikes = exe.get("strikes", packet.get("strikes")), pb_cfg["max_strikes"]
    if not _is_int(strikes) or strikes < 0 or strikes > max_strikes:
        return False, f"strikes {strikes!r} outside allowed range 0..{max_strikes}"
    models = exe.get("models_used", packet.get("models_used", []))
    if not isinstance(models, list) or not all(isinstance(m, str) for m in models):
        return False, "models_used must be a list of model strings"
    banned = [b.lower() for b in policy.get("banned_models", [])]
    for model in models:
        low = model.strip().lower()
        if any(low == b or low.startswith(b + "-") or low.startswith(b + "@") for b in banned):
            return False, f"banned model used: {model}"
    return True, f"strikes={strikes}/{max_strikes}, zero banned models"


def evaluate_packet(
    packet: Any,
    golden_policy: Mapping[str, Any],
    environ: Mapping[str, str],
    local_override: Any = None,
    hmac_key_env: str | None = None,
) -> dict[str, Any]:
    start = time.perf_counter()
    tel = golden_policy["telemetry"]
    trace_id = uuid.uuid4().hex[: tel["trace_id_hex_chars"]]
    checks: dict[str, dict[str, Any]] = {}
    failures: list[dict[str, str]] = []
    effective = copy.deepcopy(dict(golden_policy))

    def note(name: str, ok: bool, detail: str, code: str = "CHECK_FAILED") -> None:
        checks[name] = {"ok": ok, "detail": detail}
        if not ok:
            failures.append({"check": name, "code": code, "detail": detail})

    if local_override is not None:
        try:
            effective = apply_local_override(golden_policy, local_override)
            note("monotonic_policy_floor", True, "local policy override preserves golden floor")
        except PolicyCheckError as exc:
            note("monotonic_policy_floor", False, exc.detail, exc.code)
    else:
        note("monotonic_policy_floor", True, "golden platform policy floor active")

    if not isinstance(packet, dict) or not packet:
        note("linked_issue_and_rationale", False, "delivery packet must be a non-empty JSON object", "INVALID_INPUT")
        elapsed = int((time.perf_counter() - start) * tel["ms_per_second"])
        return {"status": FAIL, "trace_id": trace_id, "latency_ms": elapsed, "policy_version": golden_policy["policy_version"],
                "source_ref": golden_policy["source_ref"], "playbook": "", "effective_required_receipts": [],
                "checks": checks, "failures": failures}

    ok_issue, detail_issue, playbook = _check_linked_issue(packet, effective)
    note("linked_issue_and_rationale", ok_issue, detail_issue)
    issue_obj = packet.get("issue") if isinstance(packet.get("issue"), dict) else {}
    labels = issue_obj.get("labels", packet.get("labels", []))
    label_list = _normalize_labels(labels)
    required_receipts = compute_effective_receipts(effective, playbook, label_list) if ok_issue else []
    pb_cfg = effective["playbooks"].get(playbook, {}) if ok_issue else {}

    if ok_issue:
        note("separation_of_duties", *_check_separation_of_duties(packet, pb_cfg, effective))
        note("tests_and_hygiene", *_check_tests_and_hygiene(packet, pb_cfg, effective))
        hmac_cfg = dict(effective["hmac"])
        if hmac_key_env:
            hmac_cfg["key_env_var"] = hmac_key_env
        try:
            key = load_key(hmac_cfg, environ)
            note("trust_boundary_receipts", *_check_receipts(packet, required_receipts, effective, key))
        except AuditKeyError as exc:
            note("trust_boundary_receipts", False, str(exc), effective["error_codes"]["missing_hmac_key"])
        note("bounded_execution", *_check_bounded_execution(packet, pb_cfg, effective))

    elapsed = int((time.perf_counter() - start) * tel["ms_per_second"])
    return {"status": PASS if not failures else FAIL, "trace_id": trace_id, "latency_ms": elapsed,
            "policy_version": effective["policy_version"], "source_ref": effective["source_ref"],
            "playbook": playbook, "effective_required_receipts": required_receipts,
            "checks": checks, "failures": failures}


def _load_packet_from_args(args: argparse.Namespace) -> dict[str, Any]:
    packet: dict[str, Any] = {}
    if args.packet:
        loaded = _read_json_file(Path(args.packet), "INVALID_INPUT")
        if not isinstance(loaded, dict):
            raise PolicyCheckError("INVALID_INPUT", "packet JSON must be an object")
        packet.update(loaded)
    if args.issue_json:
        packet["issue"] = _read_json_file(Path(args.issue_json), "INVALID_INPUT")
    if args.pr_json:
        packet["pr"] = _read_json_file(Path(args.pr_json), "INVALID_INPUT")
    if args.receipts_json:
        packet["receipts"] = _read_json_file(Path(args.receipts_json), "INVALID_INPUT")
    return packet


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Deterministic Barbell Model merge-time policy gate.")
    parser.add_argument("--packet", help="Path to unified delivery packet JSON")
    parser.add_argument("--issue-json", help="Optional path to issue JSON")
    parser.add_argument("--pr-json", help="Optional path to PR JSON")
    parser.add_argument("--receipts-json", help="Optional path to signed receipts JSON")
    parser.add_argument("--policy", default=str(REPO_ROOT / DEFAULT_POLICY_REL), help="Path to golden policy JSON")
    parser.add_argument("--local-policy", help="Optional path to local monotonic policy override JSON")
    parser.add_argument("--hmac-key-env", help="Env var holding HMAC-SHA256 signing key")
    parser.add_argument("--format", choices=("json", "text"), default="json", help="Output format")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    start = time.perf_counter()
    try:
        args = parse_args(argv)
        golden = load_golden_policy(Path(args.policy))
        local_override = None
        if args.local_policy:
            local_override = _read_json_file(Path(args.local_policy), "CONFIG_ERROR")
        else:
            default_local = REPO_ROOT / golden.get("local_override_path", "")
            if golden.get("local_override_path") and default_local.is_file():
                local_override = _read_json_file(default_local, "CONFIG_ERROR")
        packet = _load_packet_from_args(args)
        report = evaluate_packet(packet, golden, os.environ, local_override, args.hmac_key_env)
    except PolicyCheckError as exc:
        empty = ""
        failure = {"check": "loader", "code": exc.code, "detail": exc.detail}
        report = {"status": FAIL, "trace_id": uuid.uuid4().hex, "latency_ms": int(time.perf_counter() - start),
                  "policy_version": empty, "source_ref": empty, "playbook": empty,
                  "effective_required_receipts": [], "checks": {}, "failures": [failure]}
        print(json.dumps(report, sort_keys=True))
        return 1
    if args.format == "text":
        print(f"{report['status']} playbook={report['playbook']} failures={len(report['failures'])}")
    else:
        print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == PASS else 1


if __name__ == "__main__":
    raise SystemExit(main())
