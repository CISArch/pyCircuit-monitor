"""Generated C++ snapshot and diff endpoints.

Snapshots come from the artifact registry; the cpp/index.json fallback keeps
legacy task directories readable before they are imported.
"""

from __future__ import annotations

from collections import OrderedDict
import gzip
import json
from pathlib import Path
import re
import threading
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from ..settings import Settings
from ..store.repo import Repo
from . import diff as line_diff

router = APIRouter()

MAX_TEXT = 8 * 1024 * 1024
STORED_MAX = 32 * 1024 * 1024
FULL_MAX = 300_000
_BASELINE_SUFFIX = re.compile(r"--([A-Za-z0-9_.-]+)$")
_DIFF_CACHE_MAX = 2
_STAT_CACHE_MAX = 5000
_CACHE_LOCK = threading.Lock()
_DIFF_CACHE: OrderedDict[tuple[str, str, str], dict[str, Any]] = OrderedDict()
_STAT_CACHE: OrderedDict[tuple[str, str, str], dict[str, int]] = OrderedDict()


class _Escape(Exception):
    """A requested path resolved outside the task root."""


class _StoredError(Exception):
    """A stored snapshot file cannot be read."""


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": message, "code": code}, status_code=status)


def _task_dir(settings: Settings, repo: Repo, task: str) -> Path:
    root = settings.tasks_dir
    record = repo.get_task(task)
    name = str((record or {}).get("task_dir") or task)
    if name != Path(name).name or Path(name).is_absolute():
        raise _Escape
    target = (root / name).resolve()
    if target == root or root not in target.parents:
        raise _Escape
    return target


def _task_exists(repo: Repo, task: str, directory: Path) -> bool:
    return repo.get_task(task) is not None or directory.is_dir()


def _index_from_artifacts(rows: list[dict[str, Any]]) -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    module = ""
    total = 0
    for row in rows:
        path = str(row.get("rel_path") or "")
        if not path:
            continue
        size = int(row.get("bytes") or 0)
        files.append({"path": path, "size": size, "sha1": str(row.get("sha1") or "")})
        total += size
        if not module:
            module = str((row.get("meta") or {}).get("module") or "")
    return {
        "module": module or None,
        "generated_at": None,
        "baseline": None,
        "total_bytes": total,
        "files": files,
    }


def _parse_index(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("files"), list):
        return None
    files: list[dict[str, Any]] = []
    for item in raw["files"]:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        if not isinstance(path, str) or not path:
            continue
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        files.append({"path": path, "size": size, "sha1": str(item.get("sha1") or "")})
    try:
        total = int(raw.get("total_bytes") or 0)
    except (TypeError, ValueError):
        total = 0
    module = raw.get("module")
    baseline = raw.get("baseline")
    generated_at = raw.get("generated_at")
    return {
        "module": module if isinstance(module, str) and module else None,
        "generated_at": generated_at if isinstance(generated_at, str) else None,
        "baseline": baseline if isinstance(baseline, str) and baseline else None,
        "total_bytes": total or sum(item["size"] for item in files),
        "files": files,
    }


def _snapshot_index(repo: Repo, task: str, directory: Path) -> dict[str, Any] | None:
    rows = repo.list_artifacts(task, "cpp")
    if rows:
        return _index_from_artifacts(rows)
    path = directory / "cpp" / "index.json"
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _parse_index(raw)


def _baseline_of(
    repo: Repo, task: str, directory: Path, index: dict[str, Any] | None
) -> str:
    row = repo.get_task(task)
    if row and row.get("baseline"):
        return str(row["baseline"])
    if index and index.get("baseline"):
        return str(index["baseline"])
    try:
        raw = json.loads((directory / "result.json").read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("baseline"), str) and raw["baseline"]:
            return raw["baseline"]
    except (OSError, ValueError):
        pass
    match = _BASELINE_SUFFIX.search(task)
    return match.group(1) if match else "davinci"


def _status_of(
    base_entry: dict[str, Any] | None, target_entry: dict[str, Any] | None
) -> str:
    if base_entry is None:
        return "added"
    if target_entry is None:
        return "removed"
    if base_entry["sha1"] and base_entry["sha1"] == target_entry["sha1"]:
        return "same"
    return "changed"


def _side(task: str, baseline: str, index: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "task": task,
        "baseline": baseline,
        "available": index is not None,
        "files": len(index["files"]) if index else 0,
        "bytes": index["total_bytes"] if index else 0,
    }


def _read_stored_source(
    directory: Path, entry: dict[str, Any]
) -> tuple[str, bool]:
    files_dir = (directory / "cpp" / "files").resolve()
    plain = (files_dir / entry["path"]).resolve()
    gz = (files_dir / (entry["path"] + ".gz")).resolve()
    for candidate in (plain, gz):
        if candidate != files_dir and files_dir not in candidate.parents:
            raise _StoredError("invalid path")
    legacy = not plain.is_file()
    if legacy:
        if not gz.is_file():
            raise _StoredError("stored file missing")
        if gz.stat().st_size > STORED_MAX:
            raise _StoredError("stored file too large")
    elif plain.stat().st_size > STORED_MAX:
        raise _StoredError("stored file too large")
    if entry["size"] > MAX_TEXT:
        raise _StoredError("file too large to diff")
    if legacy:
        with gzip.open(gz, "rb") as handle:
            data = handle.read(MAX_TEXT + 1)
    else:
        data = plain.read_bytes()
    truncated = len(data) > MAX_TEXT
    return data[:MAX_TEXT].decode("utf-8", errors="replace"), truncated


def _compute_diff(
    base_dir: Path,
    base_entry: dict[str, Any] | None,
    target_dir: Path,
    target_entry: dict[str, Any] | None,
) -> tuple[dict[str, Any], bool]:
    left_text, left_truncated = (
        _read_stored_source(base_dir, base_entry) if base_entry else ("", False)
    )
    right_text, right_truncated = (
        _read_stored_source(target_dir, target_entry) if target_entry else ("", False)
    )
    left_lines, left_capped = line_diff.split_source_lines(left_text)
    right_lines, right_capped = line_diff.split_source_lines(right_text)
    result = line_diff.diff_lines(left_lines, right_lines, FULL_MAX)
    truncated = (
        left_truncated
        or right_truncated
        or left_capped
        or right_capped
        or result["truncated"]
    )
    return result, truncated


def _diff_entry(
    base_dir: Path,
    target_dir: Path,
    path: str,
    base_entry: dict[str, Any] | None,
    target_entry: dict[str, Any] | None,
) -> dict[str, Any]:
    key = (str(base_dir), str(target_dir), path)
    with _CACHE_LOCK:
        hit = _DIFF_CACHE.get(key)
        if hit is not None:
            _DIFF_CACHE.move_to_end(key)
            return hit
    result, truncated = _compute_diff(base_dir, base_entry, target_dir, target_entry)
    flat, hunk_start = line_diff.flatten_hunks(result)
    entry = {
        "additions": result["additions"],
        "deletions": result["deletions"],
        "truncated": truncated,
        "hunks": result["hunks"],
        "flat": flat,
        "hunk_start": hunk_start,
    }
    with _CACHE_LOCK:
        _DIFF_CACHE[key] = entry
        while len(_DIFF_CACHE) > _DIFF_CACHE_MAX:
            _DIFF_CACHE.popitem(last=False)
    return entry


def _cached_stat(
    base_dir: Path,
    target_dir: Path,
    path: str,
    base_entry: dict[str, Any] | None,
    target_entry: dict[str, Any] | None,
) -> dict[str, int]:
    key = (str(base_dir), str(target_dir), path)
    with _CACHE_LOCK:
        hit = _STAT_CACHE.get(key)
        if hit is not None:
            _STAT_CACHE.move_to_end(key)
            return hit
    left_text, _ = _read_stored_source(base_dir, base_entry) if base_entry else ("", False)
    right_text, _ = _read_stored_source(target_dir, target_entry) if target_entry else ("", False)
    left_lines, _ = line_diff.split_source_lines(left_text)
    right_lines, _ = line_diff.split_source_lines(right_text)
    result = line_diff.diff_lines(left_lines, right_lines, 1)
    stats = {"additions": result["additions"], "deletions": result["deletions"]}
    with _CACHE_LOCK:
        _STAT_CACHE[key] = stats
        while len(_STAT_CACHE) > _STAT_CACHE_MAX:
            _STAT_CACHE.popitem(last=False)
    return stats


def _stored_error(exc: _StoredError) -> JSONResponse:
    message = str(exc)
    if "too large" in message:
        return _error(413, "too_large", message)
    if "missing" in message:
        return _error(404, "file_missing", message)
    if "invalid" in message:
        return _error(403, "forbidden", message)
    return _error(400, "bad_request", message)


@router.get("/cpp/files")
def cpp_files(request: Request, task: str = "") -> Any:
    settings: Settings = request.app.state.settings
    repo: Repo = request.app.state.repo
    if not task:
        return _error(404, "unknown_task", "unknown task")
    try:
        directory = _task_dir(settings, repo, task)
    except _Escape:
        return _error(403, "forbidden", "path escapes task root")
    if not _task_exists(repo, task, directory):
        return _error(404, "unknown_task", "unknown task")
    index = _snapshot_index(repo, task, directory)
    body: dict[str, Any] = {"available": index is not None, "task": task}
    if index is not None:
        if index["module"]:
            body["module"] = index["module"]
        if index["generated_at"]:
            body["generatedAt"] = index["generated_at"]
        body["totalBytes"] = index["total_bytes"]
        body["files"] = index["files"]
    else:
        body["totalBytes"] = 0
        body["files"] = []
    return body


@router.get("/cpp/diff")
def cpp_diff(
    request: Request,
    base: str = "",
    target: str = "",
    path: str | None = None,
    offset: int = 0,
    limit: int | None = None,
) -> Any:
    settings: Settings = request.app.state.settings
    repo: Repo = request.app.state.repo
    if not base or not target:
        return _error(404, "unknown_task", "unknown task")
    try:
        base_dir = _task_dir(settings, repo, base)
        target_dir = _task_dir(settings, repo, target)
    except _Escape:
        return _error(403, "forbidden", "path escapes task root")
    if not _task_exists(repo, base, base_dir) or not _task_exists(repo, target, target_dir):
        return _error(404, "unknown_task", "unknown task")
    if limit is not None and limit > 0:
        limit = min(line_diff.PAGE_MAX, limit)
    else:
        limit = line_diff.PAGE_DEFAULT
    offset = max(0, offset)
    base_index = _snapshot_index(repo, base, base_dir)
    target_index = _snapshot_index(repo, target, target_dir)
    base_baseline = _baseline_of(repo, base, base_dir, base_index)
    target_baseline = _baseline_of(repo, target, target_dir, target_index)
    if base_baseline != target_baseline:
        return _error(
            409,
            "baseline_mismatch",
            "跨 baseline 不可比较：" + base_baseline + " vs " + target_baseline,
        )
    base_files = {item["path"]: item for item in (base_index or {"files": []})["files"]}
    target_files = {item["path"]: item for item in (target_index or {"files": []})["files"]}

    if not path:
        paths = sorted(set(base_files) | set(target_files))
        summary = {"same": 0, "changed": 0, "added": 0, "removed": 0}
        files: list[dict[str, Any]] = []
        for current in paths:
            base_entry = base_files.get(current)
            target_entry = target_files.get(current)
            status = _status_of(base_entry, target_entry)
            summary[status] += 1
            files.append(
                {
                    "path": current,
                    "status": status,
                    "baseSize": base_entry["size"] if base_entry else 0,
                    "targetSize": target_entry["size"] if target_entry else 0,
                }
            )
        return {
            "base": _side(base, base_baseline, base_index),
            "target": _side(target, target_baseline, target_index),
            "files": files,
            "summary": summary,
        }

    base_entry = base_files.get(path)
    target_entry = target_files.get(path)
    if base_entry is None and target_entry is None:
        return _error(404, "not_in_index", "path not in index")
    status = _status_of(base_entry, target_entry)
    base_size = base_entry["size"] if base_entry else 0
    target_size = target_entry["size"] if target_entry else 0
    if status == "same":
        return {
            "path": path,
            "status": status,
            "baseSize": base_size,
            "targetSize": target_size,
            "additions": 0,
            "deletions": 0,
            "truncated": False,
            "totalLines": 0,
            "offset": 0,
            "limit": limit,
            "nextOffset": 0,
            "hasMore": False,
            "hunks": [],
        }
    try:
        entry = _diff_entry(base_dir, target_dir, path, base_entry, target_entry)
    except _StoredError as exc:
        return _stored_error(exc)
    page = line_diff.paginate(
        entry["flat"], entry["hunk_start"], entry["hunks"], offset, limit
    )
    return {
        "path": path,
        "status": status,
        "baseSize": base_size,
        "targetSize": target_size,
        "additions": entry["additions"],
        "deletions": entry["deletions"],
        "truncated": entry["truncated"],
        "totalLines": page["totalLines"],
        "offset": page["offset"],
        "limit": limit,
        "nextOffset": page["nextOffset"],
        "hasMore": page["hasMore"],
        "hunks": page["hunks"],
    }


@router.get("/cpp/stats")
def cpp_stats(
    request: Request,
    base: str = "",
    target: str = "",
    paths: Annotated[list[str] | None, Query()] = None,
) -> Any:
    settings: Settings = request.app.state.settings
    repo: Repo = request.app.state.repo
    if not base or not target:
        return _error(404, "unknown_task", "unknown task")
    try:
        base_dir = _task_dir(settings, repo, base)
        target_dir = _task_dir(settings, repo, target)
    except _Escape:
        return _error(403, "forbidden", "path escapes task root")
    if not _task_exists(repo, base, base_dir) or not _task_exists(repo, target, target_dir):
        return _error(404, "unknown_task", "unknown task")
    base_index = _snapshot_index(repo, base, base_dir)
    target_index = _snapshot_index(repo, target, target_dir)
    base_baseline = _baseline_of(repo, base, base_dir, base_index)
    target_baseline = _baseline_of(repo, target, target_dir, target_index)
    if base_baseline != target_baseline:
        return _error(
            409,
            "baseline_mismatch",
            "跨 baseline 不可比较：" + base_baseline + " vs " + target_baseline,
        )
    base_files = {item["path"]: item for item in (base_index or {"files": []})["files"]}
    target_files = {item["path"]: item for item in (target_index or {"files": []})["files"]}
    selected = list(dict.fromkeys(paths or []))[:80]
    files: list[dict[str, Any]] = []
    for current in selected:
        base_entry = base_files.get(current)
        target_entry = target_files.get(current)
        if base_entry is None and target_entry is None:
            files.append({"path": current, "error": "not in snapshot"})
            continue
        if (
            base_entry is not None
            and target_entry is not None
            and base_entry["sha1"]
            and base_entry["sha1"] == target_entry["sha1"]
        ):
            files.append(
                {"path": current, "status": "same", "additions": 0, "deletions": 0}
            )
            continue
        try:
            stats = _cached_stat(
                base_dir, target_dir, current, base_entry, target_entry
            )
        except _StoredError as exc:
            files.append({"path": current, "error": str(exc)})
            continue
        files.append({"path": current, **stats})
    return {"files": files}
