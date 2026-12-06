"""Per-branch best ranking, P/V record curve, and task counts."""

from __future__ import annotations

from datetime import datetime, timezone
import math
from pathlib import PurePosixPath
from typing import Any

from fastapi import APIRouter, Request

from ..store.repo import Repo
from .tasks import (
    as_number,
    baseline_of,
    default_baseline,
    geomean,
    pipeline_of,
    positive_numbers,
    result_of,
    rows_of,
    task_ts,
)

router = APIRouter()

_FINISHED = {"pass", "partial", "fail", "timeout"}


def _mean(rows: list[Any], key: str, skip: str | None = None) -> float | None:
    """Arithmetic mean of numeric row fields, skipping rows with a truthy skip key."""

    values: list[float] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if skip and row.get(skip):
            continue
        number = as_number(row.get(key))
        if number is not None:
            values.append(number)
    return sum(values) / len(values) if values else None


def _baseline(request: Request, asked: str | None) -> str:
    selected = (asked or "").strip()
    if selected:
        return selected
    return default_baseline(request.app.state.repo)


@router.get("/stats/best")
def best(request: Request, baseline: str | None = None) -> dict[str, Any]:
    """Newest perf task per branch head SHA, ranked by mean P/V ratio desc."""

    repo: Repo = request.app.state.repo
    selected = _baseline(request, baseline)
    entries: list[dict[str, Any]] = []

    for ref in repo.list_refs():
        branch = str(ref.get("branch") or "")
        sha = str(ref.get("sha") or "")
        hit = _pick_perf(repo, branch, sha, selected)
        if hit is None:
            entries.append({"branch": branch, "sha": sha, "tested": False})
            continue
        task, result = hit
        rows = rows_of(result)
        local_dir = str(result.get("local_log_dir") or "").rstrip("/")
        task_dir = PurePosixPath(local_dir).name if local_dir else ""
        entries.append(
            {
                "branch": branch,
                "sha": sha,
                "tested": True,
                "status": task.get("status"),
                "finishedAt": task.get("finished_at"),
                "startedAt": task.get("started_at"),
                "pycircuit": _mean(rows, "cycles_per_s", "error"),
                "verilator": _mean(
                    rows, "verilator_cycles_per_s", "verilator_error"
                ),
                "ratio": _mean(rows, "pycircuit_to_verilator_ratio"),
                "matchN": sum(
                    1
                    for row in rows
                    if isinstance(row, dict)
                    and row.get("common_metrics_match") is True
                ),
                "rowN": len(rows),
                "mismatch": any(
                    isinstance(row, dict)
                    and row.get("common_metrics_match") is False
                    for row in rows
                ),
                "totalSeconds": as_number(result.get("total_seconds")),
                "taskDir": task_dir or None,
            }
        )

    entries.sort(key=_rank)
    return {
        "available": True,
        "baseline": selected,
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total": len(entries),
        "tested": sum(1 for entry in entries if entry["tested"]),
        "entries": entries,
    }


def _pick_perf(
    repo: Repo, branch: str, sha: str, baseline: str
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    tasks, _ = repo.list_tasks(branch=branch, limit=200)
    for task in tasks:
        if str(task.get("sha") or "") != sha:
            continue
        if task.get("status") not in _FINISHED:
            continue
        result = result_of(task)
        if result is None:
            continue
        if pipeline_of(result, task) != "perf":
            continue
        if baseline_of(result, task) != baseline:
            continue
        return task, result
    return None


def _rank(entry: dict[str, Any]) -> tuple[int, float, str]:
    branch = str(entry.get("branch") or "")
    if not entry.get("tested"):
        return (2, 0.0, branch)
    ratio = entry.get("ratio")
    if ratio is None:
        return (1, 0.0, branch)
    return (0, -float(ratio), branch)


@router.get("/stats/pv")
def pv_curve(request: Request, baseline: str | None = None) -> dict[str, Any]:
    """Step curve of record-high mean P/V over fully passing perf tasks."""

    repo: Repo = request.app.state.repo
    selected = _baseline(request, baseline)
    tasks, _ = repo.list_tasks(
        baseline=selected, status="pass", limit=10000
    )
    rows: list[dict[str, Any]] = []
    for task in tasks:
        result = result_of(task)
        if result is None or pipeline_of(result, task) != "perf":
            continue
        pv = geomean(positive_numbers(rows_of(result), "pycircuit_to_verilator_ratio"))
        ts = task_ts(task)
        if pv is None or ts is None:
            continue
        rows.append(
            {
                "ts": ts,
                "pv": pv,
                "branch": str(result.get("branch") or task.get("branch") or ""),
                "sha": str(result.get("sha") or task.get("sha") or ""),
                "task": str(task.get("id") or ""),
            }
        )
    rows.sort(key=lambda item: item["ts"])

    points: list[dict[str, Any]] = []
    best = -math.inf
    for row in rows:
        if row["pv"] <= best:
            continue
        best = row["pv"]
        points.append(row)
    return {"total": len(rows), "points": points, "baseline": selected}


@router.get("/stats/count")
def stats_count(request: Request, baseline: str | None = None) -> dict[str, Any]:
    repo: Repo = request.app.state.repo
    selected = (baseline or "").strip() or None
    counts = repo.status_counts(selected)
    return {
        "counts": counts,
        "total": sum(counts.values()),
        "baseline": selected,
    }
