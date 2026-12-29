"""Program-mode baseline execution (PyCircuitBaseline-style design trees).

A program baseline runs one or more declared test cases inside a staged copy
of its repository slice and pairs each case's per-backend RESULT lines into a
row whose schema matches the trace-matrix runner.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import time
from typing import Any

from .config import Config
from .consistency import backend_timed_out, classify
from .prepare import (
    _ERROR_DETAIL_CHARS,
    PrepareFailure,
    _TaskArtifacts,
    prepare_source,
)
from .executor import (
    _collect_pass_ir,
    _failure,
    _save_generated_cpp,
)
from .security import log_tail
from .task import TaskSpec


RESULT_PREFIX = "AUTO_PERF_RESULT "
_BACKENDS = ("cpp", "verilator", "verilator_chisel")
_STAGE_IGNORE = shutil.ignore_patterns(
    ".git",
    "__pycache__",
    "*.pyc",
    ".venv",
    ".pytest_cache",
    ".pycircuit_out",
    "build",
    "dist",
)


def parse_result_lines(output: str) -> dict[str, dict[str, Any]]:
    """Collect the last RESULT line per backend from one case's output."""

    results: dict[str, dict[str, Any]] = {}
    for line in output.splitlines():
        if not line.startswith(RESULT_PREFIX):
            continue
        try:
            payload = json.loads(line[len(RESULT_PREFIX):])
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue
        backend = str(payload.get("backend") or "").strip()
        if backend in _BACKENDS:
            results[backend] = payload
    return results


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def rows_from_results(
    case_id: str,
    results: dict[str, dict[str, Any]],
    *,
    exit_code: int,
    timed_out: bool,
    output: str,
) -> dict[str, Any]:
    """Pair one case's results into a trace-matrix-shaped row."""

    detail = output[-_ERROR_DETAIL_CHARS:]
    cpp = results.get("cpp") or {}
    verilator = results.get("verilator") or {}
    chisel = results.get("verilator_chisel") or {}
    cpp_status = str(cpp.get("status") or "")
    verilator_status = str(verilator.get("status") or "")
    chisel_status = str(chisel.get("status") or "")
    cpp_cycles = _as_int(cpp.get("cycles"))
    verilator_cycles = _as_int(verilator.get("cycles"))
    chisel_cycles = _as_int(chisel.get("cycles"))
    cpp_seconds = _as_float(cpp.get("seconds"))
    verilator_seconds = _as_float(verilator.get("seconds"))
    chisel_seconds = _as_float(chisel.get("seconds"))
    cpp_rate = _as_float(cpp.get("cycles_per_s"))
    verilator_rate = _as_float(verilator.get("cycles_per_s"))
    chisel_rate = _as_float(chisel.get("cycles_per_s"))
    chisel_timed_out = chisel_status == "timeout" or (
        str(chisel.get("verdict") or "").strip().lower() == "budget_exhausted"
    )
    chisel_error = ""
    if chisel:
        if chisel_timed_out:
            chisel_error = "chisel timeout"
        elif chisel_status != "pass":
            chisel_error = f"chisel status {chisel_status or 'unknown'}"
    cpp_verdict = str(cpp.get("verdict") or "")
    row: dict[str, Any] = {
        "variant": case_id,
        "trace_name": case_id,
        "record_count": None,
        "simulated_cycles": cpp_cycles,
        "verilator_simulated_cycles": verilator_cycles,
        "sim_wall_time_s": cpp_seconds,
        "cycles_per_s": cpp_rate,
        "verilator_cycles_per_s": verilator_rate,
        "verilator_sim_wall_time_s": verilator_seconds,
        "pycircuit_to_verilator_ratio": (
            cpp_rate / verilator_rate
            if cpp_rate and verilator_rate
            else None
        ),
        "common_metrics_match": False,
        "consistency": "unknown",
        "mismatched_metrics": [],
        "error": "",
        "error_detail": "",
        "verilator_error": "",
        "verilator_error_detail": "",
        # Chisel/firtool Verilator reference: shown alongside, never compared.
        "verilator_chisel_simulated_cycles": chisel_cycles,
        "verilator_chisel_sim_wall_time_s": chisel_seconds,
        "verilator_chisel_cycles_per_s": chisel_rate,
        "verilator_chisel_status": chisel_status,
        "verilator_chisel_completed": chisel.get("completed"),
        "verilator_chisel_timed_out": chisel_timed_out,
        "verilator_chisel_error": chisel_error,
        "cpp_status": cpp_status,
        "verilator_status": verilator_status,
        "cpp_completed": cpp.get("completed"),
        "verilator_completed": verilator.get("completed"),
        "cpp_timed_out": backend_timed_out(cpp),
        "verilator_timed_out": backend_timed_out(verilator),
    }
    if timed_out:
        row["error"] = "program case timed out"
        row["error_detail"] = detail
        row["consistency"] = classify(row)
        return row
    if not cpp:
        row["error"] = "no cpp AUTO_PERF_RESULT line"
        row["error_detail"] = detail
    elif row["cpp_timed_out"]:
        row["error"] = "cpp timeout" + (f" ({cpp_verdict})" if cpp_verdict else "")
        row["error_detail"] = detail
    elif cpp_status != "pass":
        row["error"] = f"cpp status {cpp_status or 'unknown'}"
        row["error_detail"] = detail
    if not verilator:
        row["verilator_error"] = "no verilator AUTO_PERF_RESULT line"
        row["verilator_error_detail"] = detail
    elif row["verilator_timed_out"]:
        row["verilator_error"] = "verilator timeout"
        row["verilator_error_detail"] = detail
    elif verilator_status != "pass":
        row["verilator_error"] = (
            f"verilator status {verilator_status or 'unknown'}"
        )
        row["verilator_error_detail"] = detail
    if (
        exit_code != 0
        and not row["error"]
        and not row["verilator_error"]
        and not chisel_error
    ):
        row["error"] = f"case exited with code {exit_code}"
        row["error_detail"] = detail
    matched = (
        not row["error"]
        and not row["verilator_error"]
        and cpp_cycles is not None
        and verilator_cycles is not None
        and cpp_cycles == verilator_cycles
    )
    if (
        cpp
        and verilator
        and cpp_status == "pass"
        and verilator_status == "pass"
        and (cpp_cycles is None or verilator_cycles is None or cpp_cycles != verilator_cycles)
    ):
        row["mismatched_metrics"] = ["cycles"]
    row["common_metrics_match"] = matched
    row["consistency"] = classify(row)
    return row


def _skipped_row(case_id: str) -> dict[str, Any]:
    return {
        "variant": case_id,
        "trace_name": case_id,
        "common_metrics_match": False,
        "consistency": "timeout",
        "mismatched_metrics": [],
        "error": "not run: timed out",
        "error_detail": "",
        "verilator_error": "",
        "verilator_error_detail": "",
    }


def _stage_baseline(config: Config, root: Path) -> Path:
    """Copy the declared baseline slice into the task workspace."""

    stage = root / "baseline"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    for source in config.baseline_stage_paths:
        try:
            relative = source.relative_to(config.davincioo_root)
        except ValueError as exc:
            raise PrepareFailure(
                stage="baseline-stage",
                message=f"baseline stage path escapes root: {source}",
            ) from exc
        destination = stage / relative
        if source.is_dir():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(
                source,
                destination,
                ignore=_STAGE_IGNORE,
                dirs_exist_ok=True,
            )
        elif source.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        else:
            raise PrepareFailure(
                stage="baseline-stage",
                message=f"baseline stage path missing: {source}",
            )
    return stage


def _program_env(config: Config, prepared, case, root: Path) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "PYCIRCUIT_ROOT": str(prepared.clone),
            "PYC_COMPILER_ROOT": str(prepared.clone),
            "PYC_TOOLCHAIN_ROOT": str(prepared.pycc.parent.parent),
            "PYCC": str(prepared.pycc),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHON": sys.executable,
            "CXX": config.cxx,
            "BUILD_JOBS": str(config.matrix_build_jobs),
            "PYC_SIM_JOBS": str(config.matrix_build_jobs),
            "PYC_REPLAY_PCH": "1" if config.cpp_pch else "0",
        }
    )
    if config.dump_pass_ir:
        # pycc writes one IR snapshot per pass under <PYC_DUMP_PASS_IR>/<backend>.
        env["PYC_DUMP_PASS_IR"] = str(root / "pass-ir")
        env["PYC_DUMP_PASS_IR_PHASE"] = config.dump_pass_ir_phase
        env["PYC_DUMP_PASS_IR_MAX_LINES"] = str(config.dump_pass_ir_max_lines)
    if config.riscv_gcc:
        env["RISCV_GCC"] = config.riscv_gcc
    env.update({str(key): str(value) for key, value in case.env.items()})
    return env


def _apply_task_params(env: dict[str, str], task: TaskSpec) -> None:
    if not task.params:
        return
    env.update(
        {
            str(key): str(value)
            for key, value in (task.params.get("env") or {}).items()
        }
    )
    extra_args = task.params.get("pycc_args") or []
    if extra_args:
        env["PYC_EXTRA_CPP_ARGS"] = " ".join(str(arg) for arg in extra_args)
    env.update(task.options_env or {})


def _snapshot_cpp(
    artifacts: _TaskArtifacts, config: Config, stage: Path
) -> None:
    if config.baseline_cpp_snapshot is None:
        return
    source = config.baseline_cpp_snapshot
    try:
        source = stage / source.relative_to(config.davincioo_root)
    except ValueError:
        pass
    if not source.is_dir():
        artifacts.errors.append(
            "cpp snapshot skipped: generated C++ directory not found"
        )
        return
    _save_generated_cpp(
        artifacts,
        source,
        config.baseline_cpp_module or config.baseline_top,
        config.baseline,
    )


def _dump_pass_ir(
    artifacts: _TaskArtifacts, config: Config, prepared, stage: Path, root: Path,
    env: dict[str, str] | None = None,
) -> None:
    design = next(iter(sorted(stage.glob("**/device/design.pyc"))), None)
    if design is None:
        artifacts.errors.append("pass IR dump skipped: design.pyc not found")
        return
    dump_dir = root / "pass-ir" / "cpp"
    # Dump through the C++ pipeline so the IR matches the model being timed.
    emit_dir = root / "pass-ir-emit"
    emit_dir.mkdir(parents=True, exist_ok=True)
    command = [
        str(prepared.pycc),
        str(design),
        "--emit=cpp",
        "-o",
        str(emit_dir / "model.cpp"),
        f"--dump-pass-ir={dump_dir}",
        f"--dump-pass-ir-phase={config.dump_pass_ir_phase}",
        f"--dump-pass-ir-max-lines={config.dump_pass_ir_max_lines}",
    ]
    logic_depth = (env or {}).get("PYC_OPT_LOGIC_DEPTH") or config.cpp_params.get("logic_depth")
    if logic_depth:
        command.append(f"--logic-depth={logic_depth}")
    code, output, _ = artifacts.run(
        "program-pass-ir",
        command,
        cwd=stage,
        env=os.environ.copy(),
        timeout_s=config.build_timeout_s,
    )
    shutil.rmtree(emit_dir, ignore_errors=True)
    if code != 0:
        artifacts.errors.append(
            "pass IR dump failed: " + log_tail(output, limit=300)
        )


def run_program_task(task: TaskSpec, config: Config) -> dict[str, Any]:
    """Run every declared case of a program baseline on both backends."""

    started = time.monotonic()
    artifacts = _TaskArtifacts(config, task)
    if config.baseline_adapter != "pycircuit":
        result = _failure(
            task,
            stage="unsupported-baseline",
            message=(
                f"baseline {config.baseline!r} uses adapter "
                f"{config.baseline_adapter!r}; no program runner"
            ),
            started=started,
            baseline=config.baseline,
        )
        return artifacts.finish(result)
    if not config.baseline_cases:
        result = _failure(
            task,
            stage="unsupported-baseline",
            message=f"baseline {config.baseline!r} has no test cases",
            started=started,
            baseline=config.baseline,
        )
        return artifacts.finish(result)
    root = config.work_dir / task.pipeline
    try:
        prepared = prepare_source(task, config, artifacts, root)
    except PrepareFailure as exc:
        result = _failure(
            task,
            stage=exc.stage,
            message=exc.message,
            started=started,
            output=exc.output,
            status=exc.status,
            baseline=config.baseline,
        )
        result["compile_seconds"] = exc.compile_seconds
        result.update(exc.extra)
        shutil.rmtree(root, ignore_errors=True)
        return artifacts.finish(result)
    task = prepared.task
    compile_seconds = prepared.compile_seconds
    build_output = prepared.build_output
    try:
        try:
            stage = _stage_baseline(config, root)
        except PrepareFailure as exc:
            result = _failure(
                task,
                stage=exc.stage,
                message=exc.message,
                started=started,
                baseline=config.baseline,
            )
            result["compile_seconds"] = compile_seconds
            return artifacts.finish(result)
        matrix_started = time.monotonic()
        rows: list[dict[str, Any]] = []
        outputs: list[str] = []
        timed_out = False
        for index, case in enumerate(config.baseline_cases):
            remaining = max(
                1,
                int(
                    case.timeout_s
                    - (time.monotonic() - matrix_started)
                ),
            )
            env = _program_env(config, prepared, case, root)
            _apply_task_params(env, task)
            code, output, case_timed_out = artifacts.run(
                f"program-case:{case.id}",
                case.command,
                cwd=stage,
                env=env,
                timeout_s=remaining,
            )
            outputs.append(f"===== {case.id} =====\n{output}")
            rows.append(
                rows_from_results(
                    case.id,
                    parse_result_lines(output),
                    exit_code=code,
                    timed_out=case_timed_out,
                    output=output,
                )
            )
            if case_timed_out:
                timed_out = True
                for leftover in config.baseline_cases[index + 1:]:
                    rows.append(_skipped_row(leftover.id))
                break
        matrix_seconds = round(time.monotonic() - matrix_started, 1)
        _snapshot_cpp(artifacts, config, stage)
        _dump_pass_ir(artifacts, config, prepared, stage, root, env)
        _collect_pass_ir(artifacts, root)
        combined = "\n".join(outputs)
        failed = [
            row
            for row in rows
            if row.get("error")
            or row.get("verilator_error")
            or row.get("common_metrics_match") is not True
        ]
        cpp_ok = sum(1 for row in rows if not row.get("error"))
        verilator_ok = sum(
            1 for row in rows if not row.get("verilator_error")
        )
        if timed_out:
            status = "timeout"
        elif rows and not failed:
            status = "pass"
        elif cpp_ok == 0 or verilator_ok == 0:
            status = "fail"
        else:
            status = "partial"
        if timed_out:
            result_error = (
                f"program case timed out after {config.baseline_cases[0].timeout_s}s"
            )
        elif failed:
            first = failed[0]
            result_error = str(
                first.get("error")
                or first.get("verilator_error")
                or "deterministic metrics diverged"
            )
        else:
            result_error = ""
        return artifacts.finish(
            {
                "status": status,
                "stage": "complete",
                "error": "" if status == "pass" else result_error,
                "branch": task.branch,
                "sha": task.sha,
                "author": task.author,
                "commit_url": task.commit_url,
                "total_seconds": round(time.monotonic() - started, 1),
                "compile_seconds": compile_seconds,
                "matrix_seconds": matrix_seconds,
                "rows": rows,
                "log_tail": log_tail(build_output + "\n" + combined),
                "pipeline": task.pipeline,
                "baseline": config.baseline,
                "adapter": config.baseline_adapter,
                "cpp_target": config.baseline_cpp_module,
                "area_top": "",
            }
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)
