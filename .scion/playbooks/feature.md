# Playbook: Feature (`feature`)

Use for new capabilities, endpoints, workflows, or user-facing functionality.

## Selection & Scope
- `core-coordinator` posts a one-line rationale on the GitHub issue naming `feature` and the assigned Tier-2 branch(es).
- Keep every modified source file at or under `400` lines and move tunables into `config/*.json`.

## Execution Path
- **Design & Lease:** Assign mutually exclusive file leases across `core-backend-subcoord` and `core-frontend-subcoord`.
- **Implement & Test:** Ship happy-path, edge-case, and chaos tests alongside the feature; ensure full `pytest` passes.
- **Independent QA:** `core-qa-release-subcoord` verifies behavior on the PR `head_sha` with a reviewer distinct from the author.

## Required Trust-Boundary Receipts
- `qa_verdict` (`PASS` on `head_sha`)
- `human_release_approval` (`APPROVED` on `head_sha`)
- Plus any receipts added by `policy:strict`, `type:security`, or `type:prod-incident` labels.

## Exit Gate
- Run `python3 scripts/policy_check.py --packet <packet.json> --format json` and confirm `status: "PASS"` before merge.
- Halt and escalate after `3` failed attempts (`max_strikes: 3`); warn at `80%` budget.
