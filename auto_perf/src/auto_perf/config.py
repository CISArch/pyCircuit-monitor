"""Environment-backed polling program configuration."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import shlex
import shutil

from . import baselines, pipelines


# settings 表键：控制台可改的 C++ 生成参数（JSON，见 CPP_PARAM_DEFAULTS）。
CPP_PARAMS_SETTING = "cpp:params"

# 私有 baseline 生成 C++ 的参数默认值（与 model/rtl/build_pycircuit_module.py 一致）。
CPP_PARAM_DEFAULTS: dict[str, object] = {
    "hierarchy": "flatten",
    "noinline": True,
    "logic_depth": 65535,
    "compile_budget": False,
    "split": "module",
    "pch": True,
    "shard_threshold_lines": 1000,
    "shard_threshold_bytes": 4 * 1024 * 1024,
    "shard_max_ast_nodes": 5000,
}

_CPP_ENUM_PARAMS = {
    "hierarchy": {"flatten", "hierarchical"},
    "split": {"module", "none"},
}


def normalize_cpp_params(
    payload: dict[str, object] | None,
) -> tuple[dict[str, object], list[str]]:
    """Merge a partial settings payload over the defaults; return (params, errors)."""

    params = dict(CPP_PARAM_DEFAULTS)
    errors: list[str] = []
    if payload is None:
        return params, errors
    if not isinstance(payload, dict):
        return params, ["cpp_params must be an object"]
    for key, value in payload.items():
        if key not in params:
            errors.append(f"unknown cpp param: {key}")
            continue
        default = params[key]
        if isinstance(default, bool):
            if not isinstance(value, bool):
                errors.append(f"{key} must be a boolean")
                continue
        elif isinstance(default, int):
            if isinstance(value, bool) or not isinstance(value, int):
                errors.append(f"{key} must be an integer")
                continue
            if value < 0:
                errors.append(f"{key} must not be negative")
                continue
        else:
            if not isinstance(value, str) or not value.strip():
                errors.append(f"{key} must be a non-empty string")
                continue
            value = value.strip()
        params[key] = value
    for key, allowed in _CPP_ENUM_PARAMS.items():
        if params[key] not in allowed:
            errors.append(
                f"{key} must be one of {sorted(allowed)}"
            )
    return params, errors


def _cpp_params_from_env() -> dict[str, object]:
    """AUTO_PERF_CPP_PARAMS (JSON) overrides the defaults; malformed values fail fast."""

    raw = os.environ.get("AUTO_PERF_CPP_PARAMS", "").strip()
    if not raw:
        return dict(CPP_PARAM_DEFAULTS)
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise ValueError("AUTO_PERF_CPP_PARAMS must be a JSON object") from exc
    params, errors = normalize_cpp_params(
        payload if isinstance(payload, dict) else None
    )
    if errors:
        raise ValueError("AUTO_PERF_CPP_PARAMS: " + "; ".join(errors))
    return params


def _positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


def _non_negative_int(name: str, default: int) -> int:
    """Parse an integer that may be 0 (often meaning 'no limit')."""

    raw = os.environ.get(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if value < 0:
        raise ValueError(f"{name} must not be negative")
    return value


def _discover_traces(
    root: Path, subdir: str = "model/tests/fixtures/traces"
) -> tuple[Path, ...]:
    """List PTO traces: AUTO_PERF_TRACE file/dir, or the baseline's trace dir."""
    raw = os.environ.get("AUTO_PERF_TRACE", "").strip()
    if raw:
        path = Path(raw).expanduser().resolve()
        if path.is_dir():
            return tuple(sorted(path.glob("*.pto.trace")))
        return (path,)
    default_dir = root / subdir if subdir else root
    return tuple(sorted(default_dir.glob("*.pto.trace")))


def _positive_float(name: str, default: float) -> float:
    raw = os.environ.get(name, str(default))
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


def _thread_tiers(name: str, default: str) -> tuple[int, ...]:
    raw = os.environ.get(name, default)
    tiers, errors = pipelines.validate_threads(raw)
    if errors:
        raise ValueError(f"{name}: {'; '.join(errors)}")
    return tuple(tiers)


_RISCV_GCC_CANDIDATES = (
    "/opt/Xilinx/2026.2/gnu/riscv/lin/bin/riscv64-unknown-elf-gcc",
)


def _riscv_gcc() -> str:
    """Resolve the riscv64 cross compiler used by program baselines."""

    configured = os.environ.get("AUTO_PERF_RISCV_GCC", "").strip()
    if configured:
        return configured
    found = shutil.which("riscv64-unknown-elf-gcc")
    if found:
        return found
    candidates = (
        *_RISCV_GCC_CANDIDATES,
        str(
            Path.home()
            / "Xilinx/2026.2/gnu/riscv/lin/bin/riscv64-unknown-elf-gcc"
        ),
    )
    return next((path for path in candidates if Path(path).is_file()), "")


def _auto_baselines(
    registry: "baselines.BaselineRegistry | None", raw: str
) -> tuple[str, ...]:
    """Baselines the poller tests automatically; default = registry auto."""

    names = tuple(
        dict.fromkeys(part.strip() for part in raw.split(",") if part.strip())
    )
    if names:
        if registry is not None:
            unknown = [name for name in names if name not in registry.specs]
            if unknown:
                raise ValueError(
                    "AUTO_PERF_AUTO_BASELINES has unknown baseline(s): "
                    + ", ".join(unknown)
                )
        return names
    return tuple(registry.auto) if registry is not None else ()


def _flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Config:
    """All paths, credentials, limits, and external command settings."""

    github_repo: str
    feishu_app_id: str
    feishu_app_secret: str
    feishu_chat_id: str
    davincioo_root: Path
    state_db: Path
    commit_cache: Path
    work_dir: Path
    log_dir: Path
    log_retention_days: int
    poll_interval_s: int
    poll_timeout_s: int
    build_timeout_s: int
    matrix_timeout_s: int
    drain_cycles: int
    treg_bits: int
    cxx: str
    matrix_build_jobs: int
    pycircuit_build_command: tuple[str, ...]
    traces: tuple[Path, ...]
    model_config: Path | None
    dry_run_feishu: bool
    cpp_pch: bool
    # C++ 生成参数（层级/逻辑深度/分片/PCH/编译预算），控制台可改。
    cpp_params: dict[str, object] = field(
        default_factory=lambda: dict(CPP_PARAM_DEFAULTS)
    )
    log_max_gb: int = 100
    area_enabled: bool = True
    area_yosys: str = "yosys"
    area_liberty: Path | None = None
    area_max_concurrent: int = 1
    area_timeout_s: int = 3600
    http_enabled: bool = True
    http_port: int = 8790
    http_bind: str = "0.0.0.0"
    http_token: str = ""
    local_roots: tuple[Path, ...] = ()
    dump_pass_ir: bool = True
    dump_pass_ir_phase: str = "after"
    dump_pass_ir_max_lines: int = 5000
    # 档位 = 发射期池宽 --cpp-parallel-instances 值（1=串行基线，0=每核一 worker）。
    mt_threads: tuple[int, ...] = (1, 0, 2, 4, 8)
    mt_timeout_s: int = 7200
    backend_timeout_s: int = 14400
    pipeline_build_jobs: int = 0
    yosys_bin: str = "yosys"
    yosys_timeout_s: int = 3600
    yosys_area: bool = False
    yosys_area_timeout_s: int = 7200
    vivado_bin: str = "/opt/Xilinx/2026.2/Vivado/bin/vivado"
    vivado_license_file: str = "/home/ubuntu/.Xilinx/licenses/Xilinx.lic"
    vivado_part: str = "xcku5p-ffva676-2-e"
    vivado_clock_ns: float = 10.0
    vivado_top: str = "v5_superscalar_v5_core"
    vivado_directive: str = "default"
    vivado_max_threads: int = 8
    # Baseline selection (Phase 1: process-wide; per-task comes later).
    baseline: str = "davinci"
    baseline_mode: str = "trace-matrix"
    baseline_top: str = ""
    baselines_file: Path | None = None
    baseline_entry: Path | None = None
    baseline_align: Path | None = None
    baseline_adapter: str = "davinci"
    baseline_cases: tuple[baselines.CaseSpec, ...] = ()
    baseline_stage_paths: tuple[Path, ...] = ()
    baseline_cpp_snapshot: Path | None = None
    baseline_cpp_module: str = ""
    auto_baselines: tuple[str, ...] = ()
    riscv_gcc: str = ""

    @property
    def supported_pipelines(self) -> tuple[str, ...]:
        if self.baseline_mode == "trace-matrix":
            return ("perf", "mt", "backend")
        return ("perf",)

    def for_baseline(self, name: str) -> "Config":
        """Return a copy of this config resolved for another baseline.

        Phase 3 uses this for per-task ``baseline`` selection while keeping
        the process-wide default from ``AUTO_PERF_BASELINE``.
        """

        baseline_id = (name or self.baseline).strip()
        if baseline_id == self.baseline:
            return self
        if self.baselines_file is None:
            raise ValueError(
                "per-task baseline selection needs AUTO_PERF_BASELINES"
            )
        registry = baselines.load_registry(self.baselines_file)
        spec = registry.get(baseline_id)
        trace_subdir = ""
        if spec.traces is not None:
            try:
                trace_subdir = str(spec.traces.relative_to(spec.root))
            except ValueError:
                trace_subdir = ""
        traces = (
            _discover_traces(spec.root, trace_subdir)
            if spec.supports_trace_matrix
            else ()
        )
        return replace(
            self,
            baseline=baseline_id,
            baseline_mode=spec.mode,
            baseline_top=spec.top,
            davincioo_root=spec.root,
            traces=traces,
            baseline_align=spec.align_script,
            baseline_entry=spec.entry,
            baseline_adapter=spec.adapter,
            baseline_cases=spec.cases,
            baseline_stage_paths=spec.stage_paths,
            baseline_cpp_snapshot=spec.cpp_snapshot,
            baseline_cpp_module=spec.cpp_module,
            model_config=spec.model_config,
            vivado_top=spec.top or self.vivado_top,
            pycircuit_build_command=(
                spec.build_command or self.pycircuit_build_command
            ),
        )

    @property
    def trace(self) -> Path:
        """First configured trace; kept for single-trace callers and tests."""
        if not self.traces:
            raise ValueError("no PTO traces configured")
        return self.traces[0]

    @classmethod
    def from_env(cls) -> "Config":
        """Create configuration without mutating the process environment."""

        project_root = Path(__file__).resolve().parents[2]
        workspace_root = project_root.parent
        default_roots = (
            workspace_root / "DavinciOO" / "DavinciBaseLine",
            workspace_root.parent / "DavinciBaseLine",
            workspace_root / "DavinciOO" / "DavinciOO_pruned_unify",
            workspace_root / "DavinciOO" / "DavinciOO_unify",
        )
        default_root = next(
            (candidate for candidate in default_roots if candidate.is_dir()),
            default_roots[0],
        )

        registry_path_raw = os.environ.get("AUTO_PERF_BASELINES", "").strip()
        registry_path: Path | None = None
        if registry_path_raw:
            registry_path = Path(registry_path_raw).expanduser().resolve()
        else:
            candidate = workspace_root / "baselines.yaml"
            if candidate.is_file():
                registry_path = candidate.resolve()
        registry: baselines.BaselineRegistry | None = None
        baseline_spec: baselines.BaselineSpec | None = None
        baseline_name = os.environ.get("AUTO_PERF_BASELINE", "").strip()
        if registry_path is not None:
            try:
                registry = baselines.load_registry(registry_path)
            except baselines.BaselineError as exc:
                raise ValueError(str(exc)) from exc
            baseline_name = baseline_name or registry.default
            baseline_spec = registry.get(baseline_name)
        baseline_name = baseline_name or "davinci"

        root_override = os.environ.get("AUTO_PERF_BASELINE_ROOT", "").strip()
        legacy_override = os.environ.get("DAVINCIOO_ROOT", "").strip()
        if root_override:
            root = Path(root_override).expanduser().resolve()
        elif legacy_override:
            root = Path(legacy_override).expanduser().resolve()
        elif baseline_spec is not None:
            root = baseline_spec.root
        else:
            root = default_root.resolve()

        trace_subdir = ""
        if baseline_spec is not None and baseline_spec.traces is not None:
            try:
                trace_subdir = str(
                    baseline_spec.traces.relative_to(baseline_spec.root)
                )
            except ValueError:
                trace_subdir = ""
        if (
            baseline_spec is not None
            and not baseline_spec.supports_trace_matrix
            and not os.environ.get("AUTO_PERF_TRACE", "").strip()
        ):
            traces = ()
        else:
            traces = _discover_traces(root, trace_subdir)

        if baseline_spec is not None and baseline_spec.model_config is not None:
            default_model_config: str | None = str(baseline_spec.model_config)
        elif baseline_spec is not None and not baseline_spec.supports_trace_matrix:
            default_model_config = None
        else:
            default_model_config = str(
                root / "model/tests/fixtures/rtl_cached_profile.toml"
            )
        config_raw = os.environ.get(
            "AUTO_PERF_MODEL_CONFIG", default_model_config or ""
        ).strip()
        default_build_command = (
            baseline_spec.build_command
            if baseline_spec is not None and baseline_spec.build_command
            else ("bash", "flows/scripts/pyc", "build")
        )
        command = tuple(
            shlex.split(
                os.environ.get("PYCIRCUIT_BUILD_CMD", " ".join(default_build_command))
            )
        )
        default_area_liberty = (
            project_root
            / "eda/nangate45/vendor/NangateOpenCellLibrary_typical.lib"
        )
        area_liberty_raw = os.environ.get(
            "AUTO_PERF_AREA_LIBERTY", str(default_area_liberty)
        ).strip()
        if not command:
            raise ValueError("PYCIRCUIT_BUILD_CMD must not be empty")
        return cls(
            github_repo=os.environ.get(
                "AUTO_PERF_GITHUB_REPO", "CISArch/pyCircuit"
            ).strip(),
            feishu_app_id=os.environ.get("AUTO_PERF_FEISHU_APP_ID", "").strip(),
            feishu_app_secret=os.environ.get(
                "AUTO_PERF_FEISHU_APP_SECRET", ""
            ).strip(),
            feishu_chat_id=os.environ.get(
                "AUTO_PERF_FEISHU_CHAT_ID", ""
            ).strip(),
            davincioo_root=root,
            state_db=Path(
                os.environ.get(
                    "AUTO_PERF_STATE_DB",
                    "~/.local/state/auto-perf/state.sqlite3",
                )
            ).expanduser().resolve(),
            commit_cache=Path(
                os.environ.get(
                    "AUTO_PERF_COMMIT_CACHE",
                    "~/.cache/auto-perf/pycircuit.git",
                )
            ).expanduser().resolve(),
            work_dir=Path(
                os.environ.get(
                    "AUTO_PERF_WORK_DIR",
                    "~/.cache/auto-perf/work",
                )
            ).expanduser().resolve(),
            log_dir=Path(
                os.environ.get(
                    "AUTO_PERF_LOG_DIR",
                    str(project_root / "logs"),
                )
            ).expanduser().resolve(),
            log_retention_days=_positive_int(
                "AUTO_PERF_LOG_RETENTION_DAYS", 30
            ),
            log_max_gb=_non_negative_int("AUTO_PERF_LOG_MAX_GB", 100),
            poll_interval_s=_positive_int("AUTO_PERF_POLL_INTERVAL_S", 30),
            poll_timeout_s=_positive_int("AUTO_PERF_POLL_TIMEOUT_S", 30),
            build_timeout_s=_positive_int("AUTO_PERF_BUILD_TIMEOUT_S", 3600),
            matrix_timeout_s=_positive_int("AUTO_PERF_MATRIX_TIMEOUT_S", 7200),
            drain_cycles=_positive_int("AUTO_PERF_DRAIN_CYCLES", 512),
            treg_bits=_positive_int("AUTO_PERF_TREG_BITS", 7),
            cxx=os.environ.get("AUTO_PERF_CXX", "clang++").strip(),
            matrix_build_jobs=_positive_int(
                "AUTO_PERF_MATRIX_BUILD_JOBS", os.cpu_count() or 1
            ),
            pycircuit_build_command=command,
            traces=traces,
            model_config=(
                Path(config_raw).expanduser().resolve() if config_raw else None
            ),
            dry_run_feishu=_flag("AUTO_PERF_DRY_RUN_FEISHU"),
            cpp_pch=_flag("AUTO_PERF_CPP_PCH", default=True),
            cpp_params=_cpp_params_from_env(),
            area_enabled=_flag("AUTO_PERF_AREA_ENABLED", default=True),
            area_yosys=os.environ.get("AUTO_PERF_AREA_YOSYS", "yosys").strip(),
            area_liberty=(
                Path(area_liberty_raw).expanduser().resolve()
                if area_liberty_raw
                else None
            ),
            area_max_concurrent=_positive_int(
                "AUTO_PERF_AREA_MAX_CONCURRENT", 1
            ),
            area_timeout_s=_positive_int("AUTO_PERF_AREA_TIMEOUT_S", 3600),
            http_enabled=_flag("AUTO_PERF_HTTP_ENABLED", default=True),
            http_port=_positive_int("AUTO_PERF_HTTP_PORT", 8790),
            http_bind=os.environ.get("AUTO_PERF_HTTP_BIND", "0.0.0.0").strip(),
            http_token=os.environ.get("AUTO_PERF_HTTP_TOKEN", "").strip(),
            local_roots=tuple(
                Path(part).expanduser().resolve()
                for part in os.environ.get(
                    "AUTO_PERF_LOCAL_ROOTS",
                    "/opt/DavinciBaseLine:/home/ubuntu/requests",
                ).split(":")
                if part.strip()
            ),
            dump_pass_ir=_flag("AUTO_PERF_DUMP_PASS_IR", default=True),
            dump_pass_ir_phase=os.environ.get(
                "AUTO_PERF_DUMP_PASS_IR_PHASE", "after"
            ).strip(),
            dump_pass_ir_max_lines=_non_negative_int(
                "AUTO_PERF_DUMP_PASS_IR_MAX_LINES", 5000
            ),
            mt_threads=_thread_tiers("AUTO_PERF_MT_THREADS", "1,0,2,4,8"),
            mt_timeout_s=_positive_int("AUTO_PERF_MT_TIMEOUT_S", 7200),
            backend_timeout_s=_positive_int(
                "AUTO_PERF_BACKEND_TIMEOUT_S", 14400
            ),
            pipeline_build_jobs=_non_negative_int(
                "AUTO_PERF_PIPELINE_BUILD_JOBS", 0
            ),
            yosys_bin=os.environ.get("AUTO_PERF_YOSYS_BIN", "yosys").strip(),
            yosys_timeout_s=_positive_int(
                "AUTO_PERF_YOSYS_TIMEOUT_S", 3600
            ),
            yosys_area=_flag("AUTO_PERF_YOSYS_AREA", default=False),
            yosys_area_timeout_s=_positive_int(
                "AUTO_PERF_YOSYS_AREA_TIMEOUT_S", 7200
            ),
            vivado_bin=os.environ.get(
                "AUTO_PERF_VIVADO_BIN",
                "/opt/Xilinx/2026.2/Vivado/bin/vivado",
            ).strip(),
            vivado_license_file=os.environ.get(
                "AUTO_PERF_VIVADO_LICENSE_FILE",
                "/home/ubuntu/.Xilinx/licenses/Xilinx.lic",
            ).strip(),
            vivado_part=os.environ.get(
                "AUTO_PERF_VIVADO_PART", "xcku5p-ffva676-2-e"
            ).strip(),
            vivado_clock_ns=_positive_float(
                "AUTO_PERF_VIVADO_CLOCK_NS", 10.0
            ),
            vivado_top=os.environ.get(
                "AUTO_PERF_VIVADO_TOP",
                (
                    baseline_spec.top
                    if baseline_spec is not None and baseline_spec.top
                    else "v5_superscalar_v5_core"
                ),
            ).strip(),
            vivado_directive=os.environ.get(
                "AUTO_PERF_VIVADO_DIRECTIVE", "default"
            ).strip(),
            vivado_max_threads=_positive_int(
                "AUTO_PERF_VIVADO_MAX_THREADS", 8
            ),
            baseline=baseline_name,
            baseline_mode=(
                baseline_spec.mode
                if baseline_spec is not None
                else "trace-matrix"
            ),
            baseline_top=(
                baseline_spec.top if baseline_spec is not None else ""
            ),
            baselines_file=registry_path,
            baseline_entry=(
                baseline_spec.entry if baseline_spec is not None else None
            ),
            baseline_align=(
                baseline_spec.align_script
                if baseline_spec is not None
                else None
            ),
            baseline_adapter=(
                baseline_spec.adapter if baseline_spec is not None else "davinci"
            ),
            baseline_cases=(
                baseline_spec.cases if baseline_spec is not None else ()
            ),
            baseline_stage_paths=(
                baseline_spec.stage_paths if baseline_spec is not None else ()
            ),
            baseline_cpp_snapshot=(
                baseline_spec.cpp_snapshot
                if baseline_spec is not None
                else None
            ),
            baseline_cpp_module=(
                baseline_spec.cpp_module if baseline_spec is not None else ""
            ),
            auto_baselines=_auto_baselines(
                registry, os.environ.get("AUTO_PERF_AUTO_BASELINES", "")
            ),
            riscv_gcc=_riscv_gcc(),
        )

    def pipeline_seeds(self) -> dict[str, dict[str, object]]:
        """Environment-provided seeds for the editable pipeline configuration."""

        return {
            pipelines.MT: {
                "enabled": True,
                "patterns": [],
                "threads": list(self.mt_threads),
                "timeout_s": self.mt_timeout_s,
            },
            pipelines.BACKEND: {
                "enabled": False,
                "patterns": [],
                "part": self.vivado_part,
                "clock_ns": self.vivado_clock_ns,
                "top": self.vivado_top,
                "directive": self.vivado_directive,
                "timeout_s": self.backend_timeout_s,
                "max_threads": self.vivado_max_threads,
                "vivado_bin": self.vivado_bin,
                "license_file": self.vivado_license_file,
                "yosys_bin": self.yosys_bin,
                "yosys_timeout_s": self.yosys_timeout_s,
                "yosys_area": self.yosys_area,
                "yosys_area_timeout_s": self.yosys_area_timeout_s,
                "synth_only": True,
            },
        }

    def pipeline_build_jobs_for(self, pipeline_count: int = 3) -> int:
        """Build parallelism shared by concurrently active pipelines."""

        if self.pipeline_build_jobs > 0:
            return self.pipeline_build_jobs
        return max(1, (os.cpu_count() or 1) // max(1, pipeline_count))

    def validate(self, *, require_secrets: bool = True) -> list[str]:
        """Return actionable configuration errors."""

        errors: list[str] = []
        if self.github_repo != "CISArch/pyCircuit":
            errors.append("AUTO_PERF_GITHUB_REPO must be CISArch/pyCircuit")
        if bool(self.feishu_app_id) != bool(self.feishu_app_secret):
            errors.append(
                "AUTO_PERF_FEISHU_APP_ID and AUTO_PERF_FEISHU_APP_SECRET "
                "must be set together"
            )
        if (
            require_secrets
            and not self.dry_run_feishu
            and not self.feishu_app_id
        ):
            errors.append(
                "AUTO_PERF_FEISHU_APP_ID and AUTO_PERF_FEISHU_APP_SECRET "
                "are required"
            )
        if self.baseline_mode == "trace-matrix":
            align_script = self.baseline_align or (
                self.davincioo_root
                / "model/rtl/run_pycircuit_trace_align.sh"
            )
            if not align_script.is_file():
                errors.append(f"baseline align script not found: {align_script}")
            if not self.traces:
                errors.append(
                    "no PTO traces found for the selected baseline "
                    "(or AUTO_PERF_TRACE)"
                )
            for trace in self.traces:
                if not trace.is_file():
                    errors.append(f"trace not found: {trace}")
        elif self.baseline_entry is not None and not self.baseline_entry.is_file():
            errors.append(
                f"baseline entry not found: {self.baseline_entry}"
            )
        if self.baseline_mode == "program" and self.baseline_adapter == "pycircuit":
            if not self.baseline_cases:
                errors.append("program baseline has no test cases")
            for case in self.baseline_cases:
                if len(case.command) > 1 and case.command[0] in {"bash", "sh"}:
                    script = Path(case.command[1])
                    if not script.is_absolute():
                        script = self.davincioo_root / script
                    if not script.is_file():
                        errors.append(
                            f"case {case.id!r} script not found: {script}"
                        )
            for path in self.baseline_stage_paths:
                if not path.exists():
                    errors.append(f"baseline stage path not found: {path}")
            if not self.riscv_gcc:
                errors.append(
                    "AUTO_PERF_RISCV_GCC is required for program baselines"
                )
            elif not Path(self.riscv_gcc).is_file() and shutil.which(
                self.riscv_gcc
            ) is None:
                errors.append(
                    f"riscv gcc executable not found: {self.riscv_gcc}"
                )
            if shutil.which("verilator") is None:
                errors.append("verilator is required for program baselines")
        if self.model_config is not None and not self.model_config.is_file():
            errors.append(f"model config not found: {self.model_config}")
        if self.baseline_mode == "trace-matrix" and self.treg_bits != 7:
            errors.append(
                "AUTO_PERF_TREG_BITS must be 7 for the current DavinciTop"
            )
        _, cpp_param_errors = normalize_cpp_params(self.cpp_params)
        errors.extend(f"cpp params: {error}" for error in cpp_param_errors)
        if not self.cxx:
            errors.append("AUTO_PERF_CXX must not be empty")
        elif shutil.which(self.cxx) is None:
            errors.append(f"AUTO_PERF_CXX executable not found: {self.cxx}")
        unsafe_work_dirs = {
            Path("/"),
            Path.home().resolve(),
            self.davincioo_root,
            self.log_dir,
            self.state_db.parent,
        }
        if self.work_dir in unsafe_work_dirs or len(self.work_dir.parts) < 3:
            errors.append(f"unsafe AUTO_PERF_WORK_DIR: {self.work_dir}")
        if self.area_enabled and self.baseline_mode == "trace-matrix":
            yosys = self.area_yosys
            if "/" in yosys:
                if not Path(yosys).expanduser().is_file():
                    errors.append(
                        f"AUTO_PERF_AREA_YOSYS executable not found: {yosys}"
                    )
            elif shutil.which(yosys) is None:
                errors.append(
                    f"AUTO_PERF_AREA_YOSYS executable not found in PATH: {yosys}"
                )
            if self.area_liberty is None or not self.area_liberty.is_file():
                errors.append(
                    "AUTO_PERF_AREA_LIBERTY not found; run the Nangate45 "
                    "setup to install the pinned Liberty"
                )
            if self.area_max_concurrent < 1:
                errors.append("AUTO_PERF_AREA_MAX_CONCURRENT must be positive")
        if self.http_enabled:
            if not (0 < self.http_port < 65536):
                errors.append("AUTO_PERF_HTTP_PORT must be a valid port")
            if not self.http_bind:
                errors.append("AUTO_PERF_HTTP_BIND must not be empty")
            if not self.local_roots:
                errors.append(
                    "AUTO_PERF_LOCAL_ROOTS must list at least one directory"
                )
            for root_path in self.local_roots:
                if not root_path.is_dir():
                    errors.append(
                        f"AUTO_PERF_LOCAL_ROOTS entry is not a directory: "
                        f"{root_path}"
                    )
        return errors
