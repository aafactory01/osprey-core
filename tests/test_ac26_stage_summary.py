"""AC-26: GET /api/workflow returns stage_summary counts computed from config, and fails closed.

Happy path (6/4/2/2 from the real config), edge cases (mode and human_gate edits, an appended stage),
and injected faults (missing or invalid human_gate, empty or malformed stages -> 503 CONFIG_SCHEMA).
"""

from __future__ import annotations

import copy
import json
from typing import Any, Callable

import pytest
import yaml

from app.config_store import REPO_ROOT
from tests.helpers import edit_json, rewrite

STAGES = "config/workflow_stages.json"
KEYS = ("total", "agentic", "deterministic", "human_gates")


def _yaml_human_gates() -> dict[str, str]:
    doc = yaml.safe_load((REPO_ROOT / ".workflow" / "workflow.yaml").read_text(encoding="utf-8"))
    return {stage["id"]: stage["human_gate"] for stage in doc["stages"]}


def _expected(stages: list[dict]) -> dict[str, int]:
    """Independent recount in the test, so the API cannot pass with constants."""
    return {"total": len(stages),
            "agentic": sum(stage["mode"] == "agentic" for stage in stages),
            "deterministic": sum(stage["mode"] == "deterministic" for stage in stages),
            "human_gates": sum(stage["human_gate"] == "required" for stage in stages)}


def _summary(resp: Any) -> dict:
    assert resp.status_code == 200, resp.get_data(as_text=True)[:300]
    summary = resp.get_json().get("stage_summary")
    assert isinstance(summary, dict), "GET /api/workflow must return a stage_summary object"
    assert set(summary) == set(KEYS), summary
    for key in KEYS:
        assert type(summary[key]) is int, f"{key} must be a strict int, got {type(summary[key]).__name__}"
    return summary


def test_workflow_returns_computed_stage_summary(client):
    assert _summary(client.get("/api/workflow")) == {"total": 6, "agentic": 4, "deterministic": 2, "human_gates": 2}
    gates = _yaml_human_gates()
    body = client.get("/api/workflow").get_json()
    assert sum(value == "required" for value in gates.values()) == 2
    assert {stage["id"] for stage in body["stages"]} == set(gates), "console and workflow.yaml list the same stages"


def _with_yaml_gates(doc: dict) -> None:
    gates = _yaml_human_gates()
    for stage in doc["stages"]:
        stage["human_gate"] = gates[stage["id"]]


def test_workflow_stage_summary_follows_config_changes(temp_root, temp_client):
    path = temp_root / STAGES
    doc = edit_json(path, _with_yaml_gates)
    assert _summary(temp_client.get("/api/workflow")) == _expected(doc["stages"])

    def flip(target: dict) -> None:
        target["stages"][1]["mode"] = "deterministic"
        target["stages"][2]["human_gate"] = "required"

    doc = edit_json(path, flip)
    summary = _summary(temp_client.get("/api/workflow"))
    assert summary == _expected(doc["stages"]) == {"total": 6, "agentic": 3, "deterministic": 3, "human_gates": 3}

    def clear_gates(target: dict) -> None:
        for stage in target["stages"]:
            stage["human_gate"] = "none"

    doc = edit_json(path, clear_gates)
    assert _summary(temp_client.get("/api/workflow"))["human_gates"] == 0 == _expected(doc["stages"])["human_gates"]


def _set_gate(value: Any) -> Callable[[dict], None]:
    def mutate(doc: dict) -> None:
        _with_yaml_gates(doc)
        doc["stages"][0]["human_gate"] = value
    return mutate


def _drop_gate(doc: dict) -> None:
    _with_yaml_gates(doc)
    doc["stages"][3].pop("human_gate")


def _bad_mode(doc: dict) -> None:
    _with_yaml_gates(doc)
    doc["stages"][0]["mode"] = "hybrid"


FAULTS: list[tuple[str, Any]] = [
    ("gate-missing", _drop_gate), ("gate-maybe", _set_gate("maybe")), ("gate-true", _set_gate(True)),
    ("gate-blank", _set_gate("")), ("gate-null", _set_gate(None)), ("gate-uppercase", _set_gate("REQUIRED")),
    ("mode-invalid", _bad_mode),
    ("stages-empty", lambda doc: doc.update(stages=[])),
    ("stages-object", lambda doc: doc.update(stages={})),
    ("stages-missing", lambda doc: doc.pop("stages")),
]


@pytest.mark.parametrize("label,mutate", FAULTS, ids=[case[0] for case in FAULTS])
def test_workflow_stage_summary_fails_closed_on_invalid_schema(temp_root, temp_client, label, mutate):
    path = temp_root / STAGES
    valid = copy.deepcopy(edit_json(path, _with_yaml_gates))
    _summary(temp_client.get("/api/workflow"))

    edit_json(path, mutate)
    resp = temp_client.get("/api/workflow")
    assert resp.status_code == 503, (label, resp.status_code)
    error = resp.get_json()["error"]
    assert error["taxonomy"] == "CONFIG_SCHEMA", error
    assert error["file"] == STAGES

    rewrite(path, "{\"stages\": [")
    malformed = temp_client.get("/api/workflow")
    assert malformed.status_code == 503 and malformed.get_json()["error"]["taxonomy"] == "CONFIG_MALFORMED"

    rewrite(path, json.dumps(valid, indent=2))
    assert _summary(temp_client.get("/api/workflow")) == _expected(valid["stages"]), "recovers once valid"
