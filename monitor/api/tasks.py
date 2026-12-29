"""Task list, detail, and normalized-case endpoints (read-only)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..engine.consistency import classify, cpp_partial
from ..settings import Settings
from ..store.repo import Repo

router = APIRouter()

TASK_ID_RE = re.compile(r"^[A-Za-z0-9._:-]+$")
_STAMP_RE = re.compile(r"^task-(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})\d*Z-")
_SHA_RE = re.compile(r"-([0-9a-f]{8})(?:-(?:mt|backend))?$")
_BASELINE_SUFFIX_RE = re.compile(r"--[A-Za-z0-9_.-]+$")

_DEFAULT_LIMIT = 200
_MAX_LIMIT = 1000


def error(status: int, code: str, message: str) -> JSONResponse:
    """Uniform error body: a message string plus a stable code."""

    return JSONResponse({"error": message, "code": code}, status_code=status)


def task_id_error(task_id: str) -> JSONResponse | None:
    if not TASK_ID_RE.fullmatch(task_id) or task_id in {".", ".."}:
        return error(403, "forbidden", "invalid task id")
    return None


def task_directory(settings: Settings, task: dict[str, Any]) -> Path:
    """Directory of one known task; task_dir must stay a single segment."""

    name = str(task.get("task_dir") or task.get("id") or "")
    if not name or name != Path(name).name or Path(name).is_absolute():
        name = str(task.get("id") or "")
    return settings.tasks_dir / name


def result_of(task: dict[str, Any]) -> dict[str, Any] | None:
    result = task.get("result")
    return result if isinstance(result, dict) else None


def rows_of(result: dict[str, Any] | None) -> list[Any]:
    rows = (result or {}).get("rows")
    return rows if isinstance(rows, list) else []


def rows_with_consistency(rows: list[Any]) -> list[Any]:
    """Tag rows with their consistency class; legacy rows carry no flag."""

    tagged: list[Any] = []
    for row in rows:
        if not isinstance(row, dict):
            tagged.append(row)
            continue
        item = {**row, "consistency": classify(row)}
        if "cpp_completed" not in item and cpp_partial(item):
            item["cpp_completed"] = False
        tagged.append(item)
    return tagged


def as_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _first_number(*values: Any) -> float | None:
    for value in values:
        number = as_number(value)
        if number is not None:
            return number
    return None


def geomean(values: list[float]) -> float | None:
    if not values:
        return None
    return math.exp(sum(math.log(value) for value in values) / len(values))


def positive_numbers(rows: list[Any], key: str) -> list[float]:
    values: list[float] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        number = as_number(row.get(key))
        if number is not None and number > 0:
            values.append(number)
    return values


def pipeline_of(result: dict[str, Any] | None, task: dict[str, Any]) -> str:
    value = (result or {}).get("pipeline")
    if value in ("perf", "mt", "backend"):
        return value
    stored = task.get("pipeline")
    return stored if stored in ("perf", "mt", "backend") else "perf"


def baseline_of(result: dict[str, Any] | None, task: dict[str, Any]) -> str:
    value = (result or {}).get("baseline")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return str(task.get("baseline") or "davinci")


def params_of(
    result: dict[str, Any] | None, task: dict[str, Any]
) -> dict[str, Any] | None:
    """Manual run parameters only; a queue row's baseline key is not one."""

    if result is not None:
        params = result.get("params")
        return params if isinstance(params, dict) and params else None
    stored = task.get("params")
    if not isinstance(stored, dict):
        return None
    manual = {key: value for key, value in stored.items() if key != "baseline"}
    return manual or None


def task_ts(task: dict[str, Any]) -> str | None:
    match = _STAMP_RE.match(str(task.get("id") or ""))
    if match:
        year, month, day, hour, minute, second = match.groups()
        return f"{year}-{month}-{day}T{hour}:{minute}:{second}Z"
    created = task.get("created_at")
    if isinstance(created, str) and created:
        try:
            stamp = datetime.fromisoformat(created)
        except ValueError:
            return None
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


def _submission_group(task: dict[str, Any]) -> str:
    """Submission grouping key: delivery_id minus the per-pipeline suffix."""

    delivery = str(task.get("delivery_id") or "")
    return re.sub(r":(mt|backend)$", "", delivery)


def _sha8(task: dict[str, Any]) -> str:
    body = _BASELINE_SUFFIX_RE.sub("", str(task.get("id") or ""))
    match = _SHA_RE.search(body)
    if match:
        return match.group(1)
    sha = str(task.get("sha") or "")
    return sha[:8] or body[-8:]


def _mtime(directory: Path, task: dict[str, Any]) -> int:
    try:
        return int(directory.stat().st_mtime * 1000)
    except OSError:
        pass
    created = task.get("created_at")
    if isinstance(created, str) and created:
        try:
            return int(datetime.fromisoformat(created).timestamp() * 1000)
        except (ValueError, OverflowError):
            return 0
    return 0


def _cpp_counts(directory: Path) -> tuple[int, int]:
    """File count and byte total from cpp/index.json (0, 0 when absent)."""

    try:
        payload = json.loads(
            (directory / "cpp" / "index.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return 0, 0
    if not isinstance(payload, dict) or not isinstance(payload.get("files"), list):
        return 0, 0
    files = payload["files"]
    declared = payload.get("total_bytes")
    if isinstance(declared, (int, float)) and not isinstance(declared, bool):
        return len(files), int(declared)
    total = 0
    for item in files:
        size = as_number((item or {}).get("size")) if isinstance(item, dict) else None
        if size is not None:
            total += int(size)
    return len(files), total


def _count_mlir(directory: Path, depth: int = 0) -> int:
    if depth > 4:
        return 0
    try:
        entries = list(directory.iterdir())
    except OSError:
        return 0
    total = 0
    for entry in entries:
        try:
            if entry.is_dir():
                if depth == 0 and entry.name == "cpp":
                    continue
                total += _count_mlir(entry, depth + 1)
            elif entry.suffix == ".mlir":
                total += 1
        except OSError:
            continue
    return total


def _log_stat(directory: Path) -> tuple[int, int | None]:
    try:
        stat = (directory / "execution.log").stat()
    except OSError:
        return 0, None
    return int(stat.st_size), int(stat.st_mtime * 1000)


def _read_tail(path: Path, limit: int) -> str:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - limit))
            data = handle.read(limit)
    except OSError:
        return ""
    return data.decode("utf-8", "replace")


def summarize(task: dict[str, Any], settings: Settings) -> dict[str, Any]:
    """List-view summary; metric algorithms follow the legacy Node middleware."""

    result = result_of(task)
    rows = rows_of(result)
    directory = task_directory(settings, task)
    source = result or {}
    mt = source.get("mt") if isinstance(source.get("mt"), dict) else {}
    backend = source.get("backend") if isinstance(source.get("backend"), dict) else {}
    yosys = backend.get("yosys") if isinstance(backend.get("yosys"), dict) else {}
    yosys_stat = yosys.get("stat") if isinstance(yosys.get("stat"), dict) else {}
    vivado = backend.get("vivado") if isinstance(backend.get("vivado"), dict) else {}
    utilization = (
        vivado.get("utilization") if isinstance(vivado.get("utilization"), dict) else {}
    )
    match_n = sum(
        1
        for row in rows
        if isinstance(row, dict) and row.get("common_metrics_match")
    )
    cpp_files, cpp_bytes = _cpp_counts(directory)
    item: dict[str, Any] = {
        "name": str(task.get("id") or ""),
        "mtime": _mtime(directory, task),
        "ts": task_ts(task),
        "fileCount": _count_mlir(directory),
        "hasResult": result is not None,
        "pipeline": pipeline_of(result, task),
        "baseline": baseline_of(result, task),
        "sha8": _sha8(task),
        "status": source.get("status") or task.get("status") or None,
        "stage": source.get("stage") or task.get("stage") or None,
        "error": source.get("error") or task.get("error") or None,
        "branch": source.get("branch") or task.get("branch") or None,
        "sha": source.get("sha") or task.get("sha") or None,
        "author": source.get("author") or task.get("author") or None,
        "commitUrl": source.get("commit_url") or task.get("commit_url") or None,
        "gmCps": geomean(positive_numbers(rows, "cycles_per_s")),
        "gmVerilator": geomean(positive_numbers(rows, "verilator_cycles_per_s")),
        "gmPV": geomean(positive_numbers(rows, "pycircuit_to_verilator_ratio")),
        "matchN": match_n,
        "rowN": len(rows),
        "totalSeconds": _first_number(
            source.get("total_seconds"), task.get("total_seconds")
        ),
        "compileSeconds": _first_number(
            source.get("compile_seconds"), task.get("compile_seconds")
        ),
        "matrixSeconds": _first_number(
            source.get("matrix_seconds"), task.get("matrix_seconds")
        ),
        "areaTop": source.get("area_top")
        if isinstance(source.get("area_top"), str)
        else None,
        "params": params_of(result, task),
        "bestSpeedup": as_number(mt.get("best_speedup")),
        "bestThreads": _as_int(mt.get("best_threads")),
        "vivadoLut": _as_int(utilization.get("lut")),
        "cells": _as_int(yosys_stat.get("num_cells")),
        "group": _submission_group(task),
        "cppFiles": cpp_files,
        "cppBytes": cpp_bytes,
    }
    if result is None:
        size, mtime = _log_stat(directory)
        item["logSize"] = size
        item["logMtime"] = mtime
    return item


def default_baseline(repo: Repo) -> str:
    """Configured baseline, else the first enabled registry row, else davinci."""

    configured = os.environ.get("AUTO_PERF_DEFAULT_BASELINE", "").strip()
    if not configured:
        configured = os.environ.get("AUTO_PERF_BASELINE", "").strip()
    if configured:
        return configured
    stored = repo.get_setting("baselines:default")
    if stored:
        return stored
    for item in repo.list_baselines():
        if item.get("enabled"):
            return str(item["id"])
    return "davinci"


def _clean(value: str | None) -> str | None:
    text = (value or "").strip()
    return text or None


@router.get("/tasks")
def list_tasks(
    request: Request,
    baseline: str | None = None,
    status: str | None = None,
    branch: str | None = None,
    pipeline: str | None = None,
    limit: str | None = None,
    before: str | None = None,
):
    repo: Repo = request.app.state.repo
    settings: Settings = request.app.state.settings

    try:
        page_size = int(limit) if limit not in (None, "") else _DEFAULT_LIMIT
    except ValueError:
        return error(400, "bad_request", "limit must be an integer")
    page_size = max(1, min(page_size, _MAX_LIMIT))

    cursor: int | None = None
    if before not in (None, ""):
        try:
            cursor = int(before)
        except ValueError:
            return error(400, "bad_request", "before must be an integer")

    selected = _clean(baseline)
    items, next_cursor = repo.list_tasks(
        baseline=selected,
        status=_clean(status),
        branch=_clean(branch),
        pipeline=_clean(pipeline),
        limit=page_size,
        before_seq=cursor,
    )
    return {
        "root": str(settings.tasks_dir),
        "tasks": [summarize(task, settings) for task in items],
        "nextCursor": next_cursor,
        "defaultBaseline": selected or default_baseline(repo),
    }


@router.get("/tasks/{task_id}")
def get_task(task_id: str, request: Request):
    invalid = task_id_error(task_id)
    if invalid is not None:
        return invalid
    repo: Repo = request.app.state.repo
    settings: Settings = request.app.state.settings
    task = repo.get_task(task_id)
    if task is None:
        return error(404, "not_found", "unknown task")

    result = result_of(task)
    rows = rows_with_consistency(rows_of(result))
    if result is not None:
        result = {**result, "rows": rows}
    directory = task_directory(settings, task)
    summary = summarize(task, settings)
    log_size, log_mtime = _log_stat(directory)

    log_tail = result.get("log_tail") if result else None
    if not isinstance(log_tail, str) or not log_tail:
        log_tail = _read_tail(directory / "execution.log", 4096)

    try:
        entries = sorted(
            entry.name
            for entry in directory.iterdir()
            if entry.name != "pass_ir"
        )
    except OSError:
        entries = []

    return {
        "name": task_id,
        "ts": task_ts(task),
        "result": result,
        "summary": summary if result is not None else None,
        "rows": rows,
        "logTail": log_tail,
        "logSize": log_size,
        "logMtime": log_mtime,
        "params": params_of(result, task),
        "baseline": summary["baseline"],
        "pipeline": summary["pipeline"],
        "fileCount": summary["fileCount"],
        "cppFiles": summary["cppFiles"],
        "cppBytes": summary["cppBytes"],
        "entries": entries,
        "artifacts": repo.list_artifacts(task_id),
    }


def _normalized_case(case: dict[str, Any]) -> dict[str, Any]:
    match = case.get("match")
    return {
        "id": case.get("case_id") or "",
        "group": case.get("grp") or "",
        "label": case.get("label") or "",
        "status": case.get("status") or "",
        "match": None if match is None else bool(match),
        "error": case.get("error") or "",
        "error_detail": case.get("error_detail") or "",
        "params": case.get("params") or {},
        "backends": case.get("backends") or {},
        "metrics": case.get("metrics") or [],
    }


def _case_row(case: dict[str, Any]) -> dict[str, Any]:
    """Project one normalized case onto the legacy ResultRow shape."""

    backends = case.get("backends") or {}
    cpp = backends.get("cpp") or {}
    rtl = backends.get("verilator") or {}
    chisel = backends.get("verilator_chisel") or {}
    extra = cpp.get("extra") if isinstance(cpp.get("extra"), dict) else {}
    record_count = extra.get("record_count")
    if record_count is None:
        record_count = extra.get("instructions")
    cpp_cps = as_number(cpp.get("cycles_per_s"))
    rtl_cps = as_number(rtl.get("cycles_per_s"))
    ratio = cpp_cps / rtl_cps if cpp_cps and rtl_cps else None
    row = {
        "variant": case.get("label") or case.get("id") or "",
        "trace_name": case.get("id") or "",
        "record_count": record_count if isinstance(record_count, int) else 0,
        "simulated_cycles": cpp.get("cycles"),
        "verilator_simulated_cycles": rtl.get("cycles"),
        "sim_wall_time_s": cpp.get("seconds"),
        "cycles_per_s": cpp.get("cycles_per_s"),
        "verilator_cycles_per_s": rtl.get("cycles_per_s"),
        "verilator_sim_wall_time_s": rtl.get("seconds"),
        "verilator_chisel_simulated_cycles": chisel.get("cycles"),
        "verilator_chisel_cycles_per_s": chisel.get("cycles_per_s"),
        "verilator_chisel_error": chisel.get("error") or "",
        "pycircuit_to_verilator_ratio": ratio,
        "common_metrics_match": case.get("match") is True,
        "error": case.get("error") or "",
        "verilator_error": (rtl or {}).get("error") or "",
    }
    row["consistency"] = classify(row)
    return row


@router.get("/tasks/{task_id}/cases")
def get_cases(task_id: str, request: Request):
    invalid = task_id_error(task_id)
    if invalid is not None:
        return invalid
    repo: Repo = request.app.state.repo
    task = repo.get_task(task_id)
    if task is None:
        return error(404, "not_found", "unknown task")

    result = result_of(task)
    cases = [_normalized_case(case) for case in repo.list_cases(task_id)]
    return {
        "task": task_id,
        "pipeline": pipeline_of(result, task),
        "baseline": baseline_of(result, task),
        "cases": cases,
        "rows": [_case_row(case) for case in cases],
    }
