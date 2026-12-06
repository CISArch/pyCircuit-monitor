"""Execution-log reader with byte-range and line-page modes."""

from __future__ import annotations

import math
from pathlib import Path

from fastapi import APIRouter, Query, Request

from ..settings import Settings
from .tasks import error, task_directory, task_id_error

router = APIRouter()

_LOG_SUFFIXES = (".log", ".txt", ".json", ".jsonl", ".csv", ".rpt")
_TAIL_CAP = 8 * 1024 * 1024
_MAX_BYTES = 8 * 1024 * 1024
_DEFAULT_BYTES = 64 * 1024


def _int_param(raw: str | None, default: int) -> int:
    if raw in (None, ""):
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@router.get("/tasks/{task_id}/log")
def read_log(
    task_id: str,
    request: Request,
    file_path: str = Query("execution.log", alias="path"),
    page: str | None = None,
    lines: str | None = None,
    offset: str | None = None,
    limit: str | None = None,
):
    invalid = task_id_error(task_id)
    if invalid is not None:
        return invalid
    repo = request.app.state.repo
    settings: Settings = request.app.state.settings
    task = repo.get_task(task_id)
    if task is None:
        return error(404, "not_found", "unknown task")

    relative = Path(file_path)
    if (
        not file_path
        or relative.is_absolute()
        or any(part == ".." for part in relative.parts)
    ):
        return error(403, "forbidden", "path escapes the task directory")
    if relative.suffix.lower() not in _LOG_SUFFIXES:
        return error(
            400, "bad_request", "only .log/.txt/.json/.jsonl/.csv/.rpt files"
        )

    directory = task_directory(settings, task)
    target = (directory / relative).resolve()
    if not target.is_relative_to(directory.resolve()):
        return error(403, "forbidden", "path escapes the task directory")
    try:
        stat = target.stat()
    except OSError:
        return error(404, "not_found", "file not found")
    if not target.is_file():
        return error(404, "not_found", "not a file")

    size = int(stat.st_size)
    shown_path = relative.as_posix()

    if page is None and offset is not None:
        start = max(0, min(_int_param(offset, 0), size))
        count = max(1, min(_int_param(limit, _DEFAULT_BYTES), _MAX_BYTES))
        with target.open("rb") as handle:
            handle.seek(start)
            data = handle.read(count)
        next_offset = start + len(data)
        return {
            "path": shown_path,
            "size": size,
            "offset": start,
            "limit": count,
            "nextOffset": next_offset,
            "eof": next_offset >= size,
            "text": data.decode("utf-8", "replace"),
        }

    with target.open("rb") as handle:
        window = min(_TAIL_CAP, size)
        handle.seek(size - window)
        data = handle.read(window)
    text = data.decode("utf-8", "replace")
    truncated = size > _TAIL_CAP
    if text:
        text_lines = text.split("\n")
        if len(text_lines) > 1 and text_lines[-1] == "":
            text_lines.pop()
    else:
        text_lines = []

    page_size = min(max(_int_param(lines, 100), 20), 500)
    total_pages = max(1, math.ceil(len(text_lines) / page_size))
    if page == "last":
        current = total_pages
    else:
        current = min(max(_int_param(page, 1), 1), total_pages)
    start = (current - 1) * page_size
    return {
        "path": shown_path,
        "size": size,
        "truncated": truncated,
        "totalLines": len(text_lines),
        "totalPages": total_pages,
        "page": current,
        "pageSize": page_size,
        "startLine": start + 1,
        "lines": text_lines[start : start + page_size],
    }
