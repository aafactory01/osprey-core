"""Flask application factory for the Service Release & Operations Console.

Gunicorn entrypoint: `app.app:app`. Every request gets a uuid4 trace id (echoed in X-Trace-Id),
a perf_counter latency, and one structured JSON telemetry line; security headers are always set.
"""

from __future__ import annotations

import os
import re
import time
import uuid
from http import HTTPStatus
from pathlib import Path
from typing import Any

from flask import Flask, Response, request

from app import telemetry
from app.config_store import REPO_ROOT, ConfigError, ConfigStore
from app.errors import register_error_handlers
from app.routes_core import core_bp
from app.routes_ops import ops_bp
from app.routes_pipeline import pipeline_bp
from app.workflow_service import TaskBackendService

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
    "font-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)
NO_STORE_PREFIXES = ("/api/", "/health", "/ready")


def _security_headers(response: Response, permissions_policy: str | None, referrer_policy: str | None) -> None:
    response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    if permissions_policy:
        response.headers.setdefault("Permissions-Policy", permissions_policy)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    if referrer_policy:
        response.headers.setdefault("Referrer-Policy", referrer_policy)
    response.headers.setdefault("X-Frame-Options", "DENY")
    if request.path.startswith(NO_STORE_PREFIXES):
        response.headers["Cache-Control"] = "no-store"


def _load_request_id_cfg(server: dict[str, Any]) -> tuple[str, str, re.Pattern[str]]:
    return (
        server["request_id_header"],
        server["request_id_prefix"],
        re.compile(server["request_id_pattern"]),
    )


def _resolve_request_id(cfg: tuple[str, str, re.Pattern[str]]) -> tuple[str, str]:
    header, prefix, pattern = cfg
    incoming = request.headers.get(header)
    if (
        isinstance(incoming, str)
        and incoming
        and incoming.isascii()
        and incoming.isprintable()
        and "\r" not in incoming
        and "\n" not in incoming
        and pattern.fullmatch(incoming) is not None
    ):
        return header, incoming
    return header, f"{prefix}{uuid.uuid4().hex}"


def _severity(status_code: int) -> str:
    if status_code >= HTTPStatus.INTERNAL_SERVER_ERROR:
        return "ERROR"
    if status_code >= HTTPStatus.BAD_REQUEST:
        return "WARNING"
    return "INFO"


def create_app(root: Path | str | None = None) -> Flask:
    """Build the app around a ConfigStore rooted at `root` (the repository by default)."""
    store = ConfigStore(root or REPO_ROOT)
    app = Flask(__name__)
    app.extensions["console.store"] = store
    app.extensions["console.backends"] = TaskBackendService(store)
    try:
        server = store.get("app_settings")["server"]
        app.extensions["console.permissions_policy"] = server["permissions_policy"]
        app.extensions["console.referrer_policy"] = server["referrer_policy"]
        app.extensions["console.request_id_cfg"] = _load_request_id_cfg(server)
    except ConfigError:
        app.extensions["console.permissions_policy"] = None
        app.extensions["console.referrer_policy"] = None
        app.extensions["console.request_id_cfg"] = None

    @app.before_request
    def _start_request() -> None:
        request.environ["console.started"] = time.perf_counter()
        trace_id = telemetry.new_trace_id()
        request.environ["console.trace_id"] = trace_id
        request.environ["console.trace_token"] = telemetry.bind_trace_id(trace_id)
        try:
            settings = store.get("app_settings")
        except ConfigError:
            # Already logged by ConfigStore; each handler re-raises it and answers 503 (fail closed).
            return
        telemetry.RING.configure(settings["telemetry"]["ring_size"])
        request.max_content_length = settings["server"]["max_request_bytes"]
        app.extensions["console.permissions_policy"] = settings["server"]["permissions_policy"]
        app.extensions["console.referrer_policy"] = settings["server"]["referrer_policy"]
        app.extensions["console.request_id_cfg"] = _load_request_id_cfg(settings["server"])

    @app.after_request
    def _finish_request(response: Response) -> Response:
        trace_id = request.environ.get("console.trace_id") or telemetry.current_trace_id()
        response.headers["X-Trace-Id"] = trace_id
        req_id_cfg = app.extensions.get("console.request_id_cfg")
        if req_id_cfg is not None:
            req_header, req_id = _resolve_request_id(req_id_cfg)
            response.headers[req_header] = req_id
        _security_headers(
            response,
            app.extensions.get("console.permissions_policy"),
            app.extensions.get("console.referrer_policy"),
        )
        if not request.path.startswith("/static/"):
            started = request.environ.get("console.started", time.perf_counter())
            failed = response.status_code >= HTTPStatus.BAD_REQUEST
            telemetry.emit({
                "kind": "http_request",
                "op": f"{request.method} {request.path}",
                "method": request.method,
                "path": request.path,
                "http_status": response.status_code,
                "latency_ms": telemetry.elapsed_ms(started),
                "trace_id": trace_id,
                "status": telemetry.STATUS_ERROR if failed else telemetry.STATUS_OK,
                "severity": _severity(response.status_code),
                "error_taxonomy": request.environ.get("console.error_taxonomy", telemetry.NO_ERROR),
            })
        return response

    @app.teardown_request
    def _end_request(_exc: BaseException | None) -> None:
        token = request.environ.pop("console.trace_token", None)
        if token is not None:
            telemetry.reset_trace_id(token)

    register_error_handlers(app)
    app.register_blueprint(core_bp)
    app.register_blueprint(ops_bp)
    app.register_blueprint(pipeline_bp)
    return app


app = create_app()


if __name__ == "__main__":
    server = ConfigStore().get("app_settings")["server"]
    app.run(host=server["bind_host"], port=int(os.environ.get(server["port_env_var"], server["default_port"])))
