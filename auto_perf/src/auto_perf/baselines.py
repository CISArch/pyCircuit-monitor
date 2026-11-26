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

import yaml


class BaselineError(ValueError):
    """Invalid registry file or unknown baseline id."""


VISIBILITIES = {"private", "public"}
MODES = {"trace-matrix", "program"}
_ADAPTERS = {"davinci", "riscv_cpu"}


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
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @property
    def available(self) -> bool:
        return self.root.is_dir()

    @property
    def supports_trace_matrix(self) -> bool:
        return self.mode == "trace-matrix"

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
        }


@dataclass(frozen=True)
class BaselineRegistry:
    path: Path
    default: str
    specs: Mapping[str, BaselineSpec]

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
    return BaselineRegistry(registry_path, default, specs)


def try_load_registry(
    path: Path | str | None = None,
) -> BaselineRegistry | None:
    """Best-effort loader for callers that keep a legacy fallback."""

    try:
        return load_registry(path)
    except BaselineError:
        return None
