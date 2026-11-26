"""Nangate45 area synthesis of generated Verilog through local Yosys/ABC.

The flow mirrors the research-only pyCircuit eda/nangate45 backend: map
RTL to the non-manufacturable Nangate45 open cell library and report the
area from Yosys stat -liberty. Area runs are decoupled from performance
tests and never gate them.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time
from typing import Any


_TOP_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
_CHIP_AREA_RE = re.compile(r"Chip area for module[^:\n]*:\s*([0-9.eE+-]+)")
_CELL_COUNT_RE = re.compile(r"Number of cells:\s*(\d+)", re.IGNORECASE)


def parse_area_report(report):
    """Extract chip area and cell count from a Yosys stat report."""

    area_match = _CHIP_AREA_RE.search(report)
    cells_match = _CELL_COUNT_RE.search(report)
    area = None
    if area_match is not None:
        try:
            area = float(area_match.group(1))
        except ValueError:
            area = None
    cells = None
    if cells_match is not None:
        try:
            cells = int(cells_match.group(1))
        except ValueError:
            cells = None
    return {"chip_area": area, "cells": cells}


def render_yosys_script(*, top, verilog_path, liberty, report_path, mapped_path, include_dirs=()):
    """Render the synthesis script used by the nangate45 backend."""

    if not _TOP_RE.fullmatch(top):
        raise ValueError(f"invalid Verilog top for area synthesis: {top!r}")
    include_args = "".join(f" -I{d}" for d in include_dirs)
    return "\n".join(
        [
            (
                f"read_verilog -sv -DSYNTHESIS{include_args} "
                f"{json.dumps(str(verilog_path))}"
            ),
            f"hierarchy -check -top {top}",
            "proc",
            "flatten",
            "opt",
            "memory",
            "opt",
            "techmap",
            "opt",
            f"dfflibmap -liberty {json.dumps(str(liberty))}",
            f"abc -liberty {json.dumps(str(liberty))}",
            "clean",
            (
                # tee -o does not strip shell-style quotes in yosys 0.52,
                # so the report path must stay unquoted (no spaces: it is
                # always under the synthesized work directory).
                f"tee -o {report_path} "
                f"stat -liberty {json.dumps(str(liberty))}"
            ),
            f"write_verilog -noattr {json.dumps(str(mapped_path))}",
        ]
    ) + "\n"


def _terminate(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=10)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run_area_synthesis(verilog_path, top, work_dir, *, yosys, liberty, timeout_s, include_dirs=()):
    """Synthesize one Verilog file and return an area-result dictionary.

    The dictionary always carries the identifying fields so callers can
    render a Feishu card for pass and failure alike.
    """

    started = time.monotonic()
    base = {
        "status": "fail",
        "stage": "area",
        "error": "",
        "top": top,
        "verilog_path": str(verilog_path),
        "chip_area": None,
        "cells": None,
        "total_seconds": None,
        "log_dir": "",
    }

    def finish(result):
        result["total_seconds"] = round(time.monotonic() - started, 1)
        return result

    if not verilog_path.is_file():
        base["error"] = f"area input Verilog is missing: {verilog_path}"
        return finish(base)
    root = work_dir
    try:
        output_dir = root / "output"
        report_dir = root / "rpt"
        log_dir = root / "log"
        for directory in (output_dir, report_dir, log_dir):
            directory.mkdir(parents=True, exist_ok=True)
        script = root / "synth.ys"
        script.write_text(
            render_yosys_script(
                top=top,
                verilog_path=verilog_path,
                liberty=liberty,
                report_path=report_dir / "stat.rpt",
                mapped_path=output_dir / (top + ".mapped.v"),
                include_dirs=include_dirs,
            ),
            encoding="utf-8",
        )
        try:
            process = subprocess.Popen(
                [yosys, "-s", str(script)],
                cwd=root,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            base["error"] = f"could not start yosys: {exc}"
            return finish(base)
        timed_out = False
        try:
            output, _ = process.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _terminate(process)
            output, _ = process.communicate()
        (log_dir / "yosys.log").write_text(output or "", encoding="utf-8")
        if timed_out:
            base["status"] = "timeout"
            base["error"] = f"yosys synthesis timed out after {timeout_s}s"
            return finish(base)
        if process.returncode != 0:
            base["error"] = (
                f"yosys exited with code {process.returncode}; "
                f"see {log_dir / 'yosys.log'}"
            )
            return finish(base)
        report_path = report_dir / "stat.rpt"
        if not report_path.is_file():
            base["error"] = f"yosys produced no stat report: {report_path}"
            return finish(base)
        report = report_path.read_text(encoding="utf-8", errors="replace")
        parsed = parse_area_report(report)
        if parsed["chip_area"] is None:
            base["error"] = "area report is missing chip area"
            return finish(base)
        base.update(parsed)
        base["status"] = "pass"
        base["log_dir"] = str(root)
        return finish(base)
    except OSError as exc:
        base["error"] = f"area synthesis I/O failure: {exc}"
        return finish(base)
