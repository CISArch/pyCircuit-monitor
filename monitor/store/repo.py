"""Repositories over the monitor SQLite store.

Every SQL statement lives here. Handlers and the engine call these methods and
never open their own connections (readers may use monitor.store.db for
ad-hoc queries, but must not write).
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import uuid
from typing import Any

from . import db


TASK_STATUSES = (
    "pending",
    "running",
    "pass",
    "partial",
    "fail",
    "timeout",
    "cancelled",
)

_TASK_FIELDS = {
    "status", "stage", "error", "params_json", "source_json", "result_json",
    "attempts", "created_at", "started_at", "finished_at", "total_seconds",
    "compile_seconds", "matrix_seconds", "task_dir", "branch", "sha",
    "author", "commit_url", "baseline", "pipeline",
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json(raw: Any) -> Any:
    if raw in (None, ""):
        return {}
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        return {}


def _task_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["params"] = _json(item.pop("params_json", "{}"))
    item["source"] = _json(item.pop("source_json", "{}"))
    raw_result = item.pop("result_json", None)
    item["result"] = _json(raw_result) if raw_result else None
    item["name"] = item["id"]
    return item


class RevisionConflict(RuntimeError):
    """The caller expected revision is stale."""


class Repo:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        db.init_db(self.path)

    # ---------------------------------------------------------------- tasks
    def insert_task(
        self,
        *,
        delivery_id: str,
        pipeline: str,
        baseline: str,
        branch: str = "",
        sha: str = "",
        kind: str = "git",
        status: str = "pending",
        author: str = "",
        commit_url: str = "",
        params: dict[str, Any] | None = None,
        source: dict[str, Any] | None = None,
        task_id: str | None = None,
    ) -> str:
        task_id = task_id or uuid.uuid4().hex[:16]
        with db.write_tx(self.path) as conn:
            conn.execute(
                "INSERT INTO tasks("
                "id, delivery_id, kind, pipeline, baseline, branch, sha, "
                "author, commit_url, status, params_json, source_json, "
                "created_at, task_dir) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    task_id, delivery_id, kind, pipeline, baseline, branch, sha,
                    author, commit_url, status,
                    json.dumps(params or {}, ensure_ascii=False, sort_keys=True),
                    json.dumps(source or {}, ensure_ascii=False, sort_keys=True),
                    now(), task_id,
                ),
            )
        return task_id

    def update_task(self, task_id: str, **fields: Any) -> None:
        assignments: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key not in _TASK_FIELDS:
                raise ValueError("unknown task field: " + key)
            assignments.append(key + " = ?")
            values.append(value)
        if not assignments:
            return
        values.append(task_id)
        with db.write_tx(self.path) as conn:
            conn.execute(
                "UPDATE tasks SET " + ", ".join(assignments) + " WHERE id = ?",
                values,
            )

    def finish_task(self, task_id: str, **fields: Any) -> None:
        fields.setdefault("finished_at", now())
        self.update_task(task_id, **fields)

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with db.read(self.path) as conn:
            row = conn.execute(
                "SELECT rowid AS seq, * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
        return _task_row(row) if row else None

    def get_by_delivery(self, delivery_id: str) -> dict[str, Any] | None:
        with db.read(self.path) as conn:
            row = conn.execute(
                "SELECT rowid AS seq, * FROM tasks WHERE delivery_id = ?",
                (delivery_id,),
            ).fetchone()
        return _task_row(row) if row else None

    def list_tasks(
        self,
        *,
        baseline: str | None = None,
        status: str | None = None,
        branch: str | None = None,
        pipeline: str | None = None,
        limit: int = 50,
        before_seq: int | None = None,
    ) -> tuple[list[dict[str, Any]], int | None]:
        clauses: list[str] = []
        values: list[Any] = []
        if baseline:
            clauses.append("baseline = ?")
            values.append(baseline)
        if status:
            clauses.append("status = ?")
            values.append(status)
        if branch:
            clauses.append("branch = ?")
            values.append(branch)
        if pipeline:
            clauses.append("pipeline = ?")
            values.append(pipeline)
        if before_seq is not None:
            clauses.append("rowid < ?")
            values.append(before_seq)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        values.append(max(1, int(limit)))
        with db.read(self.path) as conn:
            rows = conn.execute(
                "SELECT rowid AS seq, * FROM tasks " + where
                + " ORDER BY rowid DESC LIMIT ?",
                values,
            ).fetchall()
        items = [_task_row(row) for row in rows]
        next_cursor = items[-1]["seq"] if len(items) == int(limit) else None
        return items, next_cursor

    def status_counts(self, baseline: str | None = None) -> dict[str, int]:
        sql = "SELECT status, COUNT(*) AS n FROM tasks"
        params: list[Any] = []
        if baseline:
            sql += " WHERE baseline = ?"
            params.append(baseline)
        sql += " GROUP BY status"
        with db.read(self.path) as conn:
            return {row["status"]: int(row["n"]) for row in conn.execute(sql, params)}

    def queue_rows(self, baseline: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT rowid AS seq, * FROM tasks WHERE status IN ('pending','running')"
        params: list[Any] = []
        if baseline:
            sql += " AND baseline = ?"
            params.append(baseline)
        sql += " ORDER BY rowid ASC"
        with db.read(self.path) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_task_row(row) for row in rows]

    def claim_pending(self, pipeline: str) -> dict[str, Any] | None:
        """Atomically move the oldest pending task of one pipeline to running."""

        with db.write_tx(self.path) as conn:
            row = conn.execute(
                "SELECT id FROM tasks WHERE pipeline = ? AND status = 'pending' "
                "ORDER BY rowid ASC LIMIT 1",
                (pipeline,),
            ).fetchone()
            if row is None:
                return None
            updated = conn.execute(
                "UPDATE tasks SET status = 'running', started_at = ?, "
                "attempts = attempts + 1 WHERE id = ? AND status = 'pending'",
                (now(), row["id"]),
            )
            if updated.rowcount != 1:
                return None
        return self.get_task(str(row["id"]))

    def recover_running(self) -> int:
        """Requeue tasks left running by a previous process."""

        with db.write_tx(self.path) as conn:
            cursor = conn.execute(
                "UPDATE tasks SET status = 'pending', started_at = NULL "
                "WHERE status = 'running'"
            )
            return int(cursor.rowcount or 0)

    def queue_counts(self) -> dict[str, int]:
        with db.read(self.path) as conn:
            rows = conn.execute(
                "SELECT pipeline, status, COUNT(*) AS n FROM tasks "
                "WHERE status IN ('pending','running') GROUP BY pipeline, status"
            ).fetchall()
        counts: dict[str, int] = {}
        for row in rows:
            counts[str(row["pipeline"]) + ":" + str(row["status"])] = int(row["n"])
        return counts

    # ---------------------------------------------------------------- cases
    def replace_cases(self, task_id: str, cases: list[dict[str, Any]]) -> None:
        with db.write_tx(self.path) as conn:
            conn.execute("DELETE FROM cases WHERE task_id = ?", (task_id,))
            for order, case in enumerate(cases):
                cur = conn.execute(
                    "INSERT INTO cases(task_id, case_id, grp, label, status, "
                    "match, error, error_detail, params_json) VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        task_id,
                        str(case.get("id") or case.get("case_id") or order),
                        str(case.get("group") or case.get("grp") or ""),
                        str(case.get("label") or ""),
                        str(case.get("status") or ""),
                        None if case.get("match") is None else int(bool(case["match"])),
                        str(case.get("error") or ""),
                        str(case.get("error_detail") or ""),
                        json.dumps(
                            case.get("params") or {}, ensure_ascii=False, sort_keys=True
                        ),
                    ),
                )
                case_row = int(cur.lastrowid)
                for backend, payload in (case.get("backends") or {}).items():
                    payload = payload or {}
                    conn.execute(
                        "INSERT INTO case_backends(case_row, backend, status, cycles, "
                        "seconds, cycles_per_s, extra_json, error, error_detail) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (
                            case_row,
                            backend,
                            str(payload.get("status") or ""),
                            payload.get("cycles"),
                            payload.get("seconds"),
                            payload.get("cycles_per_s"),
                            json.dumps(
                                payload.get("extra") or {},
                                ensure_ascii=False,
                                sort_keys=True,
                            ),
                            str(payload.get("error") or ""),
                            str(payload.get("error_detail") or ""),
                        ),
                    )
                for metric in case.get("metrics") or []:
                    conn.execute(
                        "INSERT INTO case_metrics(case_row, name, cpp, rtl, match) "
                        "VALUES (?,?,?,?,?)",
                        (
                            case_row,
                            str(metric.get("name") or ""),
                            _dump(metric.get("cpp")),
                            _dump(metric.get("rtl")),
                            None
                            if metric.get("match") is None
                            else int(bool(metric["match"])),
                        ),
                    )

    def list_cases(self, task_id: str) -> list[dict[str, Any]]:
        with db.read(self.path) as conn:
            rows = conn.execute(
                "SELECT * FROM cases WHERE task_id = ? ORDER BY id", (task_id,)
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                item["params"] = _json(item.pop("params_json", "{}"))
                item["backends"] = {
                    str(backend["backend"]): _backend_dict(backend)
                    for backend in conn.execute(
                        "SELECT * FROM case_backends WHERE case_row = ?", (row["id"],)
                    ).fetchall()
                }
                item["metrics"] = [
                    {
                        "name": metric["name"],
                        "cpp": _undump(metric["cpp"]),
                        "rtl": _undump(metric["rtl"]),
                        "match": None
                        if metric["match"] is None
                        else bool(metric["match"]),
                    }
                    for metric in conn.execute(
                        "SELECT * FROM case_metrics WHERE case_row = ?", (row["id"],)
                    ).fetchall()
                ]
                result.append(item)
        return result

    # ------------------------------------------------------------ artifacts
    def add_artifact(
        self,
        task_id: str,
        kind: str,
        rel_path: str,
        *,
        bytes_: int = 0,
        sha1: str = "",
        meta: dict[str, Any] | None = None,
    ) -> None:
        with db.write_tx(self.path) as conn:
            conn.execute(
                "INSERT INTO artifacts(task_id, kind, rel_path, bytes, sha1, meta_json) "
                "VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(task_id, kind, rel_path) DO UPDATE SET "
                "bytes = excluded.bytes, sha1 = excluded.sha1, "
                "meta_json = excluded.meta_json",
                (
                    task_id, kind, rel_path, int(bytes_), sha1,
                    json.dumps(meta or {}, ensure_ascii=False, sort_keys=True),
                ),
            )

    def list_artifacts(
        self, task_id: str, kind: str | None = None
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM artifacts WHERE task_id = ?"
        params: list[Any] = [task_id]
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        sql += " ORDER BY kind, rel_path"
        with db.read(self.path) as conn:
            rows = conn.execute(sql, params).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["meta"] = _json(item.pop("meta_json", "{}"))
            item["bytes"] = int(item.get("bytes") or 0)
            items.append(item)
        return items

    # ------------------------------------------------------------- settings
    def get_setting(self, key: str) -> str | None:
        with db.read(self.path) as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
        return str(row["value"]) if row else None

    def set_setting(self, key: str, value: str) -> None:
        with db.write_tx(self.path) as conn:
            conn.execute(
                "INSERT INTO settings(key, value, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                "updated_at = excluded.updated_at",
                (key, value, now()),
            )

    def delete_setting(self, key: str) -> None:
        with db.write_tx(self.path) as conn:
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))

    def all_settings(self) -> dict[str, str]:
        with db.read(self.path) as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {row["key"]: row["value"] for row in rows}

    # ------------------------------------------------------------ pipelines
    def pipeline_configs(self) -> dict[str, dict[str, Any]]:
        with db.read(self.path) as conn:
            rows = conn.execute(
                "SELECT name, config_json, revision FROM pipeline_config"
            ).fetchall()
        return {
            row["name"]: {
                "config": _json(row["config_json"]),
                "revision": int(row["revision"]),
            }
            for row in rows
        }

    def pipeline_revision(self) -> int:
        with db.read(self.path) as conn:
            row = conn.execute(
                "SELECT MAX(revision) AS revision FROM pipeline_config"
            ).fetchone()
        return int(row["revision"] or 0)

    def save_pipeline(
        self,
        name: str,
        config: dict[str, Any],
        expected_revision: int | None = None,
    ) -> int:
        with db.write_tx(self.path) as conn:
            current = conn.execute(
                "SELECT revision FROM pipeline_config WHERE name = ?", (name,)
            ).fetchone()
            revision = int(current["revision"]) if current else 0
            if expected_revision is not None and expected_revision != revision:
                raise RevisionConflict(
                    "pipeline " + name + ": expected revision "
                    + str(expected_revision) + ", current " + str(revision)
                )
            revision += 1
            conn.execute(
                "INSERT INTO pipeline_config(name, config_json, revision, updated_at) "
                "VALUES (?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
                "config_json = excluded.config_json, revision = excluded.revision, "
                "updated_at = excluded.updated_at",
                (
                    name,
                    json.dumps(config, ensure_ascii=False, sort_keys=True),
                    revision,
                    now(),
                ),
            )
        return revision

    # ------------------------------------------------------------ baselines
    def upsert_baseline(
        self,
        baseline_id: str,
        root: str,
        *,
        visibility: str = "private",
        contract_version: str = "",
        capabilities: dict[str, Any] | None = None,
        enabled: bool = True,
    ) -> None:
        with db.write_tx(self.path) as conn:
            conn.execute(
                "INSERT INTO baselines(id, root, visibility, contract_version, "
                "capabilities_json, enabled, updated_at) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET root = excluded.root, "
                "visibility = excluded.visibility, "
                "contract_version = excluded.contract_version, "
                "capabilities_json = excluded.capabilities_json, "
                "enabled = excluded.enabled, updated_at = excluded.updated_at",
                (
                    baseline_id, root, visibility, contract_version,
                    json.dumps(capabilities or {}, ensure_ascii=False, sort_keys=True),
                    int(bool(enabled)), now(),
                ),
            )

    def list_baselines(self) -> list[dict[str, Any]]:
        with db.read(self.path) as conn:
            rows = conn.execute("SELECT * FROM baselines ORDER BY id").fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["capabilities"] = _json(item.pop("capabilities_json", "{}"))
            item["enabled"] = bool(item.get("enabled"))
            items.append(item)
        return items

    def get_baseline(self, baseline_id: str) -> dict[str, Any] | None:
        return next(
            (item for item in self.list_baselines() if item["id"] == baseline_id), None
        )

    # -------------------------------------------------------------- uploads
    def add_upload(
        self,
        upload_id: str,
        name: str,
        path: str,
        *,
        size: int = 0,
        sha256: str = "",
        file_count: int = 0,
    ) -> None:
        with db.write_tx(self.path) as conn:
            conn.execute(
                "INSERT INTO uploads(id, name, path, size, sha256, file_count, created_at) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "name = excluded.name, path = excluded.path, size = excluded.size, "
                "sha256 = excluded.sha256, file_count = excluded.file_count",
                (upload_id, name, path, int(size), sha256, int(file_count), now()),
            )

    def get_upload(self, upload_id: str) -> dict[str, Any] | None:
        with db.read(self.path) as conn:
            row = conn.execute(
                "SELECT * FROM uploads WHERE id = ?", (upload_id,)
            ).fetchone()
        return dict(row) if row else None

    def list_uploads(self) -> list[dict[str, Any]]:
        with db.read(self.path) as conn:
            rows = conn.execute(
                "SELECT * FROM uploads ORDER BY created_at DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_upload(self, upload_id: str) -> None:
        with db.write_tx(self.path) as conn:
            conn.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))

    def upload_in_use(self, upload_id: str) -> bool:
        with db.read(self.path) as conn:
            row = conn.execute(
                "SELECT 1 FROM tasks WHERE status IN ('pending','running') "
                "AND source_json LIKE ? LIMIT 1",
                ("%" + upload_id + "%",),
            ).fetchone()
        return row is not None

    # ---------------------------------------------------------------- refs
    def replace_refs(self, refs: dict[str, str]) -> None:
        stamp = now()
        with db.write_tx(self.path) as conn:
            for branch, sha in refs.items():
                conn.execute(
                    "INSERT INTO remote_refs(branch, sha, first_seen, last_seen) "
                    "VALUES (?,?,?,?) ON CONFLICT(branch) DO UPDATE SET "
                    "sha = excluded.sha, last_seen = excluded.last_seen",
                    (branch, sha, stamp, stamp),
                )
            for row in conn.execute("SELECT branch FROM remote_refs").fetchall():
                if row["branch"] not in refs:
                    conn.execute(
                        "DELETE FROM remote_refs WHERE branch = ?", (row["branch"],)
                    )

    def list_refs(self) -> list[dict[str, Any]]:
        with db.read(self.path) as conn:
            rows = conn.execute(
                "SELECT * FROM remote_refs ORDER BY branch"
            ).fetchall()
        return [dict(row) for row in rows]

    # --------------------------------------------------------------- events
    def add_event(
        self, task_id: str | None, kind: str, payload: dict[str, Any] | None = None
    ) -> None:
        with db.write_tx(self.path) as conn:
            conn.execute(
                "INSERT INTO events(task_id, at, kind, payload_json) VALUES (?,?,?,?)",
                (
                    task_id, now(), kind,
                    json.dumps(payload or {}, ensure_ascii=False, sort_keys=True),
                ),
            )

    def list_events(
        self, task_id: str | None = None, *, after_id: int = 0, limit: int = 200
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM events WHERE id > ?"
        params: list[Any] = [after_id]
        if task_id:
            sql += " AND task_id = ?"
            params.append(task_id)
        sql += " ORDER BY id LIMIT ?"
        params.append(max(1, int(limit)))
        with db.read(self.path) as conn:
            rows = conn.execute(sql, params).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["payload"] = _json(item.pop("payload_json", "{}"))
            items.append(item)
        return items


def _dump(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (int, float, str, bool)):
        return str(value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _undump(raw: str | None) -> Any:
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


def _backend_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "status": row["status"],
        "cycles": row["cycles"],
        "seconds": row["seconds"],
        "cycles_per_s": row["cycles_per_s"],
        "extra": _json(row["extra_json"]),
        "error": row["error"],
        "error_detail": row["error_detail"],
    }
