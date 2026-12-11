"""AC-24: every console response carries a config-driven Referrer-Policy header, and fails closed.

Happy path (value from config/app_settings.json, follows config edits), edge cases (404 and 503 errors,
settings never loaded), and injected faults (missing, blank, whitespace, non-string value -> 503).
"""

from __future__ import annotations

from typing import Any, Callable

import pytest

from app.app import create_app
from tests.helpers import edit_json, load_json, rewrite

HEADER = "Referrer-Policy"
SETTINGS = "config/app_settings.json"
SPEC_VALUE = "no-referrer"


def _configured_policy() -> Any:
    """The value AC-24 requires in config; None until S3 adds server.referrer_policy."""
    return load_json(SETTINGS)["server"].get("referrer_policy")


def test_referrer_policy_header_is_set_from_config(client, temp_root, temp_client):
    expected = _configured_policy()
    assert expected == SPEC_VALUE, f"server.referrer_policy must be {SPEC_VALUE!r}, got {expected!r}"
    for path in ("/", "/api/ui-config", "/api/workflow", "/health", "/ready"):
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert resp.headers.get(HEADER) == expected, path

    assert temp_client.get("/api/ui-config").headers.get(HEADER) == expected
    edit_json(temp_root / SETTINGS, lambda doc: doc["server"].update(referrer_policy="strict-origin"))
    for path in ("/", "/api/ui-config", "/ready"):
        resp = temp_client.get(path)
        assert resp.status_code == 200, path
        assert resp.headers.get(HEADER) == "strict-origin", "header must follow config, not a constant"


def test_referrer_policy_header_present_on_404_and_503_errors(temp_root, temp_client):
    expected = _configured_policy()
    assert expected == SPEC_VALUE
    assert temp_client.get("/api/ui-config").headers.get(HEADER) == expected

    for path in ("/api/does-not-exist", "/no-such-page"):
        missing = temp_client.get(path)
        assert missing.status_code == 404, path
        assert missing.headers.get(HEADER) == expected, path

    rewrite(temp_root / "config" / "rollouts.json", "{broken")
    broken = temp_client.get("/api/rollouts")
    assert broken.status_code == 503
    assert broken.get_json()["error"]["taxonomy"] == "CONFIG_MALFORMED"
    assert broken.headers.get(HEADER) == expected

    (temp_root / SETTINGS).unlink()
    no_settings = temp_client.get("/api/ui-config")
    assert no_settings.status_code == 503
    assert no_settings.headers.get(HEADER) == expected, "a loaded value is retained while settings are gone"


def _drop(doc: dict) -> None:
    doc["server"].pop("referrer_policy", None)


def _setter(value: Any) -> Callable[[dict], None]:
    def mutate(doc: dict) -> None:
        doc["server"]["referrer_policy"] = value

    return mutate


INVALID = [("missing", _drop), ("blank", _setter("")), ("whitespace", _setter("   ")),
           ("non-string", _setter(123)), ("null", _setter(None)), ("list", _setter([SPEC_VALUE]))]


@pytest.mark.parametrize("label,mutate", INVALID, ids=[case[0] for case in INVALID])
def test_referrer_policy_invalid_config_fails_closed(temp_root, temp_client, label, mutate):
    path = temp_root / SETTINGS
    saved = path.read_text(encoding="utf-8")
    assert temp_client.get("/api/ui-config").status_code == 200

    edit_json(path, mutate)
    api = temp_client.get("/api/ui-config")
    assert api.status_code == 503, (label, api.status_code)
    error = api.get_json()["error"]
    assert error["taxonomy"] == "CONFIG_SCHEMA", error
    assert error["file"] == SETTINGS
    ready = temp_client.get("/ready")
    assert ready.status_code == 503, label
    assert temp_client.get("/health").status_code == 200, "liveness stays independent of config"

    rewrite(path, saved)
    assert temp_client.get("/api/ui-config").status_code == 200, "recovers once config is valid again"


@pytest.mark.parametrize("fault", ["missing", "malformed", "blank-policy"])
def test_referrer_policy_omitted_when_settings_never_loaded(temp_root, audit_key, fault):
    path = temp_root / SETTINGS
    if fault == "missing":
        path.unlink()
    elif fault == "malformed":
        rewrite(path, "{broken")
    else:
        edit_json(path, _setter(""))
    client = create_app(temp_root).test_client()

    health = client.get("/health")
    assert health.status_code == 200
    assert HEADER not in health.headers
    for route in ("/ready", "/api/ui-config"):
        resp = client.get(route)
        assert resp.status_code == 503, (fault, route)
        assert HEADER not in resp.headers, f"no inline fallback value on {route}"
    assert client.get("/api/ui-config").get_json()["error"]["file"] == SETTINGS
