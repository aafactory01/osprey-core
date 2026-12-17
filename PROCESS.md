# PROCESS.md — The Barbell Model Operating System

`PROCESS.md` defines the autonomous, outcome-gated operating model (`mode:process`) for `osprey-core`. It complements `WORKFLOW.md` (`mode:workflow`): rigid step-by-step stage checklists remain available for deterministic release runs, while `PROCESS.md` lets an expert agent team move quickly inside hard mechanical guardrails.

## 1. The Barbell Model

The Barbell Model puts heavy engineering weight at both ends and keeps the middle lightweight:

```mermaid
flowchart LR
  subgraph Left["Left Weight: Mechanical Guardrails"]
    G1["DP-001 PreToolUse Hook"]
    G2["Golden Policy Floor (config/golden_process_policy.json)"]
    G3["HMAC-SHA256 Trust-Boundary Receipts"]
    G4["Merge-Time Outcome Gate (scripts/policy_check.py)"]
  end

  subgraph Bar["Thin Bar: PROCESS.md + Playbooks"]
    P1["PROCESS.md Operating Charter"]
    P2[".scion/playbooks/*.md"]
  end

  subgraph Right["Right Weight: Autonomous Expert Team"]
    C["core-coordinator (Tier 1)"]
    B1["core-backend-subcoord"]
    B2["core-frontend-subcoord"]
    B3["core-qa-release-subcoord"]
    B4["core-sre-lead"]
    C --> B1
    C --> B2
    C --> B3
    C --> B4
  end

  Left --> Bar --> Right
  Right -- "Delivery Packet + Signed Receipts" --> G4
```

- **Left weight (mechanical guardrails):** Non-bypassable PreToolUse hooks, monotonic policy inheritance, cryptographic signatures at trust boundaries, and a fail-closed merge-time gate (`scripts/policy_check.py`).
- **Thin bar (`PROCESS.md` + `.scion/playbooks/*.md`):** Short, readable operating norms and lightweight playbooks instead of brittle per-step prose checklists.
- **Right weight (autonomous expert team):** Four domain branches under `core-coordinator` that choose how to solve the problem, collaborate directly, and prove outcomes with verifiable artifacts.

## 2. Systems of Record

- **GitHub Issues:** Authoritative intake, scope, labels (`mode:process`, `policy:strict`, `type:security`, `type:prod-incident`), playbook selection rationale, and final outcome links.
- **GitHub Pull Requests:** Authoritative code diff, automated test runs, independent review verdicts bound to `head_sha`, and merge-time gate results.
- **Scion Hub Chat Threads:** Real-time coordination, milestone updates, escalations, and human release approvals.

## 3. Four-Branch Team Charter & Separation of Duties

`core-coordinator` (Tier 1) owns intake, playbook selection, cross-branch routing, and final escalation. It delegates strictly to four Tier-2 branch leads and never implements product code itself:

- **`core-backend-subcoord`:** Owns API routes, data models, scripts, and backend unit/chaos tests via backend leaf specialists (`core-api-builder`, `core-db-builder`).
- **`core-frontend-subcoord`:** Owns UI templates, styles, client scripts, accessibility, and documentation via frontend leaf specialists (`core-ui-builder`, `core-docs-writer`).
- **`core-qa-release-subcoord`:** Owns independent test verification, 3-of-3 QA council review, and release deployment via `core-tester`, `core-reviewer-*`, and `core-deployer`.
- **`core-sre-lead`:** Owns reliability, incident triage, postmortems, observability, rollback readiness, and production-readiness verification.

**Separation of duties (enforced mechanically):**

- The PR author can never act as the independent reviewer or QA approver for the same change (`reviewer != author`).
- Every review approval and trust-boundary receipt must bind to the exact PR `head_sha`; any new push invalidates prior approvals.

## 4. Centralized Golden Policy Inheritance

`config/golden_process_policy.json` (`golden-platform-policy@v1.0.0`) is the platform-wide policy floor.

- **Monotonic strictness-only overrides:** A repository may add an optional local override file (`.scion/local_process_policy.json` or `--local-policy <path>`) to tighten rules (for example, adding a required receipt, lowering `max_file_loc`, or adding a forbidden secret regex).
- **Fail-closed floor protection:** Attempting to weaken any floor rule (disabling independent review, removing a required receipt, raising `max_file_loc`, dropping a ratchet label, raising `max_strikes`, or removing a banned model) causes `scripts/policy_check.py` to fail closed with `POLICY_FLOOR_RELAXATION_DENIED`.

## 5. Autonomous Playbook Selection & Strictness Ratchet

At issue pickup, `core-coordinator` selects one playbook from `.scion/playbooks/` and posts a one-line rationale on the GitHub issue:

- `.scion/playbooks/feature.md`: New user-facing or API capabilities (`qa_verdict`, `human_release_approval`).
- `.scion/playbooks/hotfix.md`: Urgent defect fixes targeting production (`qa_verdict`, `human_release_approval`, `prod_deploy`).
- `.scion/playbooks/sre-incident.md`: Production outage, degradation, or reliability recovery; requires a blameless postmortem (`qa_verdict`, `security_audit`, `human_release_approval`, `prod_deploy`).
- `.scion/playbooks/ui-polish.md`: Visual, layout, accessibility, or responsive refinements (`qa_verdict`, `human_release_approval`).
- `.scion/playbooks/refactor.md`: Behavior-preserving structural cleanup or modularization (`qa_verdict`, `human_release_approval`).

**One-way strictness ratchet labels:** Applying `policy:strict`, `type:security`, or `type:prod-incident` on an issue automatically elevates the required trust-boundary receipts declared in `config/golden_process_policy.json`. Labels can only elevate strictness; they never relax the floor.

## 6. Four Trust-Boundary Signed Receipts

Only four trust boundaries require cryptographic `HMAC-SHA256` receipts signed with `AUDIT_HMAC_KEY` using the canonical JSON serializer in `app/receipts.py`:

- **`qa_verdict`:** Issued by the independent QA branch after test and verification checks pass on `head_sha`.
- **`security_audit`:** Issued by the security auditor verifying least privilege, zero secrets, and policy hygiene on `head_sha`.
- **`human_release_approval`:** Issued when a human Product Owner explicitly approves merging `head_sha`.
- **`prod_deploy`:** Issued after production deployment and post-deploy verification pass on `head_sha`.

Each receipt payload binds `receipt_type`, `verdict` (`PASS` or `APPROVED`), `head_sha`, `actor`, and `issued_at`, paired with its hex `signature`.

## 7. Bounded Failure Modes

- **Three-strike circuit breaker:** Any branch or verification loop that fails `max_strikes` (`3`) times halts and escalates to `core-coordinator` and the human operator.
- **Spend and budget warnings:** Playbooks enforce `budget_warn_pct` (`80%`) so runaway loops surface early before exhausting turn or compute caps.
- **Single-decider tie-breaker:** Disagreements between sibling branches escalate once to `core-coordinator`; unresolved policy or scope conflicts escalate to the human Product Owner.
- **Concurrency and watchdog caps:** Coordinators keep active workers bounded, reap completed pods cleanly, and never spawn hidden in-harness subthreads.
- **Model-tier routing:** Every agent pins an explicit approved model tier; banned or auto-routed models (`banned_models` in `config/golden_process_policy.json`) fail the merge gate.

## 8. Deterministic Merge-Time Outcome Gate

Before any `mode:process` PR merges, run the deterministic gate:

```bash
python3 scripts/policy_check.py --packet /path/to/delivery_packet.json --format json
```

`scripts/policy_check.py` evaluates six fail-closed checks and exits `0` only when all six pass:

- `linked_issue_and_rationale`: Valid linked issue number, known playbook, and non-empty selection rationale.
- `monotonic_policy_floor`: Local policy override (if present) never relaxes `config/golden_process_policy.json`.
- `separation_of_duties`: Independent reviewer differs from PR author and reviewed the exact `head_sha`.
- `tests_and_hygiene`: Tests pass (`passed > 0`, `failed == 0`), lint/AST clean, zero forbidden secret hits, file LOC within cap, and postmortem present for `sre-incident`.
- `trust_boundary_receipts`: Every required receipt for the active playbook plus ratchet labels is present, accepted (`PASS`/`APPROVED`), bound to `head_sha`, and passes canonical `HMAC-SHA256` verification.
- `bounded_execution`: Strike count stays at or below `max_strikes` and zero banned models were used.
