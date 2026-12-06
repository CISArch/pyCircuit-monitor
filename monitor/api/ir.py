"""IR dump endpoints: pass_ir .mlir listing, streamed bodies and heads."""

from __future__ import annotations

import codecs
import json
from pathlib import Path
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ..settings import Settings
from ..store.repo import Repo

router = APIRouter()

MAX_BYTES = 128 * 1024 * 1024
MAX_DEPTH = 4
CHUNK = 256 * 1024
_ESCAPE = re.compile(r'["\\\x00-\x1f]')


class _Escape(Exception):
    """A requested path resolved outside the task root."""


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


def _file_path(base: Path, rel: str) -> Path:
    target = (base / rel).resolve()
    if target != base and base not in target.parents:
        raise _Escape
    return target


def _find_mlir(directory: Path, base: str, out: list[str], depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        return
    try:
        entries = sorted(directory.iterdir())
    except OSError:
        return
    for entry in entries:
        rel = base + "/" + entry.name if base else entry.name
        try:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if depth == 0 and entry.name == "cpp":
                    continue
                _find_mlir(entry, rel, out, depth + 1)
            elif entry.name.endswith(".mlir"):
                out.append(rel)
        except OSError:
            continue


def _escape(text: str) -> str:
    return _ESCAPE.sub(lambda match: json.dumps(match.group(0))[1:-1], text)


def _stream_body(path: Path, rel: str):
    def chunks():
        yield b'{"path":' + json.dumps(rel, ensure_ascii=False).encode("utf-8") + b',"text":"'
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        with path.open("rb") as handle:
            while True:
                data = handle.read(CHUNK)
                if not data:
                    break
                chunk = decoder.decode(data)
                if chunk:
                    yield _escape(chunk).encode("utf-8")
            tail = decoder.decode(b"", True)
            if tail:
                yield _escape(tail).encode("utf-8")
        yield b'"}'

    return StreamingResponse(chunks(), media_type="application/json")


def _resolve(request: Request, task: str, rel: str) -> tuple[Path, Path] | JSONResponse:
    settings: Settings = request.app.state.settings
    repo: Repo = request.app.state.repo
    if not task:
        return _error(404, "unknown_task", "unknown task")
    try:
        base = _task_dir(settings, repo, task)
        full = _file_path(base, rel)
    except _Escape:
        return _error(403, "forbidden", "path escapes task root")
    return base, full


@router.get("/ir/files")
def ir_files(request: Request, task: str = "") -> object:
    settings: Settings = request.app.state.settings
    repo: Repo = request.app.state.repo
    if not task:
        return _error(404, "unknown_task", "unknown task")
    try:
        directory = _task_dir(settings, repo, task)
    except _Escape:
        return _error(403, "forbidden", "path escapes task root")
    if not directory.is_dir():
        return _error(404, "unknown_task", "unknown task")
    files: list[str] = []
    _find_mlir(directory, "", files)
    return {"files": files}


@router.get("/ir/file")
def ir_file(request: Request, task: str = "", path: str = "") -> object:
    resolved = _resolve(request, task, path)
    if isinstance(resolved, JSONResponse):
        return resolved
    _, full = resolved
    if not full.name.endswith(".mlir"):
        return _error(400, "not_mlir", "only .mlir files")
    try:
        size = full.stat().st_size
    except OSError:
        return _error(404, "unknown_file", "unknown file")
    if not full.is_file():
        return _error(404, "unknown_file", "unknown file")
    if size > MAX_BYTES:
        return _error(413, "too_large", "file exceeds 128MB")
    return _stream_body(full, path)


@router.get("/ir/file/head")
def ir_file_head(
    request: Request, task: str = "", path: str = "", n: int = 1200
) -> object:
    resolved = _resolve(request, task, path)
    if isinstance(resolved, JSONResponse):
        return resolved
    _, full = resolved
    if not full.name.endswith(".mlir"):
        return _error(400, "not_mlir", "only .mlir files")
    if not full.is_file():
        return _error(404, "unknown_file", "unknown file")
    size = min(max(n or 1200, 1), 4096)
    try:
        with full.open("rb") as handle:
            data = handle.read(size)
    except OSError:
        return _error(404, "unknown_file", "unknown file")
    return {"path": path, "text": data.decode("utf-8", errors="replace")}
