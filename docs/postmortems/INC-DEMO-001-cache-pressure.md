# Blameless Postmortem — `INC-DEMO-001` Telemetry Ring Cache Pressure Alert

- **Incident ID:** `INC-DEMO-001`
- **Severity:** `SEV-3` (Simulated Alert Drill)
- **Playbook:** `playbook:sre-incident` (`PROCESS.md`)
- **Lead:** `core-sre-lead` (with `core-platform-engineer` + `core-chaos`)
- **Opened (UTC):** `2026-12-17T18:00:00Z`
- **Mitigated (UTC):** `2026-12-17T18:12:00Z`
- **Resolved (UTC):** `2026-12-17T18:20:00Z`
- **MTTR (minutes):** `20`

## Timeline (UTC)

- `18:00Z` — Synthetic burst traffic triggered a high-memory cache pressure alert on the telemetry ring.
- `18:03Z` — `core-sre-lead` triaged the alert under `playbook:sre-incident` and delegated bounded-capacity diagnostics to `core-platform-engineer`.
- `18:08Z` — `core-platform-engineer` confirmed `collections.deque(maxlen=size)` enforced the upper bound, but no zero-copy occupancy diagnostic existed to inspect ring pressure without copying the full buffer.
- `18:12Z` — Added `TelemetryRing.utilization()` zero-copy occupancy check and burst soak verification via `core-chaos`.
- `18:20Z` — Independent review, security audit, and `policy_check.py` (including `requires_postmortem: true`) passed; fix merged and deployed.

## Root Cause (5-Whys)

1. **Why did the cache pressure alert fire?** Telemetry burst load filled the in-memory ring to `100%` of its configured `maxlen`.
2. **Why did operators lack immediate clarity on ring saturation?** Callers had to invoke `TelemetryRing.snapshot()`, which allocates a full list copy of all buffered events.
3. **Why was no zero-copy occupancy check present?** Initial telemetry design focused on event export rather than lightweight saturation diagnostics.
4. **Why did chaos verification catch the gap?** Burst injection simulated rapid diagnostics polling during peak ring occupancy.
5. **Why was this low-impact?** `TelemetryRing` already fails closed when unconfigured and bounds memory via `deque(maxlen=size)`.

## Action Items

- Add `TelemetryRing.utilization()` for zero-copy `size`, `capacity`, and `at_capacity` inspection.
- Add automated burst soak and postmortem structure tests in `tests/test_sre_incident_postmortem.py`.

## Prevention Check

- `pytest tests/test_sre_incident_postmortem.py` verifies ring occupancy stays strictly `<= capacity` under `5x` burst writes and confirms this blameless postmortem contains all mandatory sections.
