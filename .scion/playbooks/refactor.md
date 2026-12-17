# Playbook: Refactor (`refactor`)

Use for behavior-preserving modularization, dead-code removal, or structural cleanup.

## Selection & Scope
- `core-coordinator` assigns the owning Tier-2 branch and posts a one-line rationale naming `refactor`.
- Do not change external API contracts or user-visible behavior unless explicitly paired with a feature issue.

## Execution Path
- **Baseline Tests:** Confirm existing tests pass before editing so behavior parity is verifiable.
- **Restructure:** Split or simplify modules to stay well under `400` lines per file with zero inline hardcoding.
- **Parity Verification:** Run the full test suite and AST hygiene gates; obtain an independent review on `head_sha`.

## Required Trust-Boundary Receipts
- `qa_verdict` (`PASS` on `head_sha`)
- `human_release_approval` (`APPROVED` on `head_sha`)
- Plus any receipts added by `policy:strict`, `type:security`, or `type:prod-incident` labels.

## Exit Gate
- Run `python3 scripts/policy_check.py --packet <packet.json> --format json` and confirm `status: "PASS"`.
- Halt and escalate after `3` failed attempts (`max_strikes: 3`); warn at `80%` budget.
