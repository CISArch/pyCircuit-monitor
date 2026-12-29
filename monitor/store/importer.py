"""Import legacy task directories into the SQLite store.

The legacy layout (auto_perf_logs/task-<stamp>-<branch>-<sha8>--<baseline>)
carries a result.json plus optional cpp/, pass_ir/ and area/ trees. Import is
idempotent: a task id that already exists is skipped.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3

from ..engine.consistency import classify
from ..settings import Settings
from .repo import Repo

_STAMP = re.compile(r"^task-(\d{8}T\d{6}\d+Z)-")


@dataclass
class ImportReport:
    scanned: int = 0
    imported: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    refs: int = 0

    def summary(self) -> str:
        return (
            "legacy import: scanned=" + str(self.scanned)
            + " imported=" + str(self.imported)
            + " skipped=" + str(self.skipped)
            + " errors=" + str(len(self.errors))
            + " refs=" + str(self.refs)
        )


def _created_at(name: str, fallback: float) -> str:
    match = _STAMP.match(name)
    if match:
        raw = match.group(1)
        try:
            stamp = datetime.strptime(raw, "%Y%m%dT%H%M%S%fZ")
            return stamp.replace(tzinfo=timezone.utc).isoformat(timespec="seconds")
        except ValueError:
            pass
    return datetime.fromtimestamp(fallback, timezone.utc).isoformat(timespec="seconds")


def case_from_row(row: dict) -> dict:
    cycles_cpp = row.get("simulated_cycles")
    cycles_rtl = row.get("verilator_simulated_cycles")
    match = row.get("common_metrics_match")
    kind = classify(row)
    metrics = []
    if cycles_cpp is not None or cycles_rtl is not None:
        metrics.append(
            {
                "name": "cycles",
                "cpp": cycles_cpp,
                "rtl": cycles_rtl,
                "match": cycles_cpp == cycles_rtl,
            }
        )
    backends = {
        "cpp": {
            "status": str(
                row.get("cpp_status") or ("fail" if row.get("error") else "pass")
            ),
            "cycles": cycles_cpp,
            "seconds": row.get("sim_wall_time_s"),
            "cycles_per_s": row.get("cycles_per_s"),
            "extra": {"instructions": row.get("record_count")},
            "error": str(row.get("error") or ""),
            "error_detail": str(row.get("error_detail") or ""),
        },
        "verilator": {
            "status": str(
                row.get("verilator_status")
                or ("fail" if row.get("verilator_error") else "pass")
            ),
            "cycles": cycles_rtl,
            "seconds": row.get("verilator_sim_wall_time_s"),
            "cycles_per_s": row.get("verilator_cycles_per_s"),
            "extra": {},
            "error": str(row.get("verilator_error") or ""),
            "error_detail": str(row.get("verilator_error_detail") or ""),
        },
    }
    chisel_status = str(row.get("verilator_chisel_status") or "")
    chisel_error = str(row.get("verilator_chisel_error") or "")
    if chisel_status or chisel_error or row.get("verilator_chisel_cycles_per_s") is not None:
        backends["verilator_chisel"] = {
            "status": chisel_status or ("fail" if chisel_error else "pass"),
            "cycles": row.get("verilator_chisel_simulated_cycles"),
            "seconds": row.get("verilator_chisel_sim_wall_time_s"),
            "cycles_per_s": row.get("verilator_chisel_cycles_per_s"),
            "extra": {},
            "error": chisel_error,
            "error_detail": "",
        }
    return {
        "id": str(row.get("trace_name") or row.get("variant") or "case"),
        "group": "",
        "label": str(row.get("variant") or ""),
        "status": "pass" if match else ("timeout" if kind == "timeout" else "fail"),
        "match": bool(match),
        "error": str(row.get("error") or ""),
        "error_detail": str(row.get("error_detail") or ""),
        "backends": backends,
        "metrics": metrics,
    }


def register_artifacts(repo: Repo, task_id: str, directory: Path) -> None:
    index_path = directory / "cpp" / "index.json"
    if index_path.is_file():
        try:
            index = json.loads(index_path.read_text(encoding="utf-8"))
        except ValueError:
            index = {}
        module = str(index.get("module") or "")
        for item in index.get("files") or []:
            repo.add_artifact(
                task_id,
                "cpp",
                str(item.get("path") or ""),
                bytes_=int(item.get("size") or 0),
                sha1=str(item.get("sha1") or ""),
                meta={"module": module},
            )
    pass_ir = directory / "pass_ir"
    if pass_ir.is_dir():
        count = sum(1 for _ in pass_ir.rglob("*.mlir"))
        repo.add_artifact(task_id, "pass_ir", "pass_ir", meta={"files": count})
    for name in ("area/input.v", "dev-rtl"):
        candidate = directory / name
        if candidate.exists():
            repo.add_artifact(task_id, "rtl", name)
            break


def import_refs(settings: Settings) -> int:
    """Copy the legacy remote-refs table so branch heads are known."""

    path = settings.legacy_state_db
    if path is None or not path.is_file():
        return 0
    conn = sqlite3.connect("file:" + str(path) + "?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT branch, sha FROM remote_refs").fetchall()
    except sqlite3.Error:
        return 0
    finally:
        conn.close()
    refs = {str(branch): str(sha) for branch, sha in rows if branch and sha}
    if refs:
        Repo(settings.state_db).replace_refs(refs)
    return len(refs)


def import_settings(settings: Settings) -> int:
    """Copy legacy console settings (Feishu chat id, pipeline configs)."""

    path = settings.legacy_state_db
    if path is None or not path.is_file():
        return 0
    conn = sqlite3.connect("file:" + str(path) + "?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    except sqlite3.Error:
        return 0
    finally:
        conn.close()
    repo = Repo(settings.state_db)
    existing = repo.all_settings()
    added = 0
    for key, value in rows:
        if str(key) in existing:
            continue
        repo.set_setting(str(key), str(value))
        added += 1
    return added


def import_legacy(settings: Settings, *, dry_run: bool = False) -> ImportReport:
    report = ImportReport()
    repo = Repo(settings.state_db)
    report.refs = import_refs(settings)
    import_settings(settings)
    source = settings.tasks_dir
    if not source.is_dir():
        report.errors.append("task directory not found: " + str(source))
        return report
    for directory in sorted(source.iterdir()):
        if not directory.is_dir():
            continue
        result_path = directory / "result.json"
        if not result_path.is_file():
            continue
        report.scanned += 1
        task_id = directory.name
        if repo.get_task(task_id) is not None:
            report.skipped += 1
            continue
        try:
            payload = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            report.errors.append(task_id + ": " + type(exc).__name__)
            continue
        if not isinstance(payload, dict):
            report.errors.append(task_id + ": result.json is not an object")
            continue
        if dry_run:
            report.imported += 1
            continue
        try:
            status = str(payload.get("status") or "fail")
            repo.insert_task(
                task_id=task_id,
                delivery_id=task_id,
                pipeline=str(payload.get("pipeline") or "perf"),
                baseline=str(payload.get("baseline") or "davinci"),
                branch=str(payload.get("branch") or ""),
                sha=str(payload.get("sha") or ""),
                author=str(payload.get("author") or ""),
                commit_url=str(payload.get("commit_url") or ""),
                status=status if status in _STATUSES else "fail",
            )
            repo.update_task(
                task_id,
                created_at=_created_at(task_id, directory.stat().st_mtime),
                finished_at=datetime.fromtimestamp(
                    directory.stat().st_mtime, timezone.utc
                ).isoformat(timespec="seconds"),
                total_seconds=payload.get("total_seconds"),
                compile_seconds=payload.get("compile_seconds"),
                matrix_seconds=payload.get("matrix_seconds"),
                stage=str(payload.get("stage") or ""),
                error=str(payload.get("error") or ""),
                result_json=json.dumps(payload, ensure_ascii=False),
            )
            rows = payload.get("rows") or []
            repo.replace_cases(task_id, [case_from_row(row) for row in rows if isinstance(row, dict)])
            register_artifacts(repo, task_id, directory)
            repo.add_event(task_id, "imported", {"source": str(directory)})
            report.imported += 1
        except Exception as exc:  # keep importing the rest of the tree
            report.errors.append(task_id + ": " + type(exc).__name__ + ": " + str(exc))
    return report


_STATUSES = {"pass", "partial", "fail", "timeout"}
