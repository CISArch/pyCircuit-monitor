"""Backend pipeline: generated Verilog, Yosys resource counts, Vivado PPA."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from typing import Any

from . import pipelines
from .area import run_area_synthesis
from .config import Config
from .prepare import PrepareFailure, _TaskArtifacts, prepare_source
from .security import log_tail
from .task import TaskSpec


_SYNC_MEM_RE = re.compile(r"pyc_sync_mem_nm\s*#\s*\(([^;]*?)\)\s*\w+\s*\(", re.S)
_SYNC_MEM_PORTS_RE = re.compile(
    r"\.R_PORTS\s*\(\s*(\d+)\s*\)\s*,\s*\.W_PORTS\s*\(\s*(\d+)\s*\)"
)
_UTIL_ROW_RE = re.compile(r"^\|\s*([^|]+?)\s*\|([^|]*)\|([^|]*)\|([^|]*)\|([^|]*)\|([^|]*)\|\s*$")
_LICENSE_ERROR = re.compile(
    r"Common 17-3969|No such feature|Vivado_Tier|"
    r"cannot be launched because a valid license",
    re.IGNORECASE,
)
_TEMPLATE = Path(__file__).with_name("vivado_templates") / "pyc_sync_mem_nm_1r1w.v"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _number(text: str) -> float | None:
    try:
        return float(text.strip())
    except (TypeError, ValueError):
        return None


def _prepend_synthesis(verilog: Path, destination: Path) -> None:
    content = verilog.read_text(encoding="utf-8", errors="replace")
    destination.write_text(
        "`define SYNTHESIS 1\n" + content, encoding="utf-8"
    )


def _copy_includes(source: Path, destination: Path) -> list[Path]:
    destination.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    if not source.is_dir():
        return copied
    for item in source.iterdir():
        if item.suffix in {".v", ".vh"}:
            target = destination / item.name
            shutil.copy2(item, target)
            copied.append(target)
    return copied


def _patch_sync_mem(verilog: Path, includes: Path) -> tuple[bool, str]:
    """Replace the generic sync-memory template with a Vivado-safe 1R1W form.

    Vivado rejects the nested ``mem[addr][slice]`` part-select used by the
    generic N-write-port template. Every instantiation in the generated core
    is 1R1W, so a semantics-preserving specialization is enough; any other
    port combination is reported instead of silently synthesizing different
    behaviour.
    """

    text = verilog.read_text(encoding="utf-8", errors="replace")
    instantiations = _SYNC_MEM_RE.findall(text)
    if not instantiations:
        return True, "no pyc_sync_mem_nm instantiations"
    unsupported: list[str] = []
    for params in instantiations:
        values = {
            name: int(value)
            for name, value in re.findall(r"\.(\w+)\s*\(\s*(\d+)\s*\)", params)
        }
        read_ports = values.get("R_PORTS", 1)
        write_ports = values.get("W_PORTS", 1)
        if read_ports != 1 or write_ports != 1:
            unsupported.append(f"R_PORTS={read_ports}, W_PORTS={write_ports}")
    if unsupported:
        return (
            False,
            "Vivado backend only supports 1R1W pyc_sync_mem_nm: "
            + ", ".join(sorted(set(unsupported))),
        )
    if not _TEMPLATE.is_file():
        return False, f"Vivado 1R1W template is missing: {_TEMPLATE}"
    shutil.copy2(_TEMPLATE, includes / "pyc_sync_mem_nm.v")
    return True, f"patched {len(instantiations)} pyc_sync_mem_nm instance(s)"


def _constraints(path: Path, clock_ns: float) -> None:
    path.write_text(
        "create_clock -name clk -period "
        f"{clock_ns:.3f} [get_ports clk]\n",
        encoding="utf-8",
    )


def _synth_tcl(
    path: Path,
    *,
    top: str,
    part: str,
    directive: str,
    max_threads: int,
) -> None:
    path.write_text(
        "\n".join(
            [
                f"set_param general.maxThreads {max_threads}",
                "set_property include_dirs [list ./includes] [current_fileset]",
                "read_verilog -sv ./input.v",
                "read_xdc ./constraints.xdc",
                (
                    f"synth_design -top {top} -part {part} "
                    f"-directive {directive} -flatten_hierarchy rebuilt "
                    f"-no_timing_driven"
                ),
                "report_utilization -file util.rpt",
                "report_timing_summary -file timing.rpt -max_paths 10",
                "set fp [open summary.txt w]",
                (
                    "set setup_path [get_timing_paths -max_paths 1 "
                    "-nworst 1 -setup -quiet]"
                ),
                (
                    'if {[llength $setup_path]} { puts $fp '
                    '"WNS_NS=[get_property SLACK $setup_path]" } '
                    'else { puts $fp "WNS_NS=" }'
                ),
                (
                    "set hold_path [get_timing_paths -max_paths 1 "
                    "-nworst 1 -hold -quiet]"
                ),
                (
                    'if {[llength $hold_path]} { puts $fp '
                    '"WHS_NS=[get_property SLACK $hold_path]" } '
                    'else { puts $fp "WHS_NS=" }'
                ),
                "close $fp",
                'puts "PYC_BACKEND_SYNTH_OK"',
                "exit",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _yosys_script(
    path: Path, *, top: str, stat_json: Path
) -> None:
    path.write_text(
        "\n".join(
            [
                "read_verilog -sv -Iincludes ./input.v",
                f"hierarchy -check -top {top}",
                "proc",
                "memory_collect",
                f"tee -o {stat_json} stat -json",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _parse_yosys_stat(path: Path, top: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    design = value.get("design")
    if isinstance(design, dict) and "num_cells" in design:
        # Yosys 0.52+ emits an aggregate "design" block whose cell counts
        # exclude submodule instances, so no flattening is needed.
        module = design
        hierarchical = False
    else:
        modules = value.get("modules")
        if not isinstance(modules, dict) or not modules:
            return {}
        hierarchical = any(
            isinstance(item.get("num_cells"), dict)
            for item in modules.values()
            if isinstance(item, dict)
        )
        if hierarchical:
            cells = 0
            wire_bits = 0
            wires = 0
            cells_by_type: dict[str, int] = {}
            for item in modules.values():
                if not isinstance(item, dict):
                    continue
                cells += int(
                    (item.get("num_cells") or {}).get("local_count") or 0
                )
                wire_bits += int(
                    (item.get("num_wire_bits") or {}).get("local_count") or 0
                )
                wires += int(
                    (item.get("num_wires") or {}).get("local_count") or 0
                )
                for name, entry in (item.get("num_cells_by_type") or {}).items():
                    if not isinstance(entry, dict):
                        continue
                    cells_by_type[str(name)] = (
                        cells_by_type.get(str(name), 0)
                        + int(entry.get("local_count") or 0)
                    )
            module = {
                "num_cells": cells,
                "num_wire_bits": wire_bits,
                "num_wires": wires,
                "num_cells_by_type": cells_by_type,
            }
        else:
            candidate = modules.get(f"\\{top}") or modules.get(top)
            if not isinstance(candidate, dict):
                candidates = [
                    item for item in modules.values() if isinstance(item, dict)
                ]
                candidate = max(
                    candidates,
                    key=lambda item: int(item.get("num_cells") or 0),
                    default={},
                )
            module = candidate
    raw_types = module.get("num_cells_by_type")
    cells_by_type = {
        str(name): int(count or 0)
        for name, count in (raw_types or {}).items()
        if isinstance(count, (int, float))
    }
    dff = sum(
        count
        for name, count in cells_by_type.items()
        if "ff" in str(name).lower()
    )
    memories = int(cells_by_type.get("$mem_v2") or 0)
    return {
        "num_cells": int(module.get("num_cells") or 0),
        "num_wire_bits": int(module.get("num_wire_bits") or 0),
        "num_wires": int(module.get("num_wires") or 0),
        "dff": dff,
        "memories": memories,
        "cells_by_type": dict(
            sorted(cells_by_type.items(), key=lambda item: -item[1])
        ),
        "hierarchical": hierarchical,
    }


def _parse_utilization(path: Path) -> dict[str, Any]:
    """Extract LUT/FF/BRAM/DSP usage from a Vivado utilization report."""

    wanted = {
        "Slice LUTs": "lut",
        "Slice Registers": "ff",
        "Block RAM Tile": "bram",
        "DSPs": "dsp",
    }
    result: dict[str, Any] = {
        "lut": None,
        "lut_pct": None,
        "ff": None,
        "ff_pct": None,
        "bram": None,
        "bram_pct": None,
        "dsp": None,
        "dsp_pct": None,
    }
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return result
    for line in lines:
        match = _UTIL_ROW_RE.match(line)
        if match is None:
            continue
        label = match.group(1).replace("*", "").strip()
        key = wanted.get(label)
        if key is None:
            continue
        used = _number(match.group(2))
        total = _number(match.group(5))
        pct = _number(match.group(6))
        result[key] = int(used) if used is not None else None
        result[f"{key}_pct"] = (
            round(100.0 * used / total, 2)
            if used is not None and total
            else (round(pct, 2) if pct is not None else None)
        )
    return result


def _parse_timing(path: Path) -> dict[str, Any]:
    """Extract WNS/TNS/WHS/THS from the design timing summary table."""

    result = {
        "wns_ns": None,
        "tns_ns": None,
        "whs_ns": None,
        "ths_ns": None,
    }
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return result
    header_index = next(
        (
            index
            for index, line in enumerate(lines)
            if "WNS(ns)" in line and "TNS(ns)" in line
        ),
        None,
    )
    if header_index is not None:
        for line in lines[header_index + 1 : header_index + 6]:
            values = [
                _number(token)
                for token in re.findall(r"-?\d+(?:\.\d+)?", line)
            ]
            values = [value for value in values if value is not None]
            if len(values) >= 6:
                # Standard Vivado summary: WNS, TNS, TNS failing/total,
                # WHS, THS, THS failing/total, ...
                result.update(
                    {
                        "wns_ns": values[0],
                        "tns_ns": values[1],
                        "whs_ns": values[4],
                        "ths_ns": values[5],
                    }
                )
                break
            if len(values) >= 2:
                result.update(
                    {
                        "wns_ns": values[0],
                        "tns_ns": values[1],
                        "whs_ns": values[2] if len(values) > 2 else None,
                        "ths_ns": values[3] if len(values) > 3 else None,
                    }
                )
                break
    return result


def _read_key_values(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            key, separator, value = line.partition("=")
            if separator:
                values[key.strip()] = value.strip()
    except OSError:
        return values
    return values


def _tool_unavailable(output: str) -> bool:
    return bool(_LICENSE_ERROR.search(output))


def _run_yosys_stat(
    artifacts: _TaskArtifacts,
    config: Config,
    backend_dir: Path,
    *,
    top: str,
    yosys_bin: str,
    timeout_s: int,
) -> dict[str, Any]:
    started = time.monotonic()
    stat_json = backend_dir / "yosys" / "stat.json"
    script = backend_dir / "yosys" / "stat.ys"
    stat_json.parent.mkdir(parents=True, exist_ok=True)
    _yosys_script(script, top=top, stat_json=stat_json)
    try:
        code, output, timed_out = artifacts.run(
            "yosys-stat",
            [yosys_bin, "-s", str(script)],
            cwd=backend_dir,
            env=os.environ.copy(),
            timeout_s=timeout_s,
        )
    except OSError as exc:
        code, output, timed_out = -1, f"could not start yosys: {exc}", False
    (backend_dir / "yosys" / "stat.log").write_text(
        output, encoding="utf-8", errors="replace"
    )
    stat = _parse_yosys_stat(stat_json, top)
    if timed_out:
        status = "timeout"
        error = f"yosys resource stat timed out after {timeout_s}s"
    elif code != 0:
        status = "fail"
        error = "yosys resource stat failed"
    elif not stat:
        status = "fail"
        error = "yosys produced no parseable stat JSON"
    else:
        status = "pass"
        error = ""
    return {
        "status": status,
        "seconds": round(time.monotonic() - started, 1),
        "stat": stat,
        "reports": [
            str(stat_json.relative_to(backend_dir)),
            str((backend_dir / "yosys" / "stat.log").relative_to(backend_dir)),
        ],
        "error": error,
        "log_tail": log_tail(output),
    }


def _run_yosys_area(
    artifacts: _TaskArtifacts,
    config: Config,
    backend_dir: Path,
    *,
    top: str,
    timeout_s: int,
) -> dict[str, Any]:
    started = time.monotonic()
    if config.area_liberty is None or not Path(config.area_liberty).is_file():
        return {
            "status": "disabled",
            "seconds": 0.0,
            "chip_area": None,
            "cells": None,
            "error": "Nangate45 liberty is not configured",
            "reports": [],
        }
    result = run_area_synthesis(
        backend_dir / "input.v",
        top,
        backend_dir / "yosys" / "area",
        yosys=config.area_yosys,
        liberty=config.area_liberty,
        timeout_s=timeout_s,
        include_dirs=(backend_dir / "includes",),
    )
    result.update(
        {
            "seconds": round(time.monotonic() - started, 1),
            "reports": [str(backend_dir / "yosys" / "area")],
        }
    )
    return result


def _run_vivado(
    artifacts: _TaskArtifacts,
    config: Config,
    backend_dir: Path,
    *,
    vivado_bin: str,
    license_file: str,
    top: str,
    part: str,
    clock_ns: float,
    directive: str,
    max_threads: int,
    timeout_s: int,
) -> dict[str, Any]:
    started = time.monotonic()
    vivado_dir = backend_dir / "vivado"
    vivado_dir.mkdir(parents=True, exist_ok=True)
    # The generated include/constraint/input files live one level up.
    work = backend_dir
    _synth_tcl(
        vivado_dir / "synth.tcl",
        top=top,
        part=part,
        directive=directive,
        max_threads=max_threads,
    )
    env = os.environ.copy()
    if license_file:
        env["XILINXD_LICENSE_FILE"] = license_file
    try:
        code, output, timed_out = artifacts.run(
            "vivado-synth",
            [
                vivado_bin,
                "-mode",
                "batch",
                "-nojournal",
                "-nolog",
                "-notrace",
                "-source",
                str(vivado_dir / "synth.tcl"),
            ],
            cwd=work,
            env=env,
            timeout_s=timeout_s,
        )
    except OSError as exc:
        code, output, timed_out = (
            -1,
            f"could not start Vivado: {exc}",
            False,
        )
    (vivado_dir / "vivado.log").write_text(
        output, encoding="utf-8", errors="replace"
    )
    utilization = _parse_utilization(work / "util.rpt")
    timing = _parse_timing(work / "timing.rpt")
    summary = _read_key_values(work / "summary.txt")
    for key, field in (("WNS_NS", "wns_ns"), ("WHS_NS", "whs_ns")):
        if timing.get(field) is None and summary.get(key) not in (None, ""):
            try:
                timing[field] = float(summary[key])
            except ValueError:
                pass
    if _tool_unavailable(output):
        status = "fail"
        stage = "tool-unavailable"
        error = (
            "Vivado license unavailable; install a Vivado_Tier/Standard "
            "license at the configured license_file"
        )
    elif timed_out:
        status = "timeout"
        stage = "vivado"
        error = f"Vivado synth timed out after {timeout_s}s"
    elif code != 0:
        status = "fail"
        stage = "vivado"
        error = "Vivado synth failed"
    elif utilization.get("lut") is None:
        status = "fail"
        stage = "vivado"
        error = "Vivado produced no parseable utilization report"
    else:
        status = "pass"
        stage = "complete"
        error = ""
    reports = [
        str(path.relative_to(backend_dir))
        for path in (
            vivado_dir / "synth.tcl",
            vivado_dir / "vivado.log",
            work / "util.rpt",
            work / "timing.rpt",
            work / "summary.txt",
        )
        if path.is_file()
    ]
    return {
        "status": status,
        "stage": stage,
        "seconds": round(time.monotonic() - started, 1),
        "utilization": utilization,
        "timing": timing,
        "reports": reports,
        "error": error,
        "version": _vivado_version(output),
        "log_tail": log_tail(output),
    }


def _vivado_version(output: str) -> str:
    match = re.search(r"Vivado v(\d{4}\.\d+)", output)
    return match.group(1) if match else ""


def _yosys_version(
    artifacts: _TaskArtifacts, yosys_bin: str
) -> str:
    if not yosys_bin:
        return ""
    try:
        code, output, _ = artifacts.run(
            "yosys-version",
            [yosys_bin, "-V"],
            cwd=Path.cwd(),
            env=None,
            timeout_s=30,
        )
    except OSError:
        return ""
    if code != 0:
        return ""
    match = re.search(r"Yosys\s+([0-9][^\s]*)", output)
    return match.group(1) if match else ""


def run_backend_task(
    task: TaskSpec, config: Config, options: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Generate Verilog, measure Yosys resources, then run Vivado synth."""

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
                "pipeline": pipelines.BACKEND,
                "baseline": config.baseline,
                "branch": task.branch,
                "sha": task.sha,
                "author": task.author,
                "commit_url": task.commit_url,
                "total_seconds": 0.0,
                "compile_seconds": None,
                "matrix_seconds": 0.0,
                "rows": [],
                "backend": {},
                "log_tail": "",
            }
        )
    options = options or {}
    top = str(options.get("top") or config.vivado_top)
    part = str(options.get("part") or config.vivado_part)
    clock_ns = float(options.get("clock_ns") or config.vivado_clock_ns)
    directive = str(options.get("directive") or config.vivado_directive)
    max_threads = int(
        options.get("max_threads") or config.vivado_max_threads
    )
    vivado_timeout = int(
        options.get("timeout_s") or config.backend_timeout_s
    )
    yosys_timeout = int(
        options.get("yosys_timeout_s") or config.yosys_timeout_s
    )
    area_enabled = bool(
        options.get("yosys_area", config.yosys_area)
    )
    area_timeout = int(
        options.get("yosys_area_timeout_s") or config.yosys_area_timeout_s
    )
    root = config.work_dir / pipelines.BACKEND
    try:
        prepared = prepare_source(task, config, artifacts, root)
    except PrepareFailure as exc:
        shutil.rmtree(root, ignore_errors=True)
        return artifacts.finish(
            {
                "status": exc.status,
                "stage": exc.stage,
                "error": exc.message,
                "pipeline": pipelines.BACKEND,
                    "baseline": config.baseline,
                "branch": task.branch,
                "sha": task.sha,
                "author": task.author,
                "commit_url": task.commit_url,
                "total_seconds": round(time.monotonic() - started, 1),
                "compile_seconds": exc.compile_seconds,
                "matrix_seconds": None,
                "rows": [],
                "backend": {},
                "log_tail": log_tail(exc.output),
                **exc.extra,
            }
        )
    task = prepared.task
    try:
        backend_dir = artifacts.directory
        if backend_dir is None:
            return artifacts.finish(
                {
                    "status": "fail",
                    "stage": "workspace",
                    "error": "task log directory is unavailable",
                    "pipeline": pipelines.BACKEND,
                    "baseline": config.baseline,
                    "branch": task.branch,
                    "sha": task.sha,
                    "author": task.author,
                    "commit_url": task.commit_url,
                    "total_seconds": round(time.monotonic() - started, 1),
                    "compile_seconds": prepared.compile_seconds,
                    "rows": [],
                    "backend": {},
                    "log_tail": "",
                }
            )
        verilog_dir = prepared.root / "verilog"
        generate_env = os.environ.copy()
        generate_env.pop("PYC_DUMP_PASS_IR", None)
        generate_env["PYTHONDONTWRITEBYTECODE"] = "1"
        code, output, _ = artifacts.run(
            "verilog-generate",
            [
                sys.executable,
                str(
                    config.davincioo_root
                    / "model/rtl/build_pycircuit_module.py"
                ),
                "--repo-root",
                str(config.davincioo_root),
                "--module",
                top,
                "--out-dir",
                str(verilog_dir),
                "--pycircuit-root",
                str(prepared.clone),
                "--pycc",
                str(prepared.pycc),
                "--backend",
                "verilator",
            ],
            cwd=config.davincioo_root,
            env=generate_env,
            timeout_s=min(config.build_timeout_s, 3600),
        )
        generated = verilog_dir / f"{top}.v"
        if code != 0 or not generated.is_file():
            return artifacts.finish(
                {
                    "status": "fail",
                    "stage": "verilog-generate",
                    "error": "Verilog generation failed",
                    "pipeline": pipelines.BACKEND,
                    "baseline": config.baseline,
                    "branch": task.branch,
                    "sha": task.sha,
                    "author": task.author,
                    "commit_url": task.commit_url,
                    "total_seconds": round(time.monotonic() - started, 1),
                    "compile_seconds": prepared.compile_seconds,
                    "rows": [],
                    "backend": {},
                    "log_tail": log_tail(output),
                }
            )

        _prepend_synthesis(generated, backend_dir / "input.v")
        include_source = (
            prepared.clone
            / ".pycircuit_out/toolchain/install/include/verilog"
        )
        _copy_includes(include_source, backend_dir / "includes")
        patched, patch_message = _patch_sync_mem(
            generated, backend_dir / "includes"
        )
        (backend_dir / "patches.log").write_text(
            patch_message + "\n", encoding="utf-8"
        )
        if not patched:
            return artifacts.finish(
                {
                    "status": "fail",
                    "stage": "unsupported-template",
                    "error": patch_message,
                    "pipeline": pipelines.BACKEND,
                    "baseline": config.baseline,
                    "branch": task.branch,
                    "sha": task.sha,
                    "author": task.author,
                    "commit_url": task.commit_url,
                    "total_seconds": round(time.monotonic() - started, 1),
                    "compile_seconds": prepared.compile_seconds,
                    "rows": [],
                    "backend": {},
                    "log_tail": log_tail(patch_message),
                }
            )
        _constraints(backend_dir / "constraints.xdc", clock_ns)
        backend_started = time.monotonic()
        yosys_bin = str(
            options.get("yosys_bin", config.yosys_bin) or ""
        ).strip()
        if yosys_bin:
            yosys = _run_yosys_stat(
                artifacts,
                config,
                backend_dir,
                top=top,
                yosys_bin=yosys_bin,
                timeout_s=yosys_timeout,
            )
        else:
            yosys = {
                "status": "disabled",
                "seconds": 0.0,
                "stat": {},
                "reports": [],
                "error": "",
            }
        area: dict[str, Any] | None = None
        if area_enabled:
            area = _run_yosys_area(
                artifacts,
                config,
                backend_dir,
                top=top,
                timeout_s=area_timeout,
            )
        # Vivado is intentionally disabled for now: the full core is far
        # larger than the installed parts, so synth runs for hours and never
        # produces reports.  Keep the helper for a future larger device /
        # reduced top, but make Yosys the only stage.
        vivado: dict[str, Any] = {
            "status": "disabled",
            "stage": "complete",
            "seconds": 0.0,
            "utilization": {},
            "timing": {},
            "reports": [],
            "error": "",
            "version": "",
            "log_tail": "",
        }
        stages = [yosys["status"]]
        stages = [item for item in stages if item != "disabled"]
        if area is not None and area.get("status") != "disabled":
            stages.append(str(area.get("status")))
        if not stages:
            status = "fail"
            stage = "complete"
            error = "no synthesis stage is enabled"
        elif "timeout" in stages:
            status = "timeout" if all(item == "timeout" for item in stages) else "partial"
            stage = "complete"
            error = "one or more synthesis stages timed out"
        elif all(item == "pass" for item in stages):
            status = "pass"
            stage = "complete"
            error = ""
        elif any(item == "pass" for item in stages):
            status = "partial"
            stage = "complete"
            error = "one or more synthesis stages failed"
        else:
            status = "fail"
            stage = "complete"
            error = "all synthesis stages failed"
        result = {
            "status": status,
            "stage": stage,
            "error": error,
            "pipeline": pipelines.BACKEND,
                    "baseline": config.baseline,
            "branch": task.branch,
            "sha": task.sha,
            "author": task.author,
            "commit_url": task.commit_url,
            "total_seconds": round(time.monotonic() - started, 1),
            "compile_seconds": prepared.compile_seconds,
            "matrix_seconds": round(time.monotonic() - backend_started, 1),
            "rows": [],
            "backend": {
                "tool_versions": {
                    "yosys": _yosys_version(artifacts, yosys_bin),
                    "vivado": "",
                },
                "part": part,
                "clock_ns": clock_ns,
                "top": top,
                "directive": directive,
                "synth_only": True,
                "yosys": {
                    "status": yosys["status"],
                    "seconds": yosys["seconds"],
                    "stat": yosys.get("stat") or {},
                    "area": area,
                    "reports": yosys.get("reports") or [],
                    "error": yosys.get("error") or "",
                },
                "vivado": {},
                "patches": patch_message,
            },
            "log_tail": log_tail(
                "\n".join(
                    [
                        output,
                        str(yosys.get("log_tail") or ""),
                    ]
                )
            ),
            **prepared.extra,
        }
        return artifacts.finish(result)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def probe_backend(
    config: Config, options: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Cheaply verify Yosys and the Vivado license inside the runtime."""

    options = options or {}
    bin_path = str(options.get("vivado_bin") or config.vivado_bin)
    license_file = str(
        options.get("license_file") or config.vivado_license_file
    )
    part = str(options.get("part") or config.vivado_part)
    yosys_bin = str(options.get("yosys_bin") or config.yosys_bin)
    checked_at = _now()
    yosys_version = ""
    try:
        completed = subprocess.run(
            [yosys_bin, "-V"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if completed.returncode == 0:
            match = re.search(r"Yosys\s+([0-9][^\s]*)", completed.stdout)
            yosys_version = match.group(1) if match else ""
    except (OSError, Exception):
        yosys_version = ""
    if not Path(bin_path).is_file():
        return {
            "ok": False,
            "available": False,
            "version": "",
            "yosys_version": yosys_version,
            "error": f"Vivado executable not found: {bin_path}",
            "checked_at": checked_at,
        }
    with tempfile.TemporaryDirectory(prefix="auto-perf-probe-") as temp:
        root = Path(temp)
        (root / "top.v").write_text(
            "module top(input clk, input rst, input [7:0] d, "
            "output reg [7:0] q);\n"
            "  always @(posedge clk) q <= rst ? 8'd0 : d + 8'd1;\n"
            "endmodule\n",
            encoding="utf-8",
        )
        (root / "constraints.xdc").write_text(
            "create_clock -name clk -period 10.000 [get_ports clk]\n",
            encoding="utf-8",
        )
        (root / "probe.tcl").write_text(
            "\n".join(
                [
                    "read_verilog -sv ./top.v",
                    "read_xdc ./constraints.xdc",
                    f"synth_design -top top -part {part}",
                    "report_utilization -file util.rpt",
                    'puts "PYC_PROBE_OK"',
                    "exit",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        env = os.environ.copy()
        if license_file:
            env["XILINXD_LICENSE_FILE"] = license_file
        try:
            completed = subprocess.run(
                [
                    bin_path,
                    "-mode",
                    "batch",
                    "-nojournal",
                    "-nolog",
                    "-notrace",
                    "-source",
                    str(root / "probe.tcl"),
                ],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=300,
            )
            output = (completed.stdout or "") + (completed.stderr or "")
            version = _vivado_version(output)
            if completed.returncode == 0 and "PYC_PROBE_OK" in output:
                return {
                    "ok": True,
                    "available": True,
                    "version": version,
                    "yosys_version": yosys_version,
                    "error": "",
                    "checked_at": checked_at,
                }
            error = (
                "Vivado license unavailable (Vivado_Tier/Standard)"
                if _tool_unavailable(output)
                else log_tail(output[-800:], limit=800)
            )
            return {
                "ok": False,
                "available": False,
                "version": version,
                "yosys_version": yosys_version,
                "error": error or "Vivado probe failed",
                "checked_at": checked_at,
            }
        except (OSError, Exception) as exc:
            return {
                "ok": False,
                "available": False,
                "version": "",
                "yosys_version": yosys_version,
                "error": f"Vivado probe failed: {type(exc).__name__}",
                "checked_at": checked_at,
            }
