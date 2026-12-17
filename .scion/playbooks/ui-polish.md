# Playbook: UI Polish (`ui-polish`)

Use for visual hierarchy, layout, responsive viewport, accessibility, or UX copy refinements.

## Selection & Scope
- `core-coordinator` routes to `core-frontend-subcoord` and posts a one-line rationale naming `ui-polish`.
- Preserve backend contracts and keep all UI assets ASCII-clean, CSP-compliant, and at or under `400` lines.

## Execution Path
- **Implement:** Refine styles, markup, or client scripts without introducing inline scripts, external CDNs, or `Math.random`.
- **Dual-Viewport Verification:** Confirm mobile (`390x844`) and desktop (`1440x900`) layouts have zero horizontal overflow and zero console errors.
- **Independent QA:** `core-qa-release-subcoord` verifies UI contract tests and visual checks on `head_sha` with an independent reviewer.

## Required Trust-Boundary Receipts
- `qa_verdict` (`PASS` on `head_sha`)
- `human_release_approval` (`APPROVED` on `head_sha`)
- Plus any receipts added by `policy:strict`, `type:security`, or `type:prod-incident` labels.

## Exit Gate
- Run `python3 scripts/policy_check.py --packet <packet.json> --format json` and confirm `status: "PASS"`.
- Halt and escalate after `3` failed attempts (`max_strikes: 3`); warn at `80%` budget.
