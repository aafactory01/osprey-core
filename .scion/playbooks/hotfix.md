# Playbook: Hotfix (`hotfix`)

Use for urgent, tightly scoped production defect fixes that require fast, verified rollout.

## Selection & Scope
- `core-coordinator` posts a one-line rationale on the GitHub issue naming `hotfix` and the root cause being mitigated.
- Restrict edits strictly to the defect surface and its regression tests; avoid unrelated refactors.

## Execution Path
- **Reproduce First:** Write a failing regression test proving the defect before applying the fix.
- **Fix & Verify:** Keep files at or under `400` lines, run the full test suite, and verify zero secret or AST violations.
- **Independent Review & Deploy:** Obtain independent QA approval on `head_sha`, human release sign-off, and post-deploy verification.

## Required Trust-Boundary Receipts
- `qa_verdict` (`PASS` on `head_sha`)
- `human_release_approval` (`APPROVED` on `head_sha`)
- `prod_deploy` (`PASS` on `head_sha`)
- Plus any receipts added by ratchet labels (`policy:strict`, `type:security`, `type:prod-incident`).

## Exit Gate
- Run `python3 scripts/policy_check.py --packet <packet.json> --format json` and confirm `status: "PASS"`.
- Halt and escalate after `3` failed attempts (`max_strikes: 3`); warn at `80%` budget.
