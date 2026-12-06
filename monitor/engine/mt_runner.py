"""Instance-pool throughput matrix for one pycircuit commit.

Every configured tier regenerates the C++ model with its own emission-time
pool width (``pycc --cpp-parallel-instances=<N>``: 1 = serial baseline,
0 = one worker per hardware core, N >= 2 = fixed N-way pool) and then replays
every trace against the Verilator reference. ``PYC_THREADS`` does not affect
the generated model and is no longer varied; the first tier is the serial
baseline all speedups are computed against. Best tier uses the geometric
mean of per-trace speedups.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import sys
import time
from typing import Any

from . import pipelines
from .config import Config
from .prepare import PrepareFailure, _TaskArtifacts, prepare_source
from .executor import _row_from_comparison, _timeout_row
from .security import log_tail
from .task import TaskSpec


def _base_env(
    config: Config, prepared: Any, build_jobs: int
) -> dict[str, str]:
    """Environment shared by generation and every replay in this task."""

    env = os.environ.copy()
    env.update(
        {
            "PYCIRCUIT_ROOT": str(prepared.clone),
            "PYC_TOOLCHAIN_ROOT": str(prepared.pycc.parent.parent),
            "PYCC": str(prepared.pycc),
            "PYTHONDONTWRITEBYTECODE": "1",
            "CXX": config.cxx,
            "BUILD_JOBS": str(build_jobs),
            "TREG_BITS": str(config.treg_bits),
            "PYTHON": sys.executable,
            "PYC_REPLAY_PCH": "1" if config.cpp_pch else "0",
            "PYC_CPP_PARAMS": json.dumps(config.cpp_params, sort_keys=True),
            # PYC_EXTRA_CPP_ARGS is set per tier in run_mt_task.
        }
    )
    if config.dump_pass_ir:
        env["PYC_DUMP_PASS_IR"] = str(
            config.work_dir / pipelines.MT / "pass-ir"
        )
        env["PYC_DUMP_PASS_IR_PHASE"] = config.dump_pass_ir_phase
        env["PYC_DUMP_PASS_IR_MAX_LINES"] = str(config.dump_pass_ir_max_lines)
    frontend = str(prepared.clone / "compiler/frontend")
    env["PYTHONPATH"] = (
        f"{frontend}{os.pathsep}{env['PYTHONPATH']}"
        if env.get("PYTHONPATH")
        else frontend
    )
    return env


def _supports_parallel_instances(
    artifacts: _TaskArtifacts, prepared: Any, env: dict[str, str]
) -> bool:
    code, output, _ = artifacts.run(
        "mt-flag-probe",
        [str(prepared.pycc), "--help"],
        cwd=prepared.clone,
        env=env,
        timeout_s=120,
    )
    return code == 0 and "--cpp-parallel-instances" in output


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _copy(source: Path, destination: Path) -> bool:
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        return True
    except OSError:
        return False


def _geo_mean(values: list[float]) -> float | None:
    """Outlier-robust mean used to pick and report the best tier."""

    if not values:
        return None
    return math.exp(sum(math.log(value) for value in values) / len(values))


def _run_compare(
    artifacts: _TaskArtifacts,
    repo_root: Path,
    prepared: Any,
    *,
    cpp_summary: Path,
    rtl_summary: Path,
    output: Path,
    threads: int,
    cpp_status: str,
    cpp_stage: str,
    cpp_exit_code: int,
    cpp_log: Path | None,
    rtl_status: str,
    rtl_stage: str,
    rtl_exit_code: int,
    rtl_log: Path | None,
    timeout_s: int,
) -> None:
    command = [
        sys.executable,
        str(repo_root / "model/rtl/replay_pycircuit_trace.py"),
        "compare",
        "--cpp-summary",
        str(cpp_summary),
        "--rtl-summary",
        str(rtl_summary),
        "--output",
        str(output),
        "--cpp-status",
        cpp_status,
        "--cpp-stage",
        cpp_stage,
        "--cpp-exit-code",
        str(cpp_exit_code),
        "--rtl-status",
        rtl_status,
        "--rtl-stage",
        rtl_stage,
        "--rtl-exit-code",
        str(rtl_exit_code),
    ]
    if cpp_log is not None:
        command.extend(["--cpp-log", str(cpp_log)])
    if rtl_log is not None:
        command.extend(["--rtl-log", str(rtl_log)])
    artifacts.run(
        f"mt-compare:{threads}:{output.stem}",
        command,
        cwd=repo_root,
        env=None,
        timeout_s=timeout_s,
    )


def run_mt_task(
    task: TaskSpec, config: Config, options: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Build per instance-pool tier and measure the parallel scaling."""

    started = time.monotonic()
    artifacts = _TaskArtifacts(config, task)
    if config.baseline_mode != "trace-matrix":
        return artifacts.finish(
            {
                "status": "fail",
                "stage": "unsupported-baseline",
                "error": (
                    f"baseline {config.baseline!r} uses adapter mode "
                    f"{config.baseline_mode!r}; program-mode adapters are Phase 2"
                ),
                "pipeline": pipelines.MT,
                "baseline": config.baseline,
                "branch": task.branch,
                "sha": task.sha,
                "author": task.author,
                "commit_url": task.commit_url,
                "total_seconds": 0.0,
                "compile_seconds": None,
                "matrix_seconds": 0.0,
                "threads": [],
                "rows": [],
                "mt": {"threads": [], "runs": []},
                "log_tail": "",
            }
        )
    options = options or {}
    threads = [int(value) for value in options.get("threads", config.mt_threads)]
    threads = sorted(dict.fromkeys(threads)) or [1]
    timeout_s = int(options.get("timeout_s") or config.mt_timeout_s)
    root = config.work_dir / pipelines.MT
    try:
        prepared = prepare_source(task, config, artifacts, root)
    except PrepareFailure as exc:
        shutil.rmtree(root, ignore_errors=True)
        return artifacts.finish(
            {
                "status": exc.status,
                "stage": exc.stage,
                "error": exc.message,
                "pipeline": pipelines.MT,
                    "baseline": config.baseline,
                "branch": task.branch,
                "sha": task.sha,
                "author": task.author,
                "commit_url": task.commit_url,
                "total_seconds": round(time.monotonic() - started, 1),
                "compile_seconds": exc.compile_seconds,
                "matrix_seconds": None,
                "threads": threads,
                "rows": [],
                "mt": {"threads": threads, "runs": []},
                "log_tail": log_tail(exc.output),
                **exc.extra,
            }
        )
    task = prepared.task
    build_jobs = config.pipeline_build_jobs_for(3)
    env = _base_env(config, prepared, build_jobs)
    env.update(task.options_env or {})
    matrix_started = time.monotonic()
    try:
        if not _supports_parallel_instances(artifacts, prepared, env):
            return artifacts.finish(
                {
                    "status": "fail",
                    "stage": "feature-unavailable",
                    "error": (
                        "该提交的 pycc 不支持 --cpp-parallel-instances；"
                        "多线程流水线需要包含并行实例特性的分支。"
                    ),
                    "pipeline": pipelines.MT,
                    "baseline": config.baseline,
                    "branch": task.branch,
                    "sha": task.sha,
                    "author": task.author,
                    "commit_url": task.commit_url,
                    "total_seconds": round(time.monotonic() - started, 1),
                    "compile_seconds": prepared.compile_seconds,
                    "matrix_seconds": 0.0,
                    "threads": threads,
                    "rows": [],
                    "mt": {"threads": threads, "runs": []},
                    "log_tail": "",
                }
            )

        align_script = (
            config.davincioo_root / "model/rtl/run_pycircuit_trace_align.sh"
        )
        align_out = prepared.root / "align" / "align"
        # 档位 = 发射期池宽 --cpp-parallel-instances 值（1=串行基线，0=每核一
        # worker，N>=2=固定 N 路池）；result.json 键名沿用 "threads" 保持契约。
        baseline = threads[0]
        run_rows: dict[int, list[dict[str, Any]]] = {}
        run_status: dict[int, str] = {}
        rtl_ok: dict[str, bool] = {}
        baseline_ok_by_trace: dict[str, bool] = {}
        align_outputs: list[str] = []
        timed_out = False

        for tier_index, tier in enumerate(threads):
            tier_rows: list[dict[str, Any]] = []
            for index, trace in enumerate(config.traces):
                stem = Path(trace).stem
                # 基线档（第一档）之外的 trace 一律以基线档成败为门：基线失败
                # 或全局超时后，后续档只记 skip 行，不再花构建时间。
                if tier_index > 0 and (
                    timed_out or not baseline_ok_by_trace.get(trace.name)
                ):
                    tier_rows.append(
                        _timeout_row(
                            trace.name,
                            "not run: baseline failed or timed out",
                        )
                        | {"threads": tier}
                    )
                    continue
                remaining = max(
                    1, int(timeout_s - (time.monotonic() - matrix_started))
                )
                tier_env = env.copy()
                tier_env["PYC_EXTRA_CPP_ARGS"] = (
                    f"--cpp-parallel-instances={tier}"
                )
                cpp_only = tier_index > 0 and index > 0
                if cpp_only:
                    # 后续档非首条 trace：模型已由本档首条 trace 的 align 用本
                    # 档旗标重建，这里只重放 C++（--no-build），Verilator 参考
                    # 沿用基线档结果。
                    cpp_replay = align_out / "cpp" / "replay.json"
                    try:
                        cpp_replay.unlink()
                    except OSError:
                        pass
                    replay_log = (
                        artifacts.directory
                        / "mt"
                        / "logs"
                        / f"{stem}-threads-{tier}.log"
                    )
                    replay_log.parent.mkdir(parents=True, exist_ok=True)
                    code, output, replay_timeout = artifacts.run(
                        f"mt-replay:{trace.name}:threads-{tier}",
                        [
                            sys.executable,
                            str(
                                config.davincioo_root
                                / "model/rtl/replay_pycircuit_trace.py"
                            ),
                            "--trace",
                            str(trace),
                            "--generated-dir",
                            str(align_out / "dev-cpp" / "cpp"),
                            "--pycircuit-root",
                            str(prepared.clone),
                            "--workspace",
                            str(align_out / "cpp"),
                            "--drain-cycles",
                            str(config.drain_cycles),
                            "--cxx",
                            config.cxx,
                            "--build-jobs",
                            str(build_jobs),
                            "--no-build",
                        ],
                        cwd=config.davincioo_root,
                        env=tier_env,
                        timeout_s=remaining,
                    )
                    try:
                        replay_log.write_text(output, encoding="utf-8")
                    except OSError:
                        pass
                    if replay_timeout:
                        timed_out = True
                    saved_cpp = (
                        artifacts.directory
                        / "mt"
                        / "threads"
                        / str(tier)
                        / f"{stem}.json"
                    )
                    _copy(cpp_replay, saved_cpp)
                    rtl_summary = (
                        artifacts.directory / "mt" / "rtl" / f"{stem}.json"
                    )
                    comparison_out = (
                        artifacts.directory
                        / "mt"
                        / "comparisons"
                        / f"{stem}-threads-{tier}.json"
                    )
                    if code != 0 or not saved_cpp.is_file():
                        row = _timeout_row(
                            trace.name,
                            "mt replay failed",
                            error_detail=output[-1500:],
                        ) | {"threads": tier}
                    else:
                        _run_compare(
                            artifacts,
                            config.davincioo_root,
                            prepared,
                            cpp_summary=saved_cpp,
                            rtl_summary=rtl_summary,
                            output=comparison_out,
                            threads=tier,
                            cpp_status="pass",
                            cpp_stage=f"cpp-replay-threads-{tier}",
                            cpp_exit_code=0,
                            cpp_log=replay_log,
                            rtl_status=(
                                "pass" if rtl_ok.get(trace.name) else "fail"
                            ),
                            rtl_stage="verilator-replay",
                            rtl_exit_code=0,
                            rtl_log=None,
                            timeout_s=max(
                                1,
                                int(
                                    timeout_s
                                    - (time.monotonic() - matrix_started)
                                ),
                            ),
                        )
                        row = _row_from_comparison(trace.name, comparison_out)
                        if row is None:
                            row = _timeout_row(
                                trace.name, "mt compare produced no result"
                            )
                        row["threads"] = tier
                        baseline_row = next(
                            (
                                item
                                for item in run_rows[baseline]
                                if item.get("trace_name") == trace.name
                            ),
                            None,
                        )
                        baseline_rate = (
                            (baseline_row or {}).get("cycles_per_s")
                            if baseline_row
                            else None
                        )
                        row["baseline_cycles_per_s"] = baseline_rate
                        rate = row.get("cycles_per_s")
                        row["speedup"] = (
                            float(rate) / float(baseline_rate)
                            if rate and baseline_rate
                            else None
                        )
                    tier_rows.append(row)
                    continue
                # align 路径：首档全部 trace（首条生成模型，其余
                # SKIP_MODEL_GENERATE=1 复用生成、仍逐 trace 重放 Verilator 产
                # 出参考）；后续档每档首条 trace 不带 SKIP——用本档旗标重新生
                # 成并重建模型。
                trace_env = tier_env.copy()
                if index > 0:
                    trace_env["SKIP_MODEL_GENERATE"] = "1"
                code, output, trace_timeout = artifacts.run(
                    f"mt-align:{trace.name}:threads-{tier}",
                    [
                        "bash",
                        str(align_script),
                        str(prepared.clone),
                        str(trace),
                        str(align_out),
                        str(config.drain_cycles),
                        str(config.treg_bits),
                        str(build_jobs),
                        config.cxx,
                    ],
                    cwd=config.davincioo_root,
                    env=trace_env,
                    timeout_s=remaining,
                )
                align_outputs.append(output)
                if trace_timeout:
                    timed_out = True
                    tier_rows.append(
                        _timeout_row(trace.name, "mt align timed out")
                        | {"threads": tier}
                    )
                    if tier_index == 0:
                        baseline_ok_by_trace[trace.name] = False
                        rtl_ok[trace.name] = False
                    break
                if tier_index == 0:
                    comparison_path = align_out / "comparison.json"
                    row = _row_from_comparison(trace.name, comparison_path)
                    if row is None:
                        row = {
                            "variant": "davinci_top",
                            "trace_name": trace.name,
                            "common_metrics_match": False,
                            "mismatched_metrics": [],
                            "error": "mt align produced no comparison",
                            "error_detail": output[-1500:],
                            "verilator_error": "",
                            "verilator_error_detail": "",
                        }
                    row["threads"] = tier
                    row["baseline_cycles_per_s"] = row.get("cycles_per_s")
                    row["speedup"] = 1.0 if row.get("cycles_per_s") else None
                    baseline_ok_by_trace[trace.name] = not row.get("error")
                    rtl_ok[trace.name] = not row.get("verilator_error")
                    _copy(
                        comparison_path,
                        artifacts.directory
                        / "mt"
                        / "baseline"
                        / f"{stem}.json",
                    )
                    _copy(
                        align_out / "rtl/replay.json",
                        artifacts.directory
                        / "mt"
                        / "rtl"
                        / f"{stem}.json",
                    )
                else:
                    # 后续档首条 trace：align 自带 compare（rtl 顺带刷新）。
                    if code != 0:
                        tier_rows.append(
                            _timeout_row(
                                trace.name,
                                "mt align failed",
                                error_detail=output[-1500:],
                            )
                            | {"threads": tier}
                        )
                        continue
                    comparison_path = align_out / "comparison.json"
                    row = _row_from_comparison(trace.name, comparison_path)
                    if row is None:
                        row = _timeout_row(
                            trace.name, "mt align produced no comparison"
                        )
                    row["threads"] = tier
                    _copy(
                        comparison_path,
                        artifacts.directory
                        / "mt"
                        / "comparisons"
                        / f"{stem}-threads-{tier}.json",
                    )
                    _copy(
                        align_out / "rtl/replay.json",
                        artifacts.directory
                        / "mt"
                        / "rtl"
                        / f"{stem}.json",
                    )
                    baseline_row = next(
                        (
                            item
                            for item in run_rows[baseline]
                            if item.get("trace_name") == trace.name
                        ),
                        None,
                    )
                    baseline_rate = (
                        (baseline_row or {}).get("cycles_per_s")
                        if baseline_row
                        else None
                    )
                    row["baseline_cycles_per_s"] = baseline_rate
                    rate = row.get("cycles_per_s")
                    row["speedup"] = (
                        float(rate) / float(baseline_rate)
                        if rate and baseline_rate
                        else None
                    )
                _copy(
                    align_out / "cpp/replay.json",
                    artifacts.directory
                    / "mt"
                    / "threads"
                    / str(tier)
                    / f"{stem}.json",
                )
                tier_rows.append(row)
            run_rows[tier] = tier_rows
            run_status[tier] = _run_status(tier_rows, timed_out)

        runs: list[dict[str, Any]] = []
        for tier in threads:
            rows = run_rows.get(tier, [])
            runs.append(
                {
                    "threads": tier,
                    "status": run_status.get(tier, "fail"),
                    "rows": rows,
                    "matrix_seconds": round(
                        time.monotonic() - matrix_started, 1
                    ),
                }
            )
        all_rows = [row for row in run_rows[baseline]]
        every_row = [
            row for rows in run_rows.values() for row in rows
        ]
        best_tier = max(
            threads,
            key=lambda tier: _geo_mean(
                [
                    float(row["speedup"])
                    for row in run_rows.get(tier, [])
                    if isinstance(row.get("speedup"), (int, float))
                ]
            )
            or 0.0,
        )
        best_speedup = _geo_mean(
            [
                float(row["speedup"])
                for row in run_rows.get(best_tier, [])
                if isinstance(row.get("speedup"), (int, float))
            ]
        )
        if timed_out:
            status = "timeout"
        elif any(
            row.get("error") or row.get("verilator_error")
            for row in every_row
        ):
            status = "fail"
        elif any(
            not row.get("common_metrics_match")
            for rows in run_rows.values()
            for row in rows
        ):
            status = "partial"
        else:
            status = "pass"
        result = {
            "status": status,
            "stage": "complete",
            "error": "" if status == "pass" else "mt matrix reported failures",
            "pipeline": pipelines.MT,
                    "baseline": config.baseline,
            "branch": task.branch,
            "sha": task.sha,
            "author": task.author,
            "commit_url": task.commit_url,
            "total_seconds": round(time.monotonic() - started, 1),
            "compile_seconds": prepared.compile_seconds,
            "matrix_seconds": round(time.monotonic() - matrix_started, 1),
            "threads": threads,
            "rows": all_rows,
            "mt": {
                "threads": threads,
                "baseline_threads": baseline,
                "best_threads": best_tier,
                "best_speedup": best_speedup,
                "runs": runs,
            },
            "log_tail": log_tail("\n".join(align_outputs)),
            **prepared.extra,
        }
        return artifacts.finish(result)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _run_status(rows: list[dict[str, Any]], timed_out: bool) -> str:
    if timed_out:
        return "timeout"
    if not rows:
        return "fail"
    if any(row.get("error") or row.get("verilator_error") for row in rows):
        return "fail"
    if any(not row.get("common_metrics_match") for row in rows):
        return "partial"
    return "pass"
