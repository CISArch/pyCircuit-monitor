"""Bundle uploads: accept a packaged pyCircuit tree for submission.

An upload lands under MONITOR_UPLOAD_DIR/<id>/tree and stays until its TTL
expires; tasks reference it by upload_id and the executor copies the tree like
any other local source.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import shutil
import tarfile
import uuid
import zipfile
from typing import Any

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.responses import JSONResponse

from ..settings import Settings
from ..store.repo import Repo

router = APIRouter()

_CHUNK = 1024 * 1024
_MAX_FILES = 200_000
_ARCHIVES = {".zip": "zip", ".tar": "tar", ".tar.gz": "tar", ".tgz": "tar"}


class UploadError(ValueError):
    """Rejected archive; the message is safe to return to the client."""


class TooLarge(UploadError):
    """Archive exceeds the configured size budget."""


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": message, "code": code}, status_code=status)


def _archive_kind(name: str) -> str | None:
    lowered = name.lower()
    for suffix, kind in _ARCHIVES.items():
        if lowered.endswith(suffix):
            return kind
    return None


def _safe_member(name: str) -> bool:
    text = name.replace("\\", "/")
    if text.startswith("/"):
        return False
    parts = [part for part in text.split("/") if part not in ("", ".")]
    return bool(parts) and ".." not in parts


def _extract_zip(archive: Path, dest: Path, max_bytes: int) -> int:
    total = 0
    count = 0
    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            name = info.filename
            if not _safe_member(name):
                raise UploadError("unsafe path in archive: " + name)
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise UploadError("symlinks are not allowed: " + name)
            if info.is_dir():
                continue
            total += int(info.file_size)
            count += 1
            if total > max_bytes:
                raise UploadError("archive expands beyond the size limit")
            if count > _MAX_FILES:
                raise UploadError("archive contains too many files")
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(info) as source, target.open("wb") as out:
                shutil.copyfileobj(source, out)
    return count


def _extract_tar(archive: Path, dest: Path, max_bytes: int) -> int:
    total = 0
    count = 0
    with tarfile.open(archive) as bundle:
        for member in bundle:
            name = member.name
            if member.issym() or member.islnk():
                raise UploadError("links are not allowed: " + name)
            if not (member.isfile() or member.isdir()):
                raise UploadError("unsupported entry: " + name)
            if not _safe_member(name):
                raise UploadError("unsafe path in archive: " + name)
            if member.isdir():
                continue
            total += int(member.size)
            count += 1
            if total > max_bytes:
                raise UploadError("archive expands beyond the size limit")
            if count > _MAX_FILES:
                raise UploadError("archive contains too many files")
            source = bundle.extractfile(member)
            if source is None:
                raise UploadError("unreadable entry: " + name)
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with source, target.open("wb") as out:
                shutil.copyfileobj(source, out)
    return count


def _normalize_root(raw: Path) -> Path:
    entries = [item for item in raw.iterdir() if item.name != "__MACOSX"]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return raw


def cleanup_uploads(
    settings: Settings, repo: Repo, *, keep: str | None = None
) -> int:
    """Drop uploads past their TTL unless a queued task still needs them."""

    if settings.upload_dir is None or not settings.upload_dir.is_dir():
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(hours=settings.upload_ttl_hours)
    removed = 0
    for entry in settings.upload_dir.iterdir():
        if not entry.is_dir():
            continue
        if keep is not None and entry.name == keep:
            continue
        if repo.upload_in_use(entry.name):
            continue
        record = repo.get_upload(entry.name)
        created: datetime | None = None
        if record is not None:
            try:
                created = datetime.fromisoformat(str(record["created_at"]))
            except ValueError:
                created = None
        if created is None:
            created = datetime.fromtimestamp(entry.stat().st_mtime, timezone.utc)
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        if created < cutoff:
            shutil.rmtree(entry, ignore_errors=True)
            repo.delete_upload(entry.name)
            removed += 1
    return removed


@router.post("/uploads", status_code=201)
async def create_upload(request: Request, file: UploadFile = File(...)) -> Any:
    settings: Settings = request.app.state.settings
    repo: Repo = request.app.state.repo
    if settings.upload_dir is None:
        return _error(503, "uploads_disabled", "upload directory is not configured")

    name = Path(file.filename or "upload").name
    kind = _archive_kind(name)
    if kind is None:
        return _error(
            400,
            "unsupported_archive",
            "archive must be .zip / .tar / .tar.gz / .tgz",
        )

    limit = max(1, settings.upload_max_mb) * 1024 * 1024
    upload_id = uuid.uuid4().hex[:12]
    work = settings.upload_dir / upload_id
    work.mkdir(parents=True, exist_ok=False)
    archive = work / "archive"
    digest = hashlib.sha256()
    size = 0
    try:
        with archive.open("wb") as out:
            while True:
                chunk = await file.read(_CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise TooLarge(
                        "archive exceeds " + str(settings.upload_max_mb) + " MB"
                    )
                digest.update(chunk)
                out.write(chunk)
        if size == 0:
            raise UploadError("empty archive")

        raw = work / "raw"
        raw.mkdir()
        if kind == "zip":
            count = _extract_zip(archive, raw, limit * 4)
        else:
            count = _extract_tar(archive, raw, limit * 4)

        root = _normalize_root(raw)
        if not (root / "compiler" / "frontend").is_dir():
            raise UploadError(
                "not a pyCircuit tree: compiler/frontend is missing"
            )

        tree = work / "tree"
        if root == raw:
            raw.rename(tree)
        else:
            root.rename(tree)
            shutil.rmtree(raw, ignore_errors=True)
        archive.unlink(missing_ok=True)

        rel = str(tree.relative_to(settings.upload_dir))
        repo.add_upload(
            upload_id,
            name,
            rel,
            size=size,
            sha256=digest.hexdigest(),
            file_count=count,
        )
        cleanup_uploads(settings, repo, keep=upload_id)
        return {
            "upload_id": upload_id,
            "name": name,
            "size": size,
            "sha256": digest.hexdigest(),
            "file_count": count,
            "tree": True,
        }
    except TooLarge as exc:
        shutil.rmtree(work, ignore_errors=True)
        return _error(413, "too_large", str(exc))
    except UploadError as exc:
        shutil.rmtree(work, ignore_errors=True)
        return _error(422, "invalid_archive", str(exc))
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise


@router.get("/uploads/{upload_id}")
def get_upload(request: Request, upload_id: str) -> Any:
    repo: Repo = request.app.state.repo
    record = repo.get_upload(upload_id)
    if record is None:
        return _error(404, "unknown_upload", "unknown upload: " + upload_id)
    return record


@router.delete("/uploads/{upload_id}")
def delete_upload(request: Request, upload_id: str) -> Any:
    settings: Settings = request.app.state.settings
    repo: Repo = request.app.state.repo
    record = repo.get_upload(upload_id)
    if record is None:
        return _error(404, "unknown_upload", "unknown upload: " + upload_id)
    if repo.upload_in_use(upload_id):
        return _error(409, "upload_in_use", "a queued task is using this upload")
    if settings.upload_dir is not None:
        shutil.rmtree(settings.upload_dir / upload_id, ignore_errors=True)
    repo.delete_upload(upload_id)
    return {"ok": True}
