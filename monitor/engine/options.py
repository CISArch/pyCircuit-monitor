"""Unified optimization options for every baseline.

baselines/options.yaml defines defaults and per-baseline overrides for the
generation / build / run option families. Resolution order (high to low):
task knobs.options > SQLite options setting > yaml defaults > overrides.
The resolved values are translated into PYC_OPT_* environment variables
injected into every task; davinci additionally receives PYC_CPP_PARAMS JSON
so build_pycircuit_module keeps working unchanged.
"""

from __future__ import annotations

from functools import lru_cache
import json
import os
from pathlib import Path
from typing import Any

import yaml

from ..settings import Settings

_CATEGORIES = ("generate", "build", "run")

# generate keys consumed by davinci build_pycircuit_module via PYC_CPP_PARAMS.
_CPP_PARAMS_KEYS = (
    "hierarchy", "noinline", "logic_depth", "compile_budget", "split",
    "pch", "shard_threshold_lines", "shard_threshold_bytes",
    "shard_max_ast_nodes",
)


def options_file(settings: Settings) -> Path:
    if settings.options_file is not None:
        return settings.options_file
    return Path(__file__).resolve().parents[2] / "baselines" / "options.yaml"


@lru_cache(maxsize=8)
def _load_cached(path: str, mtime_ns: int) -> dict[str, Any]:
    payload = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(payload, dict):
        raise ValueError("options file must be a mapping")
    return payload


def load(settings: Settings) -> dict[str, Any]:
    path = options_file(settings)
    try:
        stat = path.stat()
    except OSError:
        return {"defaults": {}, "overrides": {}}
    return _load_cached(str(path), stat.st_mtime_ns)


def _merge(base: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
    merged = {category: dict(base.get(category) or {}) for category in _CATEGORIES}
    for category, values in (override or {}).items():
        if category in merged and isinstance(values, dict):
            merged[category].update(values)
    return merged


def resolve(
    settings: Settings,
    baseline: str,
    *,
    knobs_options: dict[str, Any] | None = None,
    db_settings: dict[str, str] | None = None,
) -> dict[str, str]:
    """Merge every override layer into a flat PYC_OPT_* environment dict."""

    spec = load(settings)
    defaults = spec.get("defaults") or {}
    overrides = (spec.get("overrides") or {}).get(baseline) or {}
    resolved = _merge(defaults, overrides)

    db = db_settings or {}
    legacy_params = db.get("cpp:params")
    if legacy_params:
        try:
            resolved = _merge(resolved, {"generate": json.loads(legacy_params)})
        except ValueError:
            pass
    options_setting = db.get("options")
    if options_setting:
        try:
            resolved = _merge(resolved, json.loads(options_setting))
        except ValueError:
            pass
    resolved = _merge(resolved, knobs_options)

    env: dict[str, str] = {}
    for category, values in resolved.items():
        for name, value in values.items():
            key = "PYC_OPT_" + (category + "_" + name).upper()
            env[key] = _stringify(value)
    return env


def cpp_params_json(resolved_env: dict[str, str]) -> str:
    """Build the davinci PYC_CPP_PARAMS JSON from resolved PYC_OPT_* values."""

    params: dict[str, Any] = {}
    for name in _CPP_PARAMS_KEYS:
        key = "PYC_OPT_GENERATE_" + name.upper()
        if key in resolved_env:
            params[name] = _typed(resolved_env[key])
    return json.dumps(params, sort_keys=True)


def _stringify(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


def _typed(raw: str) -> Any:
    if raw in ("0", "1"):
        return raw == "1"
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        return raw
