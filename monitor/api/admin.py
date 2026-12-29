"""Settings, pipelines, refs and baseline registry endpoints."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..engine import pipelines
from ..engine.config import (
    CPP_PARAM_DEFAULTS,
    CPP_PARAMS_SETTING,
    normalize_cpp_params,
)
from ..engine import options
from ..integrations.github import list_pulls
from ..store.repo import Repo
from .tasks import default_baseline, error

router = APIRouter()

_PERF_INFO: dict[str, Any] = {
    "readonly": True,
    "label": "性能主线",
    "description": "所有分支自动执行；双后端吞吐矩阵，旧的结果口径保持不变。",
}


def _cpp_settings(repo: Repo) -> dict[str, Any]:
    explicit: dict[str, Any] = {}
    stored = repo.get_setting(CPP_PARAMS_SETTING)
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
    params, _errors = normalize_cpp_params(explicit)
    return {
        "cpp_params": params,
        "cpp_params_default": dict(CPP_PARAM_DEFAULTS),
        "cpp_params_explicit": explicit,
        "cpp_params_source": "ui" if explicit else "default",
    }


@router.get("/settings/cpp")
def get_cpp_settings(request: Request) -> dict[str, Any]:
    return _cpp_settings(request.app.state.repo)


@router.put("/settings/cpp")
async def put_cpp_settings(request: Request):
    repo: Repo = request.app.state.repo
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return error(400, "bad_request", "invalid JSON body")
    if not isinstance(body, dict):
        return error(400, "bad_request", "body must be a JSON object")

    raw = body.get("cpp_params")
    params, errors = normalize_cpp_params(raw)
    if errors:
        return error(400, "bad_request", "; ".join(errors))
    provided = raw if isinstance(raw, dict) else {}
    explicit = {key: params[key] for key in provided if key in CPP_PARAM_DEFAULTS}
    if explicit:
        repo.set_setting(
            CPP_PARAMS_SETTING,
            json.dumps(explicit, ensure_ascii=False, sort_keys=True),
        )
    else:
        repo.delete_setting(CPP_PARAMS_SETTING)
    return {"ok": True, **_cpp_settings(repo)}


def _tool_state(request: Request) -> dict[str, Any]:
    probed = getattr(request.app.state, "backend_probe", None)
    if not isinstance(probed, dict):
        return {
            "available": None,
            "version": None,
            "yosys_version": None,
            "checked_at": None,
            "error": None,
        }
    return {
        "available": bool(probed.get("available")),
        "version": probed.get("version") or None,
        "yosys_version": probed.get("yosys_version") or None,
        "checked_at": probed.get("checked_at") or None,
        "error": probed.get("error") or None,
    }


def _pipeline_payload(request: Request) -> dict[str, Any]:
    repo: Repo = request.app.state.repo
    stored = repo.pipeline_configs()
    configs: dict[str, dict[str, Any]] = {}
    for name in (pipelines.MT, pipelines.BACKEND):
        entry = stored.get(name)
        configs[name] = entry["config"] if entry else pipelines.defaults(name)
    return {
        "revision": str(repo.pipeline_revision()),
        "pipelines": {
            "perf": dict(_PERF_INFO),
            pipelines.MT: configs[pipelines.MT],
            pipelines.BACKEND: configs[pipelines.BACKEND],
        },
        "tools": {"backend": _tool_state(request)},
    }


@router.get("/pipelines")
def get_pipelines(request: Request) -> dict[str, Any]:
    return _pipeline_payload(request)


@router.put("/pipelines")
async def put_pipelines(request: Request):
    repo: Repo = request.app.state.repo
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return error(400, "bad_request", "invalid JSON body")
    if not isinstance(body, dict):
        return error(400, "bad_request", "body must be a JSON object")

    expected = str(body.get("expected_revision") or "").strip()
    current = repo.pipeline_revision()
    if expected and expected != str(current):
        return JSONResponse(
            {
                "ok": False,
                "error": "pipeline configuration changed; refresh and retry",
                "code": "conflict",
                "revision": str(current),
            },
            status_code=409,
        )

    payload = body.get("pipelines")
    if not isinstance(payload, dict):
        return error(400, "bad_request", "pipelines must be an object")

    configs: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    for name, raw in payload.items():
        if name not in (pipelines.MT, pipelines.BACKEND):
            errors.append(f"unknown pipeline: {name}")
            continue
        if not isinstance(raw, dict):
            errors.append(f"{name}: configuration must be an object")
            continue
        config, config_errors = pipelines.normalize(name, raw)
        errors.extend(f"{name}: {message}" for message in config_errors)
        if not config_errors:
            configs[name] = config
    if errors:
        return error(400, "bad_request", "; ".join(errors))

    for name, config in configs.items():
        repo.save_pipeline(name, config)
    return {"ok": True, **_pipeline_payload(request)}


def _probe(options: dict[str, Any]) -> dict[str, Any]:
    from ..engine.backend_runner import probe_backend
    from ..engine.config import Config

    return probe_backend(Config.from_env(), options)


@router.post("/pipelines/probe")
async def probe_pipelines(request: Request):
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        body = {}
    if not isinstance(body, dict):
        return error(400, "bad_request", "body must be a JSON object")

    name = str(body.get("pipeline") or pipelines.BACKEND)
    if name != pipelines.BACKEND:
        return error(400, "bad_request", "only the backend pipeline can be probed")

    repo: Repo = request.app.state.repo
    stored = repo.pipeline_configs().get(pipelines.BACKEND)
    options = stored["config"] if stored else pipelines.defaults(pipelines.BACKEND)
    try:
        result = await run_in_threadpool(_probe, options)
    except (OSError, ValueError) as exc:
        return error(500, "internal", f"probe failed: {type(exc).__name__}")
    request.app.state.backend_probe = result
    return result


@router.get("/refs")
def get_refs(request: Request) -> dict[str, Any]:
    repo: Repo = request.app.state.repo
    branches = [
        {"branch": str(row.get("branch") or ""), "sha": str(row.get("sha") or "")}
        for row in repo.list_refs()
    ]
    return {"available": True, "branches": branches}


@router.get("/pulls")
def get_pulls(request: Request) -> dict[str, Any]:
    return list_pulls(request.app.state.settings)


def _options_db(repo: Repo) -> dict[str, Any]:
    raw = repo.get_setting("options")
    return json.loads(raw) if raw else {}


def _option_effective(
    spec: dict[str, Any], db: dict[str, Any], baseline: str, category: str, name: str
) -> Any:
    override = ((spec.get("overrides") or {}).get(baseline) or {}).get(category, {})
    return (db.get(category) or {}).get(
        name,
        override.get(name, (spec.get("defaults", {}).get(category, {}) or {}).get(name)),
    )


@router.get("/settings/options")
def get_options_settings(request: Request) -> dict[str, Any]:
    """Flattened option list with per-baseline effective values for the UI."""

    settings = request.app.state.settings
    repo: Repo = request.app.state.repo
    spec = options.load(settings)
    db = _options_db(repo)
    baselines = [b["id"] for b in repo.list_baselines()] or ["davinci", "rocket"]
    listing: list[dict[str, Any]] = []
    for category in options._CATEGORIES:
        defaults_cat = spec.get("defaults", {}).get(category, {}) or {}
        names: set[str] = set(defaults_cat)
        names.update((db.get(category) or {}).keys())
        for baseline in baselines:
            names.update(
                ((spec.get("overrides") or {}).get(baseline) or {})
                .get(category, {})
                .keys()
            )
        for name in sorted(names):
            listing.append(
                {
                    "category": category,
                    "name": name,
                    "default": defaults_cat.get(name),
                    "db": (db.get(category) or {}).get(name),
                    "effective": {
                        baseline: _option_effective(
                            spec, db, baseline, category, name
                        )
                        for baseline in baselines
                    },
                }
            )
    return {"options": listing, "db": db}


@router.put("/settings/options")
async def put_options_settings(request: Request) -> Any:
    repo: Repo = request.app.state.repo
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return error(400, "bad_request", "invalid JSON body")
    if not isinstance(body, dict):
        return error(400, "bad_request", "body must be a JSON object")
    cleaned: dict[str, Any] = {}
    for category, values in body.items():
        if category not in ("generate", "build", "run"):
            return error(400, "bad_category", "unknown category: " + str(category))
        if not isinstance(values, dict):
            return error(400, "bad_request", category + " must be an object")
        cleaned[category] = {str(k): v for k, v in values.items() if v is not None}
    repo.set_setting("options", json.dumps(cleaned, sort_keys=True))
    settings = request.app.state.settings
    spec = options.load(settings)
    raw = repo.get_setting("options")
    return {
        "ok": True,
        "db": json.loads(raw) if raw else {},
        "defaults": spec.get("defaults") or {},
        "overrides": spec.get("overrides") or {},
    }


@router.get("/baselines")
def get_baselines(request: Request) -> dict[str, Any]:
    repo: Repo = request.app.state.repo
    rows = repo.list_baselines()
    default = default_baseline(repo)
    auto = [
        part.strip()
        for part in (repo.get_setting("baselines:auto") or "").split(",")
        if part.strip()
    ] or ([default] if default else [])
    return {
        "selected": default,
        "default": default,
        "auto": auto,
        "baselines": rows,
    }
