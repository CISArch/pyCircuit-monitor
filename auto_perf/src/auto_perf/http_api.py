"""Local HTTP API: task submission, pipeline configuration, health."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import subprocess
import threading
import time
import uuid

from typing import Any

from . import baselines, pipelines
from .backend_runner import probe_backend
from .commands import (
    ParamError,
    ResolutionError,
    parse_params,
    params_label,
    resolve_target,
)
from .config import (
    CPP_PARAM_DEFAULTS,
    CPP_PARAMS_SETTING,
    Config,
    normalize_cpp_params,
)
from .poller import PollError, list_remote_branches
from .store import Store


LOGGER = logging.getLogger("auto_perf")


def resolve_local_path(config: Config, raw_path: str):
    """Validate a requester-supplied pycircuit path.

    Returns (resolved_path, error_string); exactly one is None.
    """

    try:
        resolved = Path(raw_path).expanduser().resolve(strict=True)
    except OSError as exc:
        return None, f"pycircuit_path does not exist: {type(exc).__name__}"
    if not resolved.is_dir():
        return None, f"pycircuit_path is not a directory: {resolved}"
    if not any(
        resolved == root or resolved.is_relative_to(root)
        for root in config.local_roots
    ):
        return None, (
            "pycircuit_path is outside the allowed roots "
            f"({config.local_roots})"
        )
    if not (resolved / "compiler" / "frontend").is_dir():
        return None, (
            f"pycircuit_path does not look like a pyCircuit tree: {resolved}"
        )
    return resolved, None


def local_source_sha(source: Path) -> str:
    """HEAD sha for a git checkout, else a 40-hex content fingerprint."""

    try:
        output = subprocess.run(
            ["git", "-C", str(source), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        output = None
    if output is not None and output.returncode == 0:
        sha = output.stdout.strip().splitlines()[-1] if output.stdout.strip() else ""
        if len(sha) == 40:
            return sha
    import hashlib

    digest = hashlib.sha256()
    for item in sorted(source.rglob("*")):
        if item.is_file() and ".git" not in item.parts:
            digest.update(str(item.relative_to(source)).encode())
            try:
                digest.update(item.read_bytes()[:65536])
            except OSError:
                pass
    return digest.hexdigest()


def _request_params(raw: object) -> dict[str, Any] | None:
    """Normalize a requester-supplied manual-parameter payload.

    Accepts the same syntax as the Feishu manual command: either a
    whitespace-separated string of tokens (``-flag[=v]`` / ``NAME=v``) or
    an object ``{"pycc_args": [...], "env": {...}}``. Returns None when
    empty; raises ParamError on malformed input.
    """

    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        tokens = raw.split()
        if not tokens:
            return None
        return parse_params(tokens)
    if isinstance(raw, dict):
        flags = raw.get("pycc_args") or []
        env = raw.get("env") or {}
        if not isinstance(flags, list) or not isinstance(env, dict):
            raise ParamError(
                "params must be a string or an object with "
                "'pycc_args' (list) and 'env' (object)"
            )
        tokens = [str(flag).strip() for flag in flags if str(flag).strip()]
        tokens += [f"{name}={value}" for name, value in env.items()]
        if not tokens:
            return None
        return parse_params(tokens)
    raise ParamError("params must be a string or an object")

def _select_pipelines(
    raw: object,
    branch: str,
    baseline: str,
    resolver: Callable[[str, str], tuple[str, ...]] | None,
) -> tuple[str, ...]:
    """Resolve the requested pipeline subset (``auto`` uses the whitelist)."""

    if raw is None or raw == "" or raw == "auto":
        selected = (
            resolver(branch, baseline)
            if resolver is not None
            else (pipelines.PERF,)
        )
        return tuple(selected) or (pipelines.PERF,)
    if isinstance(raw, str):
        values: Sequence[object] = [
            part for part in raw.replace(" ", ",").split(",") if part
        ]
    elif isinstance(raw, (list, tuple)):
        values = raw
    else:
        raise ValueError("pipelines must be 'auto' or a list of names")
    selected: list[str] = []
    for value in values:
        name = str(value).strip()
        if name not in pipelines.PIPELINES:
            raise ValueError(f"unknown pipeline: {name}")
        if name not in selected:
            selected.append(name)
    if not selected:
        raise ValueError("pipelines must not be empty")
    return tuple(selected)


class LocalTaskApi:
    """Submit and inspect local pycircuit test requests over HTTP."""

    def __init__(
        self,
        config: Config,
        store: Store,
        wake_worker,
        pipelines_for: Callable[[str, str], tuple[str, ...]] | None = None,
    ):
        self.config = config
        self.store = store
        self.wake_worker = wake_worker
        self.pipelines_for = pipelines_for
        self._server = None
        self._thread = None
        self._probe_lock = threading.Lock()
        self._probe: dict[str, object] | None = None
        self._probe_at = 0.0

    def start(self):
        if not self.config.http_enabled:
            LOGGER.info("local HTTP API is disabled")
            return
        server = ThreadingHTTPServer(
            (self.config.http_bind, self.config.http_port),
            self._handler_factory(),
        )
        self._server = server
        self._thread = threading.Thread(
            target=server.serve_forever,
            name="auto-perf-http",
            daemon=True,
        )
        self._thread.start()
        LOGGER.info(
            "local HTTP API listening on %s:%s",
            self.config.http_bind,
            self.config.http_port,
        )

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _tool_state(self) -> dict[str, object]:
        probe = self._probe
        if probe is None:
            return {
                "available": None,
                "checked_at": None,
                "error": None,
                "version": "",
                "yosys_version": "",
            }
        return {
            "available": bool(probe.get("available")),
            "checked_at": probe.get("checked_at"),
            "error": probe.get("error") or "",
            "version": probe.get("version") or "",
            "yosys_version": probe.get("yosys_version") or "",
        }

    def _settings_payload(self) -> dict[str, object]:
        """Runtime knobs the console may edit (stored in the settings table)."""

        stored = self.store.setting(CPP_PARAMS_SETTING)
        params = self.config.cpp_params
        explicit: dict[str, object] = {}
        if stored:
            try:
                payload = json.loads(stored)
            except ValueError:
                payload = None
            if isinstance(payload, dict):
                explicit = {
                    key: value
                    for key, value in payload.items()
                    if key in CPP_PARAM_DEFAULTS
                }
                params, _ = normalize_cpp_params(explicit)
        return {
            "cpp_params": params,
            "cpp_params_default": dict(CPP_PARAM_DEFAULTS),
            "cpp_params_explicit": explicit,
            "cpp_params_source": "ui" if explicit else "default",
        }

    def _probe_backend(self) -> dict[str, object]:
        with self._probe_lock:
            now = time.monotonic()
            if self._probe is not None and now - self._probe_at < 600:
                return self._probe
            options = self.store.pipeline_config(pipelines.BACKEND)
            result = probe_backend(self.config, options)
            self._probe = result
            self._probe_at = time.monotonic()
            return result

    def _handler_factory(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                LOGGER.info(fmt, *args)

            def _send(self, code, payload):
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self) -> dict[str, object]:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8") if length else "{}"
                value = json.loads(raw or "{}")
                if not isinstance(value, dict):
                    raise ValueError("body must be a JSON object")
                return value

            def _authorized(self):
                if not api.config.http_token:
                    return True
                return self.headers.get("X-Auto-Perf-Token") == api.config.http_token

            def _pipeline_payload(self) -> dict[str, object]:
                configs = api.store.pipeline_configs()
                return {
                    "revision": api.store.pipeline_revision(),
                    "pipelines": {
                        "perf": {
                            "readonly": True,
                            "label": "性能主线",
                            "description": (
                                "所有分支自动执行；双后端吞吐矩阵，"
                                "旧的结果口径保持不变。"
                            ),
                        },
                        pipelines.MT: configs[pipelines.MT],
                        pipelines.BACKEND: configs[pipelines.BACKEND],
                    },
                    "tools": {"backend": api._tool_state()},
                }

            def do_GET(self):
                if not self._authorized():
                    self._send(401, {"error": "unauthorized"})
                    return
                if self.path == "/api/health":
                    self._send(
                        200,
                        {
                            "ok": True,
                            "counts": api.store.counts(),
                            "counts_by_pipeline": api.store.counts_by_pipeline(),
                            "tools": {"backend": api._tool_state()},
                        },
                    )
                    return
                if self.path == "/api/pipelines":
                    self._send(200, self._pipeline_payload())
                    return
                if self.path == "/api/settings":
                    self._send(200, api._settings_payload())
                    return
                if self.path == "/api/baselines":
                    payload: dict[str, object] = {
                        "selected": api.config.baseline,
                        "default": api.config.baseline,
                        "auto": [api.config.baseline],
                        "baselines": [],
                    }
                    if api.config.baselines_file is not None:
                        try:
                            registry = baselines.load_registry(
                                api.config.baselines_file
                            )
                        except baselines.BaselineError as exc:
                            self._send(
                                500, {"error": f"baseline registry: {exc}"}
                            )
                            return
                        payload = {
                            "selected": api.config.baseline,
                            "default": registry.default,
                            "auto": list(registry.auto),
                            "baselines": registry.as_public_list(),
                        }
                    self._send(200, payload)
                    return
                prefix = "/api/tasks/"
                if self.path.startswith(prefix):
                    delivery_id = self.path[len(prefix):].strip("/")
                    record = api.store.task_result(delivery_id)
                    if record is None:
                        self._send(404, {"error": "unknown task"})
                    else:
                        self._send(200, record)
                    return
                self._send(404, {"error": "not found"})

            def do_PUT(self):
                if not self._authorized():
                    self._send(401, {"error": "unauthorized"})
                    return
                if self.path == "/api/settings":
                    try:
                        body = self._body()
                    except (ValueError, json.JSONDecodeError):
                        self._send(400, {"error": "invalid JSON body"})
                        return
                    raw = body.get("cpp_params")
                    params, errors = normalize_cpp_params(raw)
                    if errors:
                        self._send(400, {"ok": False, "error": "; ".join(errors)})
                        return
                    provided = raw if isinstance(raw, dict) else {}
                    explicit = {
                        key: params[key]
                        for key in provided
                        if key in CPP_PARAM_DEFAULTS
                    }
                    if explicit:
                        api.store.save_setting(
                            CPP_PARAMS_SETTING,
                            json.dumps(explicit, sort_keys=True),
                        )
                    else:
                        api.store.delete_setting(CPP_PARAMS_SETTING)
                    self._send(200, {"ok": True, **api._settings_payload()})
                    return
                if self.path != "/api/pipelines":
                    self._send(404, {"error": "not found"})
                    return
                try:
                    body = self._body()
                except (ValueError, json.JSONDecodeError):
                    self._send(400, {"error": "invalid JSON body"})
                    return
                expected = str(body.get("expected_revision") or "")
                current = api.store.pipeline_revision()
                if expected and expected != current:
                    self._send(
                        409,
                        {
                            "ok": False,
                            "error": "pipeline configuration changed; refresh and retry",
                            "revision": current,
                        },
                    )
                    return
                payload = body.get("pipelines")
                if not isinstance(payload, dict):
                    self._send(400, {"error": "pipelines must be an object"})
                    return
                try:
                    _, revision = api.store.save_pipeline_configs(payload)
                except pipelines.PipelineConfigError as exc:
                    self._send(400, {"ok": False, "error": str(exc)})
                    return
                self._send(
                    200,
                    {"ok": True, "revision": revision, **self._pipeline_payload()},
                )

            def do_POST(self):
                if not self._authorized():
                    self._send(401, {"error": "unauthorized"})
                    return
                if self.path == "/api/pipelines/probe":
                    try:
                        body = self._body()
                    except (ValueError, json.JSONDecodeError):
                        self._send(400, {"error": "invalid JSON body"})
                        return
                    name = str(body.get("pipeline") or pipelines.BACKEND)
                    if name != pipelines.BACKEND:
                        self._send(
                            400,
                            {"error": "only the backend pipeline can be probed"},
                        )
                        return
                    self._send(200, api._probe_backend())
                    return
                if self.path != "/api/tasks":
                    self._send(404, {"error": "not found"})
                    return
                try:
                    body = self._body()
                except (ValueError, json.JSONDecodeError):
                    self._send(400, {"error": "invalid JSON body"})
                    return
                callback_url = str(body.get("callback_url") or "").strip()
                if not callback_url:
                    self._send(400, {"error": "callback_url is required"})
                    return
                raw_pipelines = body.get("pipelines", "auto")
                baseline = str(
                    body.get("baseline") or api.config.baseline
                ).strip()
                spec: baselines.BaselineSpec | None = None
                if api.config.baselines_file is not None:
                    try:
                        spec = baselines.load_registry(
                            api.config.baselines_file
                        ).get(baseline)
                    except baselines.BaselineError as exc:
                        self._send(400, {"error": str(exc)})
                        return
                    if not spec.available:
                        self._send(
                            400,
                            {
                                "error": (
                                    f"baseline {baseline!r} is not available "
                                    "on this runner"
                                )
                            },
                        )
                        return

                def choose(branch: str) -> tuple[str, ...]:
                    selected = _select_pipelines(
                        raw_pipelines, branch, baseline, api.pipelines_for
                    )
                    if spec is None:
                        return selected
                    allowed = spec.supported_pipelines
                    unsupported = [
                        name for name in selected if name not in allowed
                    ]
                    if not unsupported:
                        return selected
                    if raw_pipelines not in (None, "", "auto"):
                        raise ValueError(
                            f"baseline {baseline!r} supports only "
                            f"{list(allowed)}"
                        )
                    return tuple(
                        name for name in selected if name in allowed
                    ) or (pipelines.PERF,)

                try:
                    params = _request_params(body.get("params"))
                except ParamError as exc:
                    self._send(400, {"error": str(exc)})
                    return
                commit = str(body.get("commit") or "").strip()
                if commit:
                    try:
                        refs = list_remote_branches(api.config)
                        target = resolve_target(commit, refs, api.config)
                    except (PollError, ResolutionError) as exc:
                        self._send(400, {"error": str(exc)})
                        return
                    branch_label = str(
                        body.get("branch_label") or target.label
                    ).strip()
                    try:
                        selected = choose(target.label)
                    except ValueError as exc:
                        self._send(400, {"error": str(exc)})
                        return
                    self._enqueue(
                        callback_url=callback_url,
                        branch_label=branch_label,
                        sha=target.sha,
                        local_path=None,
                        selected=selected,
                        baseline=baseline,
                        params=params,
                    )
                    return
                raw_path = str(body.get("pycircuit_path") or "")
                if not raw_path:
                    self._send(
                        400, {"error": "pycircuit_path or commit is required"}
                    )
                    return
                source, error = resolve_local_path(api.config, raw_path)
                if error is not None:
                    self._send(400, {"error": error})
                    return
                branch_label = str(
                    body.get("branch_label") or "local:" + source.name
                ).strip()
                try:
                    selected = choose(branch_label)
                except ValueError as exc:
                    self._send(400, {"error": str(exc)})
                    return
                self._enqueue(
                    callback_url=callback_url,
                    branch_label=branch_label,
                    sha=local_source_sha(source),
                    local_path=str(source),
                    selected=selected,
                    baseline=baseline,
                    params=params,
                )

            def _enqueue(
                self,
                *,
                callback_url: str,
                branch_label: str,
                sha: str,
                local_path: str | None,
                selected: Sequence[str],
                baseline: str,
                params: dict[str, Any] | None = None,
            ) -> None:
                if params:
                    # Parameterised runs get their own branch label so they
                    # never overwrite the plain-branch baseline (same rule
                    # as the Feishu manual command).
                    branch_label = f"{branch_label} [{params_label(params)}]"
                base_id = "local:" + str(uuid.uuid4())
                tasks: list[dict[str, str]] = []
                warnings: list[str] = []
                for pipeline in selected:
                    delivery_id = pipelines.delivery_id(base_id, pipeline)
                    queued = api.store.enqueue_local(
                        delivery_id=delivery_id,
                        branch_label=branch_label,
                        sha=sha,
                        callback_url=callback_url,
                        local_path=local_path,
                        pipeline=pipeline,
                        baseline=baseline,
                        params={"baseline": baseline, **(params or {})},
                    )
                    if queued:
                        tasks.append({"pipeline": pipeline, "task_id": delivery_id})
                    else:
                        warnings.append(f"{pipeline}: duplicate delivery id")
                if not tasks:
                    self._send(409, {"error": "duplicate delivery id"})
                    return
                api.wake_worker()
                LOGGER.info(
                    "task queued via API: %s %s pipelines=%s callback=%s",
                    base_id,
                    branch_label,
                    ",".join(selected),
                    callback_url,
                )
                primary = next(
                    (
                        item
                        for item in tasks
                        if item["pipeline"] == pipelines.PERF
                    ),
                    tasks[0],
                )
                self._send(
                    200,
                    {
                        "task_id": primary["task_id"],
                        "queued": True,
                        "branch": branch_label,
                        "sha": sha,
                        "tasks": tasks,
                        "warnings": warnings,
                        "params": params,
                    },
                )

        return Handler
