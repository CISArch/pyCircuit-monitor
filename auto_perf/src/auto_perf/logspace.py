"""Disk budget for the auto_perf task log tree.

Two independent limits are applied once per task start (throttled) and once at
process start:

* age    -- a completed task-* directory whose task started more than
            log_retention_days ago is removed as a whole (pre-existing
            behaviour, now driven by the timestamp in the directory name
            instead of the directory mtime);
* budget -- the whole log_dir tree may not exceed log_max_gb.  When it does,
            the optional per-task pass_ir snapshot directory is removed,
            oldest task first, until the tree fits again.

execution.log and result.json are never touched by the budget pass: they are
what the Feishu cards and the dashboard read, while pass_ir is a
re-generatable debugging artefact and the only bulky one (several GB per task).

The newest task directory is always kept intact so the dashboard can still
show a full pass-by-pass IR snapshot for the most recent run.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import re
import shutil
import threading
import time

from .config import Config

TASK_DIR_PREFIX = "task-"
PASS_IR_DIR = "pass_ir"
BUDGET_NOTE = "log-budget"

_TASK_STAMP = re.compile(r"^task-(\d{8}T\d{6}\d+Z)-")
_STAMP_FORMAT = "%Y%m%dT%H%M%S%fZ"
_MIN_SWEEP_INTERVAL_S = 120.0

LOGGER = logging.getLogger(__name__)

_lock = threading.Lock()
_last_sweep_at = 0.0


def _task_started_at(directory: Path) -> float | None:
    """Return the task start time encoded in a task directory name."""

    match = _TASK_STAMP.match(directory.name)
    if match is None:
        return None
    try:
        stamp = datetime.strptime(match.group(1), _STAMP_FORMAT)
    except ValueError:
        return None
    return stamp.replace(tzinfo=timezone.utc).timestamp()


def _age_reference(directory: Path) -> float | None:
    """Timestamp used for expiry: the task start time, else the mtime.

    Names written by this program embed the task start time; the mtime
    fallback only covers directories created by hand or by older versions.
    """

    started = _task_started_at(directory)
    if started is not None:
        return started
    try:
        return directory.stat().st_mtime
    except OSError:
        return None


def _sort_key(directory: Path) -> tuple[bool, float, str]:
    started = _task_started_at(directory)
    return (started is None, started or 0.0, directory.name)


def _task_dirs(log_dir: Path) -> list[Path]:
    """List task directories, oldest first, without following symlinks."""

    try:
        children = list(log_dir.iterdir())
    except OSError:
        return []
    found = [
        child
        for child in children
        if child.name.startswith(TASK_DIR_PREFIX)
        and child.is_dir()
        and not child.is_symlink()
    ]
    return sorted(found, key=_sort_key)


def tree_bytes(root: Path) -> int:
    """Sum regular-file sizes below root without following symlinks."""

    total = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    total += entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
    return total


def _remove_tree(path: Path) -> bool:
    """Remove one directory tree; never follow or remove a symlink."""

    try:
        if path.is_symlink() or not path.is_dir():
            return False
        shutil.rmtree(path)
        return True
    except OSError:
        # A parallel sweep (one per pipeline) may have deleted the tree first.
        return not path.exists()


def _note_pruned(directory: Path, message: str) -> None:
    """Leave a breadcrumb in the task log so the pruning is discoverable."""

    log_path = directory / "execution.log"
    try:
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write("\n===== " + BUDGET_NOTE + " =====\n" + message + "\n")
    except OSError:
        pass


def cleanup_expired(config: Config) -> tuple[int, list[str]]:
    """Remove task directories that outlived log_retention_days."""

    errors: list[str] = []
    removed = 0
    cutoff = time.time() - config.log_retention_days * 86400
    for directory in _task_dirs(config.log_dir):
        started = _age_reference(directory)
        if started is None or started >= cutoff:
            continue
        if _remove_tree(directory):
            removed += 1
        else:
            errors.append("log cleanup failed: " + directory.name)
    return removed, errors


def enforce_budget(config: Config) -> dict:
    """Trim pass_ir snapshots until the log tree fits log_max_gb."""

    summary = {
        "limit_gb": config.log_max_gb,
        "total_gb": 0.0,
        "freed_gb": 0.0,
        "pruned": 0,
        "errors": [],
    }
    if config.log_max_gb <= 0:
        return summary
    if not config.log_dir.is_dir():
        return summary

    limit = config.log_max_gb * 1024**3
    directories = _task_dirs(config.log_dir)
    if not directories:
        return summary
    sizes = {item: tree_bytes(item) for item in directories}
    total = sum(sizes.values())
    summary["total_gb"] = round(total / 1024**3, 2)
    if total <= limit:
        return summary

    errors = []
    freed = 0
    pruned = 0
    # Oldest first; the newest directory is never touched so the dashboard
    # keeps one complete IR snapshot and an in-flight task keeps its files.
    for directory in directories[:-1]:
        if total <= limit:
            break
        snapshot = directory / PASS_IR_DIR
        if not snapshot.is_dir() or snapshot.is_symlink():
            continue
        reclaim = tree_bytes(snapshot)
        if not _remove_tree(snapshot):
            errors.append("pass_ir prune failed: " + directory.name)
            continue
        total -= reclaim
        freed += reclaim
        pruned += 1
        _note_pruned(
            directory,
            "pass_ir/ pruned to stay within the "
            + str(config.log_max_gb)
            + " GB log budget (reclaimed "
            + str(round(reclaim / 1024**2))
            + " MB at "
            + datetime.now(timezone.utc).isoformat(timespec="seconds")
            + ")",
        )

    summary["freed_gb"] = round(freed / 1024**3, 2)
    summary["pruned"] = pruned
    summary["total_gb"] = round(total / 1024**3, 2)
    summary["errors"] = errors
    return summary


def _budget_sweep(config: Config, *, force: bool) -> dict:
    """Run the (expensive) budget pass at most once per interval."""

    global _last_sweep_at

    if not force and time.monotonic() - _last_sweep_at < _MIN_SWEEP_INTERVAL_S:
        return {}
    if not _lock.acquire(blocking=False):
        return {}
    try:
        if not force and time.monotonic() - _last_sweep_at < _MIN_SWEEP_INTERVAL_S:
            return {}
        summary = enforce_budget(config)
        _last_sweep_at = time.monotonic()
        return summary
    finally:
        _lock.release()


def sweep(config: Config, *, force: bool = False) -> list[str]:
    """Apply both limits: expiry on every call, the byte budget throttled.

    Returns a list of human-readable failures (empty when nothing went wrong),
    which callers fold into the current task's logging_error field.
    """

    expired, errors = cleanup_expired(config)
    summary = _budget_sweep(config, force=force)
    if summary:
        errors.extend(str(item) for item in summary.get("errors", []))
        if expired or summary.get("pruned"):
            LOGGER.info(
                "log space: removed %s expired task dirs, pruned %s pass_ir "
                "snapshots (%s GB freed, now %s GB)",
                expired,
                summary.get("pruned"),
                summary.get("freed_gb"),
                summary.get("total_gb"),
            )
    elif expired:
        LOGGER.info("log space: removed %s expired task dirs", expired)
    return errors


def sweep_at_startup(config: Config) -> None:
    """Run one forced sweep so a restart applies the budget immediately."""

    for failure in sweep(config, force=True):
        LOGGER.warning("log space: %s", failure)
