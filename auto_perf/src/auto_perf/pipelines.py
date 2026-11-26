"""Pipeline identities, whitelist matching, and editable configuration.

`perf` is the always-on mainline. `mt` (multi-thread throughput) and
`backend` (Verilog + Yosys resource counts + Vivado PPA) are opt-in per
branch through user-managed regular expressions.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any, Iterable, Mapping, Sequence


PERF = "perf"
MT = "mt"
BACKEND = "backend"
PIPELINES: tuple[str, ...] = (PERF, MT, BACKEND)

MAX_PATTERNS = 32
MAX_PATTERN_CHARS = 200
MAX_THREAD_TIERS = 8
MAX_THREAD_VALUE = 64

DIRECTIVES: tuple[str, ...] = (
    "default",
    "AreaOptimized_high",
    "AreaMultThresholdDSP",
    "AlternateRoutability",
    "PerformanceOptimized",
    "LogicCompaction",
)

DEFAULT_MT: dict[str, Any] = {
    "enabled": True,
    "patterns": [],
    # 池宽档（--cpp-parallel-instances）：1=串行基线，0=每核一 worker。
    "threads": [1, 0, 2, 4, 8],
    "timeout_s": 7200,
}

DEFAULT_BACKEND: dict[str, Any] = {
    "enabled": False,
    "patterns": [],
    "part": "xcku5p-ffva676-2-e",
    "clock_ns": 10.0,
    "top": "v5_superscalar_v5_core",
    "directive": "default",
    "timeout_s": 14400,
    "max_threads": 8,
    "vivado_bin": "/opt/Xilinx/2026.2/Vivado/bin/vivado",
    "license_file": "/home/ubuntu/.Xilinx/licenses/Xilinx.lic",
    "yosys_bin": "yosys",
    "yosys_timeout_s": 3600,
    "yosys_area": False,
    "yosys_area_timeout_s": 7200,
    "synth_only": True,
}

_DEFAULTS: dict[str, dict[str, Any]] = {
    MT: DEFAULT_MT,
    BACKEND: DEFAULT_BACKEND,
}

_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_TOP_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
_SAFE_PATH_RE = re.compile(r"^[^\n\r\x00]+$")


@dataclass(frozen=True)
class PipelineConfigError(ValueError):
    """One or more pipeline configuration fields were rejected."""

    errors: tuple[str, ...]

    def __str__(self) -> str:
        return "; ".join(self.errors)


def defaults(name: str) -> dict[str, Any]:
    """Return a deep-enough copy of one pipeline's default configuration."""

    if name not in _DEFAULTS:
        raise KeyError(name)
    return json.loads(json.dumps(_DEFAULTS[name]))


def _as_int(value: object, field: str, errors: list[str]) -> int:
    try:
        number = int(value)  # bool is an int subclass; reject it explicitly
    except (TypeError, ValueError):
        errors.append(f"{field} must be an integer")
        return 0
    if isinstance(value, bool):
        errors.append(f"{field} must be an integer")
        return 0
    return number


def validate_patterns(value: object) -> tuple[list[str], list[str]]:
    """Compile the branch whitelist; one regular expression per entry."""

    errors: list[str] = []
    if value is None:
        return [], errors
    if not isinstance(value, (list, tuple)):
        return [], ["patterns must be a list of regular expressions"]
    patterns: list[str] = []
    for raw in value:
        if not isinstance(raw, str):
            errors.append("each pattern must be a string")
            continue
        pattern = raw.strip()
        if not pattern:
            continue
        if len(pattern) > MAX_PATTERN_CHARS:
            errors.append(
                f"pattern is longer than {MAX_PATTERN_CHARS} characters"
            )
            continue
        try:
            re.compile(pattern)
        except re.error as exc:
            errors.append(f"invalid pattern {pattern!r}: {exc}")
            continue
        patterns.append(pattern)
    if len(patterns) > MAX_PATTERNS:
        errors.append(f"at most {MAX_PATTERNS} patterns are allowed")
    return patterns, errors


def validate_threads(value: object) -> tuple[list[int], list[str]]:
    """Normalize the multi-thread tiers into a sorted unique integer list."""

    errors: list[str] = []
    if isinstance(value, str):
        raw_values: Sequence[object] = [
            part for part in re.split(r"[,;\s]+", value) if part
        ]
    elif isinstance(value, (list, tuple)):
        raw_values = value
    else:
        return [], ["threads must be a list of integers"]
    tiers: list[int] = []
    for raw in raw_values:
        if isinstance(raw, bool):
            errors.append("threads must contain integers")
            continue
        try:
            tier = int(raw)
        except (TypeError, ValueError):
            errors.append(f"invalid thread tier: {raw!r}")
            continue
        if not (0 <= tier <= MAX_THREAD_VALUE):
            errors.append(
                f"thread tier must be between 0 and {MAX_THREAD_VALUE}"
                " (0 = auto pool width)"
            )
            continue
        if tier not in tiers:
            tiers.append(tier)
    if not tiers:
        errors.append("at least one thread tier is required")
    if len(tiers) > MAX_THREAD_TIERS:
        errors.append(f"at most {MAX_THREAD_TIERS} thread tiers are allowed")
    tiers.sort()
    return tiers, errors


def _validate_common(
    payload: Mapping[str, Any], *, name: str, errors: list[str]
) -> None:
    if name not in _DEFAULTS:
        errors.append(f"unknown pipeline: {name}")
        return
    if "enabled" in payload and not isinstance(payload["enabled"], bool):
        errors.append("enabled must be a boolean")
    patterns, pattern_errors = validate_patterns(payload.get("patterns"))
    errors.extend(pattern_errors)
    timeout = payload.get("timeout_s")
    if timeout is not None:
        try:
            if int(timeout) <= 0:
                errors.append("timeout_s must be positive")
        except (TypeError, ValueError):
            errors.append("timeout_s must be an integer")


def validate_mt(payload: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Validate one multi-thread pipeline configuration payload."""

    config = defaults(MT)
    errors: list[str] = []
    _validate_common(payload, name=MT, errors=errors)
    if "patterns" in payload:
        config["patterns"], _ = validate_patterns(payload.get("patterns"))
    if "threads" in payload:
        config["threads"], thread_errors = validate_threads(payload.get("threads"))
        errors.extend(thread_errors)
    if "enabled" in payload:
        config["enabled"] = bool(payload["enabled"])
    if "timeout_s" in payload:
        config["timeout_s"] = _as_int(payload["timeout_s"], "timeout_s", errors)
    return config, errors


def validate_backend(
    payload: Mapping[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Validate one backend (Yosys + Vivado) pipeline configuration payload."""

    config = defaults(BACKEND)
    errors: list[str] = []
    _validate_common(payload, name=BACKEND, errors=errors)
    if "patterns" in payload:
        config["patterns"], _ = validate_patterns(payload.get("patterns"))
    if "enabled" in payload:
        config["enabled"] = bool(payload["enabled"])
    if "part" in payload:
        part = str(payload.get("part") or "").strip()
        if not _PART_RE.fullmatch(part):
            errors.append(f"invalid Vivado part: {part!r}")
        else:
            config["part"] = part
    if "clock_ns" in payload:
        try:
            clock = float(payload["clock_ns"])
            if not (0.1 <= clock <= 1000.0):
                errors.append("clock_ns must be between 0.1 and 1000")
            else:
                config["clock_ns"] = clock
        except (TypeError, ValueError):
            errors.append("clock_ns must be a number")
    if "top" in payload:
        top = str(payload.get("top") or "").strip()
        if not _TOP_RE.fullmatch(top):
            errors.append(f"invalid Verilog top: {top!r}")
        else:
            config["top"] = top
    if "directive" in payload:
        directive = str(payload.get("directive") or "").strip()
        if directive not in DIRECTIVES:
            errors.append(f"invalid synth_design directive: {directive!r}")
        else:
            config["directive"] = directive
    for key in ("timeout_s", "yosys_timeout_s", "yosys_area_timeout_s"):
        if key in payload:
            config[key] = _as_int(payload[key], key, errors)
            if config[key] <= 0:
                errors.append(f"{key} must be positive")
    if "max_threads" in payload:
        config["max_threads"] = _as_int(
            payload["max_threads"], "max_threads", errors
        )
        if not (1 <= config["max_threads"] <= 64):
            errors.append("max_threads must be between 1 and 64")
    for key in ("vivado_bin", "license_file", "yosys_bin"):
        if key in payload:
            value = str(payload.get(key) or "").strip()
            if key in ("yosys_bin", "license_file") and not value:
                # Empty yosys_bin disables Yosys; empty license_file falls
                # back to XILINXD_LICENSE_FILE from the container env.
                config[key] = ""
            elif not value or not _SAFE_PATH_RE.fullmatch(value):
                errors.append(f"{key} must be a non-empty path")
            else:
                config[key] = value
    if "yosys_timeout_s" in payload:
        config["yosys_timeout_s"] = _as_int(
            payload["yosys_timeout_s"], "yosys_timeout_s", errors
        )
    for key in ("yosys_area", "synth_only"):
        if key in payload:
            if not isinstance(payload[key], bool):
                errors.append(f"{key} must be a boolean")
            else:
                config[key] = bool(payload[key])
    return config, errors


def normalize(
    name: str, payload: Mapping[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """Validate any editable pipeline configuration by name."""

    if name == MT:
        return validate_mt(payload)
    if name == BACKEND:
        return validate_backend(payload)
    raise KeyError(name)


def config_revision(configs: Mapping[str, Mapping[str, Any]]) -> str:
    """Stable short revision over the editable pipeline configuration."""

    encoded = json.dumps(configs, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(encoded.encode("utf-8")).hexdigest()[:16]


def match_patterns(patterns: Iterable[str], branch: str) -> bool:
    """True when any whitelist expression matches the branch name."""

    for pattern in patterns:
        try:
            if re.search(pattern, branch):
                return True
        except re.error:
            # Validation rejects these; be defensive for stale DB rows.
            continue
    return False


def pipelines_for_branch(
    *,
    branch: str,
    mt_config: Mapping[str, Any] | None,
    backend_config: Mapping[str, Any] | None,
) -> tuple[str, ...]:
    """The pipelines that should run for one branch: perf always, others opt-in."""

    selected: list[str] = [PERF]
    for name, config in ((MT, mt_config), (BACKEND, backend_config)):
        if not config or not config.get("enabled"):
            continue
        patterns = config.get("patterns") or []
        if match_patterns(patterns, branch):
            selected.append(name)
    return tuple(selected)


def delivery_id(base: str, pipeline: str) -> str:
    """Keep the historical perf delivery id; suffix opt-in pipelines."""

    if pipeline == PERF:
        return base
    return f"{base}:{pipeline}"
