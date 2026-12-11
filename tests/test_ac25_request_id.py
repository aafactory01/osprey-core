"""AC-25: every response carries a config-driven request id header; valid ids echo, others regenerate.

Happy path (echo a valid id, custom header name from config), edge cases (absent, blank, overlong,
unsafe ids), and injected faults (missing, blank, non-string, or invalid-regex config -> 503).
"""

from __future__ import annotations

import re
from typing import Any, Callable

import pytest

from app.app import create_app
from tests.helpers import edit_json, load_json, rewrite

SETTINGS = "config/app_settings.json"
SPEC = {"request_id_header": "X-Request-Id", "request_id_prefix": "req-",
        "request_id_pattern": "^[A-Za-z0-9._-]{1,64}$"}
VALID_ID = "req-abc.123_XYZ-9"


def _server() -> dict:
    server = load_json(SETTINGS)["server"]
    for key, value in SPEC.items():
        assert server.get(key) == value, f"server.{key} must be {value!r}, got {server.get(key)!r}"
    return server


def test_request_id_echoes_valid_incoming_header(client, temp_root, temp_client):
    header = _server()["request_id_header"]
    for path, status in (("/api/ui-config", 200), ("/health", 200), ("/", 200), ("/api/does-not-exist", 404)):
        resp = client.get(path, headers={header: VALID_ID})
        assert resp.status_code == status, path
        assert resp.headers.get(header) == VALID_ID, path
    edge = "a" * 64
    assert client.get("/api/ui-config", headers={header: edge}).headers.get(header) == edge

    custom = "X-Correlation-Id"
    edit_json(temp_root / SETTINGS, lambda doc: doc["server"].update(request_id_header=custom))
    resp = temp_client.get("/api/ui-config", headers={custom: VALID_ID})
    assert resp.status_code == 200
    assert resp.headers.get(custom) == VALID_ID, "header name must follow config, not a constant"
    assert header not in resp.headers


UNSAFE = [None, "", "   ", "a" * 65, "bad id!", "../etc", "<script>", "a/b", "id;drop", "café"]


@pytest.mark.parametrize("incoming", UNSAFE, ids=["absent", "empty", "blank", "overlong", "space-bang",
                                                  "dotdot-slash", "script", "slash", "semicolon", "non-ascii"])
def test_request_id_generates_prefixed_id_when_absent_or_unsafe(client, incoming):
    server = _server()
    header, prefix = server["request_id_header"], server["request_id_prefix"]
    generated = re.compile("^" + re.escape(prefix) + "[0-9a-f]{32}$")
    pattern = re.compile(server["request_id_pattern"])
    seen = []
    for path in ("/api/ui-config", "/api/does-not-exist"):
        headers = {} if incoming is None else {header: incoming}
        value = client.get(path, headers=headers).headers.get(header)
        assert value is not None, path
        assert value != incoming
        assert generated.match(value), value
        assert pattern.match(value), value
        seen.append(value)
    assert len(set(seen)) == len(seen), "generated ids must be distinct per request"


def _drop(key: str) -> Callable[[dict], None]:
    return lambda doc: doc["server"].pop(key, None)


def _set(key: str, value: Any) -> Callable[[dict], None]:
    return lambda doc: doc["server"].update({key: value})


INVALID = [(f"{key}-{label}", mutate) for key in SPEC for label, mutate in (
    ("missing", _drop(key)), ("blank", _set(key, "")), ("whitespace", _set(key, "  ")), ("int", _set(key, 7)))]
INVALID += [("pattern-bad-regex", _set("request_id_pattern", "^[A-Z")),
            ("header-unsafe-name", _set("request_id_header", "X Request\nId"))]


NEVER_LOADED = ["never-loaded-missing", "never-loaded-malformed"]


def _assert_never_loaded(temp_root, label: str) -> None:
    """No inline default header while settings have never loaded since startup."""
    path = temp_root / SETTINGS
    if label.endswith("missing"):
        path.unlink()
    else:
        rewrite(path, "{broken")
    client = create_app(temp_root).test_client()
    for route, status in (("/health", 200), ("/ready", 503), ("/api/ui-config", 503)):
        resp = client.get(route, headers={SPEC["request_id_header"]: VALID_ID})
        assert resp.status_code == status, (label, route)
        assert SPEC["request_id_header"] not in resp.headers, f"no inline fallback on {route}"


CASES = INVALID + [(label, None) for label in NEVER_LOADED]


@pytest.mark.parametrize("label,mutate", CASES, ids=[case[0] for case in CASES])
def test_request_id_invalid_config_fails_closed(temp_root, temp_client, audit_key, label, mutate):
    if mutate is None:
        _assert_never_loaded(temp_root, label)
        return
    path = temp_root / SETTINGS
    saved = path.read_text(encoding="utf-8")
    assert temp_client.get("/api/ui-config").status_code == 200

    edit_json(path, mutate)
    api = temp_client.get("/api/ui-config")
    assert api.status_code == 503, (label, api.status_code)
    error = api.get_json()["error"]
    assert error["taxonomy"] == "CONFIG_SCHEMA", error
    assert error["file"] == SETTINGS
    assert temp_client.get("/ready").status_code == 503, label
    assert temp_client.get("/health").status_code == 200, "liveness stays independent of config"

    rewrite(path, saved)
    assert temp_client.get("/api/ui-config").status_code == 200, "recovers once config is valid again"
