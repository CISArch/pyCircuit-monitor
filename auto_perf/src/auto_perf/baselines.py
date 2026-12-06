"""Baseline registry and adapters.

A *baseline* is the design/data tree that a test run targets (a private
baseline, an open-source CPU baseline, ...).  The runner itself is
baseline-agnostic: everything design-specific comes from ``baselines.yaml``
and the adapter named there.

Phase 1 only needs the registry + a small adapter surface; the trace-matrix
runner still consumes the resolved paths through ``Config`` so the existing
pipelines keep working unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
import os
import re

import yaml


class BaselineError(ValueError):
    """Invalid registry file or unknown baseline id."""


VISIBILITIES = {"private", "public"}
MODES = {"trace-matrix", "program"}
_ADAPTERS = {"davinci", "riscv_cpu", "pycircuit"}
_CASE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _resolve(base: Path, raw: object) -> Path | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    path = Path(os.path.expandvars(os.path.expanduser(text)))
    if not path.is_absolute():
        path = base / path
    return path.resolve()


@dataclass(frozen=True)
class CaseSpec:
    """One program-mode test case run by a baseline adapter."""

    id: str
    command: tuple[str, ...]
    timeout_s: int = 3600
    env: Mapping[str, str] = field(default_factory=dict)

    def as_public_dict(self) -> dict[str, Any]:
        return {"id": self.id, "timeout_s": self.timeout_s}


@dataclass(frozen=True)
class BaselineSpec:
    """One entry in ``baselines.yaml``."""

    id: str
    adapter: str
    root: Path
    visibility: str = "private"
    mode: str = "trace-matrix"
    top: str = ""
    traces: Path | None = None
    align_script: Path | None = None
    generate_script: Path | None = None
    include_dir: Path | None = None
    build_command: tuple[str, ...] = ()
    entry: Path | None = None
    model_config: Path | None = None
    description: str = ""
    cases: tuple[CaseSpec, ...] = ()
    stage_paths: tuple[Path, ...] = ()
    cpp_snapshot: Path | None = None
    cpp_module: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @property
    def available(self) -> bool:
        if not self.root.is_dir():
            return False
        if self.mode == "trace-matrix":
            return True
        if not self.cases or not self.stage_paths:
            return False
        if any(not path.exists() for path in self.stage_paths):
            return False
        for case in self.cases:
            if len(case.command) > 1 and case.command[0] in {"bash", "sh"}:
                script = Path(case.command[1])
                if not script.is_absolute():
                    script = self.root / script
                if not script.is_file():
                    return False
        return True

    @property
    def supports_trace_matrix(self) -> bool:
        return self.mode == "trace-matrix"

    @property
    def supported_pipelines(self) -> tuple[str, ...]:
        if self.mode == "trace-matrix":
            return ("perf", "mt", "backend")
        return ("perf",)

    def as_public_dict(self) -> dict[str, Any]:
        """JSON-safe view for the HTTP API (no filesystem paths)."""

        return {
            "id": self.id,
            "adapter": self.adapter,
            "visibility": self.visibility,
            "mode": self.mode,
            "top": self.top,
            "description": self.description,
            "available": self.available,
            "supports_trace_matrix": self.supports_trace_matrix,
            "cases": [case.id for case in self.cases],
            "pipelines": list(self.supported_pipelines),
        }


@dataclass(frozen=True)
class BaselineRegistry:
    path: Path
    default: str
    specs: Mapping[str, BaselineSpec]
    auto: tuple[str, ...] = ()

    def get(self, name: str | None = None) -> BaselineSpec:
        baseline_id = (name or self.default).strip()
        try:
            return self.specs[baseline_id]
        except KeyError as exc:
            known = ", ".join(sorted(self.specs)) or "(empty)"
            raise BaselineError(
                f"unknown baseline {baseline_id!r}; known: {known}"
            ) from exc

    def select(self, name: str | None = None) -> BaselineSpec:
        return self.get(name)

    def as_public_list(self) -> list[dict[str, Any]]:
        return [spec.as_public_dict() for spec in self.specs.values()]


def _relative_to_root(root: Path, path: Path, label: str) -> Path:
    if path != root and not path.is_relative_to(root):
        raise BaselineError(f"{label} must stay under the baseline root")
    return path


def _parse_cases(baseline_id: str, raw: object) -> tuple[CaseSpec, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)) or not raw:
        raise BaselineError(
            f"baseline {baseline_id!r}: cases must be a non-empty list"
        )
    cases: list[CaseSpec] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise BaselineError(
                f"baseline {baseline_id!r}: case #{index + 1} must be a mapping"
            )
        case_id = str(item.get("id") or "").strip()
        if not case_id or not _CASE_ID.fullmatch(case_id):
            raise BaselineError(
                f"baseline {baseline_id!r}: invalid case id {case_id!r}"
            )
        if case_id in seen:
            raise BaselineError(
                f"baseline {baseline_id!r}: duplicate case id {case_id!r}"
            )
        seen.add(case_id)
        command = item.get("command") or ()
        if isinstance(command, str):
            command = (command,)
        command = tuple(
            str(part) for part in command if str(part).strip()
        )
        if not command:
            raise BaselineError(
                f"baseline {baseline_id!r}: case {case_id!r} needs a command"
            )
        try:
            timeout_s = int(item.get("timeout_s") or 3600)
        except (TypeError, ValueError) as exc:
            raise BaselineError(
                f"baseline {baseline_id!r}: case {case_id!r} timeout_s must be an integer"
            ) from exc
        if timeout_s <= 0:
            raise BaselineError(
                f"baseline {baseline_id!r}: case {case_id!r} timeout_s must be positive"
            )
        env_raw = item.get("env") or {}
        if not isinstance(env_raw, Mapping):
            raise BaselineError(
                f"baseline {baseline_id!r}: case {case_id!r} env must be a mapping"
            )
        cases.append(
            CaseSpec(
                id=case_id,
                command=command,
                timeout_s=timeout_s,
                env={str(key): str(value) for key, value in env_raw.items()},
            )
        )
    return tuple(cases)


def _parse_stage_paths(
    baseline_id: str, root: Path, raw: object
) -> tuple[Path, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise BaselineError(
            f"baseline {baseline_id!r}: stage_paths must be a list"
        )
    paths: list[Path] = []
    for item in raw:
        resolved = _resolve(root, item)
        if resolved is None:
            continue
        paths.append(
            _relative_to_root(
                root, resolved, f"baseline {baseline_id!r}: stage path"
            )
        )
    return tuple(paths)


def _spec_from_mapping(
    baseline_id: str, raw: Mapping[str, Any], base: Path
) -> BaselineSpec:
    if not isinstance(raw, Mapping):
        raise BaselineError(f"baseline {baseline_id!r} must be a mapping")
    adapter = str(raw.get("adapter") or "").strip()
    if adapter not in _ADAPTERS:
        raise BaselineError(
            f"baseline {baseline_id!r}: unknown adapter {adapter!r} "
            f"(known: {', '.join(sorted(_ADAPTERS))})"
        )
    root = _resolve(base, raw.get("root") or f"baselines/{baseline_id}")
    if root is None:
        raise BaselineError(f"baseline {baseline_id!r}: root is required")
    visibility = str(raw.get("visibility") or "private").strip()
    if visibility not in VISIBILITIES:
        raise BaselineError(
            f"baseline {baseline_id!r}: visibility must be one of "
            f"{sorted(VISIBILITIES)}"
        )
    mode = str(raw.get("mode") or "trace-matrix").strip()
    if mode not in MODES:
        raise BaselineError(
            f"baseline {baseline_id!r}: mode must be one of {sorted(MODES)}"
        )
    if adapter == "davinci" and mode != "trace-matrix":
        raise BaselineError(
            f"baseline {baseline_id!r}: davinci adapter needs trace-matrix mode"
        )
    if adapter == "pycircuit" and mode != "program":
        raise BaselineError(
            f"baseline {baseline_id!r}: pycircuit adapter needs program mode"
        )
    cases = _parse_cases(baseline_id, raw.get("cases"))
    if adapter == "pycircuit" and not cases:
        raise BaselineError(
            f"baseline {baseline_id!r}: program adapter needs 'cases'"
        )
    stage_paths = _parse_stage_paths(baseline_id, root, raw.get("stage_paths"))
    if adapter == "pycircuit" and not stage_paths:
        raise BaselineError(
            f"baseline {baseline_id!r}: program adapter needs 'stage_paths'"
        )
    cpp_snapshot = _resolve(root, raw.get("cpp_snapshot"))
    if cpp_snapshot is not None:
        _relative_to_root(
            root, cpp_snapshot, f"baseline {baseline_id!r}: cpp_snapshot"
        )
    command = raw.get("build_command") or ()
    if isinstance(command, str):
        command = (command,)
    build_command = tuple(str(part) for part in command)
    return BaselineSpec(
        id=baseline_id,
        adapter=adapter,
        root=root,
        visibility=visibility,
        mode=mode,
        top=str(raw.get("top") or "").strip(),
        traces=_resolve(root, raw.get("traces")),
        align_script=_resolve(root, raw.get("align_script")),
        generate_script=_resolve(root, raw.get("generate_script")),
        include_dir=_resolve(root, raw.get("include_dir")),
        build_command=build_command,
        entry=_resolve(root, raw.get("entry")),
        model_config=_resolve(root, raw.get("model_config")),
        description=str(raw.get("description") or "").strip(),
        cases=cases,
        stage_paths=stage_paths,
        cpp_snapshot=cpp_snapshot,
        cpp_module=str(raw.get("cpp_module") or "").strip(),
        metadata={
            key: value
            for key, value in raw.items()
            if key
            not in {
                "adapter",
                "root",
                "visibility",
                "mode",
                "top",
                "traces",
                "align_script",
                "generate_script",
                "include_dir",
                "build_command",
                "entry",
                "model_config",
                "description",
                "cases",
                "stage_paths",
                "cpp_snapshot",
                "cpp_module",
            }
        },
    )


def load_registry(path: Path | str | None = None) -> BaselineRegistry:
    """Load and validate ``baselines.yaml``.

    ``path`` defaults to ``$AUTO_PERF_BASELINES`` or ``./baselines.yaml``.
    Relative ``root``/``traces`` entries are resolved against the registry
    file's directory.
    """

    raw_path = path or os.environ.get("AUTO_PERF_BASELINES") or "baselines.yaml"
    registry_path = Path(raw_path).expanduser().resolve()
    if not registry_path.is_file():
        raise BaselineError(f"baseline registry not found: {registry_path}")
    try:
        payload = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise BaselineError(
            f"could not read baseline registry {registry_path}: {exc}"
        ) from exc
    if not isinstance(payload, Mapping):
        raise BaselineError("baseline registry must be a mapping")
    raw_specs = payload.get("baselines")
    if not isinstance(raw_specs, Mapping) or not raw_specs:
        raise BaselineError("baseline registry needs a non-empty 'baselines'")
    base = registry_path.parent
    specs: dict[str, BaselineSpec] = {}
    for baseline_id, raw in raw_specs.items():
        name = str(baseline_id).strip()
        if not name or not name.replace("-", "").replace("_", "").isalnum():
            raise BaselineError(f"invalid baseline id: {baseline_id!r}")
        specs[name] = _spec_from_mapping(name, raw, base)
    default = str(payload.get("default") or next(iter(specs))).strip()
    if default not in specs:
        raise BaselineError(f"default baseline {default!r} is not defined")
    raw_auto = payload.get("auto")
    if raw_auto is None:
        auto: tuple[str, ...] = (default,)
    else:
        if isinstance(raw_auto, str):
            raw_auto = [raw_auto]
        if not isinstance(raw_auto, (list, tuple)):
            raise BaselineError("'auto' must be a list of baseline ids")
        auto = tuple(
            dict.fromkeys(
                str(item).strip() for item in raw_auto if str(item).strip()
            )
        )
        if not auto:
            auto = (default,)
        unknown = [name for name in auto if name not in specs]
        if unknown:
            raise BaselineError(
                f"unknown auto baseline(s): {', '.join(unknown)}"
            )
    return BaselineRegistry(registry_path, default, specs, auto)


def try_load_registry(
    path: Path | str | None = None,
) -> BaselineRegistry | None:
    """Best-effort loader for callers that keep a legacy fallback."""

    try:
        return load_registry(path)
    except BaselineError:
        return None
