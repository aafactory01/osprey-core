"""Regression and chaos burst tests for INC-DEMO-001 telemetry ring occupancy and postmortem."""

from __future__ import annotations

from app.config_store import REPO_ROOT
from app.telemetry import TelemetryRing


def test_telemetry_ring_utilization_bounds_under_burst():
    ring = TelemetryRing()
    assert ring.utilization() == {"configured": False, "size": 0, "capacity": None, "at_capacity": False}
    ring.configure(8)
    for idx in range(40):
        ring.append({"seq": idx})
    util = ring.utilization()
    assert util["configured"] is True
    assert util["capacity"] == 8
    assert util["size"] == 8
    assert util["at_capacity"] is True


def test_inc_demo_001_postmortem_has_required_sections():
    pm = REPO_ROOT / "docs" / "postmortems" / "INC-DEMO-001-cache-pressure.md"
    assert pm.is_file()
    text = pm.read_text(encoding="utf-8")
    for heading in ("## Timeline (UTC)", "## Root Cause (5-Whys)", "## Action Items", "## Prevention Check"):
        assert heading in text
