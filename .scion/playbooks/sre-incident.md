# Playbook: SRE Incident (`sre-incident`)

Use for production outages, availability drops, security incidents, or rollback recoveries led by `core-sre-lead`.

## Selection & Scope
- `core-coordinator` routes intake to `core-sre-lead` and posts a one-line rationale naming `sre-incident`.
- Stabilize service health first (rollback or mitigation), then land the permanent fix with regression coverage.

## Execution Path
- **Mitigate & Diagnose:** Capture timeline, blast radius, and root cause without leaking credentials or internal hosts.
- **Fix & Harden:** Add regression and chaos tests covering the failure mode; keep all files at or under `400` lines.
- **Blameless Postmortem (Mandatory):** Attach a blameless postmortem (timeline, 5-whys root cause, prevention check) so `postmortem_present: true` is verified.
- **Independent Security & QA:** Complete both `qa_verdict` and `security_audit` on `head_sha` before deploy.

## Required Trust-Boundary Receipts
- `qa_verdict` (`PASS` on `head_sha`)
- `security_audit` (`PASS` on `head_sha`)
- `human_release_approval` (`APPROVED` on `head_sha`)
- `prod_deploy` (`PASS` on `head_sha`)

## Exit Gate
- Run `python3 scripts/policy_check.py --packet <packet.json> --format json` and confirm `status: "PASS"`.
- Halt and escalate after `3` failed attempts (`max_strikes: 3`); warn at `80%` budget.
