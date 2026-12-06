"""SQLite-backed durable task queue and per-branch baselines."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

from . import pipelines


# Completed-task statuses persisted after worker.finish(). Budget exhaustion
# is timeout, distinct from partial (some rows failed) and fail (nothing passed).
FINAL_STATUSES = frozenset({"pass", "partial", "fail", "timeout"})
_TASK_STATUSES = ("pending", "running", *sorted(FINAL_STATUSES))
_TASKS_TABLE_COLUMNS = """
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    delivery_id TEXT NOT NULL UNIQUE,
                    branch TEXT NOT NULL,
                    sha TEXT NOT NULL,
                    author TEXT NOT NULL,
                    commit_url TEXT NOT NULL,
                    status TEXT NOT NULL
                        CHECK (status IN ('pending','running','pass','partial','fail','timeout')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    result_json TEXT,
                    notification_error TEXT,
                    pipeline TEXT NOT NULL DEFAULT 'perf',
                    baseline TEXT NOT NULL DEFAULT 'davinci'
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _migrate_tasks_status_check(connection: sqlite3.Connection) -> None:
    """Rebuild tasks so existing DBs accept the timeout final status.

    SQLite cannot ALTER a CHECK constraint. CREATE TABLE IF NOT EXISTS leaves
    older databases on the three-status CHECK, so finish(timeout) would fail.
    """

    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='tasks'"
    ).fetchone()
    if row is None:
        return
    sql = str(row["sql"] or "")
    if "timeout" in sql:
        return
    connection.execute(
        f"CREATE TABLE tasks_new ({_TASKS_TABLE_COLUMNS})"
    )
    existing = {
        str(row[1])
        for row in connection.execute("PRAGMA table_info(tasks)").fetchall()
    }
    pipeline_expr = "pipeline" if "pipeline" in existing else "'perf'"
    baseline_expr = "baseline" if "baseline" in existing else "'davinci'"
    connection.execute(
        f"""
        INSERT INTO tasks_new(
            id, delivery_id, branch, sha, author, commit_url, status,
            attempts, created_at, started_at, finished_at, result_json,
            notification_error, pipeline, baseline
        )
        SELECT id, delivery_id, branch, sha, author, commit_url, status,
               attempts, created_at, started_at, finished_at, result_json,
               notification_error, {pipeline_expr}, {baseline_expr}
        FROM tasks
        """
    )
    connection.execute("DROP TABLE tasks")
    connection.execute("ALTER TABLE tasks_new RENAME TO tasks")
    connection.execute(
        "CREATE INDEX IF NOT EXISTS tasks_status_id ON tasks(status, id)"
    )


def _migrate_tasks_pipeline(connection: sqlite3.Connection) -> None:
    """Add the pipeline column to databases created before the split."""

    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='tasks'"
    ).fetchone()
    if row is None:
        return
    columns = {
        str(item[1])
        for item in connection.execute("PRAGMA table_info(tasks)").fetchall()
    }
    if "pipeline" not in columns:
        connection.execute(
            "ALTER TABLE tasks ADD COLUMN pipeline TEXT NOT NULL DEFAULT 'perf'"
        )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS tasks_pipeline_status_id "
        "ON tasks(pipeline, status, id)"
    )


def _migrate_tasks_baseline(connection: sqlite3.Connection) -> None:
    """Add the baseline column to databases created before multi-baseline."""

    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='tasks'"
    ).fetchone()
    if row is None:
        return
    columns = {
        str(item[1])
        for item in connection.execute("PRAGMA table_info(tasks)").fetchall()
    }
    if "baseline" not in columns:
        connection.execute(
            "ALTER TABLE tasks ADD COLUMN baseline TEXT NOT NULL DEFAULT 'davinci'"
        )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS tasks_baseline_status_id "
        "ON tasks(baseline, status, id)"
    )


def _migrate_baselines_table(connection: sqlite3.Connection) -> None:
    """Scope stored per-branch baselines by baseline id."""

    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='baselines'"
    ).fetchone()
    if row is None:
        return
    if "PRIMARY KEY (baseline, branch)" in str(row["sql"] or ""):
        return
    connection.execute(
        """
        CREATE TABLE baselines_new (
            baseline TEXT NOT NULL DEFAULT 'davinci',
            branch TEXT NOT NULL,
            sha TEXT NOT NULL,
            result_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (baseline, branch)
        )
        """
    )
    connection.execute(
        """
        INSERT OR REPLACE INTO baselines_new(
            baseline, branch, sha, result_json, updated_at
        )
        SELECT 'davinci', branch, sha, result_json, updated_at FROM baselines
        """
    )
    connection.execute("DROP TABLE baselines")
    connection.execute("ALTER TABLE baselines_new RENAME TO baselines")


def _migrate_local_requests_nullable_path(connection: sqlite3.Connection) -> None:
    """Allow local_path NULL for commit/branch requests without a tree."""

    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='local_requests'"
    ).fetchone()
    if row is None:
        return
    sql = str(row["sql"] or "")
    after = sql.split("local_path", 1)[1][:80] if "local_path" in sql else ""
    if "local_path TEXT" in sql and "NOT NULL" not in after:
        return
    connection.execute(
        """
        CREATE TABLE local_requests_new (
            delivery_id TEXT PRIMARY KEY,
            local_path TEXT,
            branch_label TEXT NOT NULL,
            callback_url TEXT NOT NULL,
            created_at TEXT NOT NULL,
            callback_error TEXT
        )
        """
    )
    connection.execute(
        """
        INSERT INTO local_requests_new
        SELECT delivery_id, local_path, branch_label,
               callback_url, created_at, callback_error
        FROM local_requests
        """
    )
    connection.execute("DROP TABLE local_requests")
    connection.execute("ALTER TABLE local_requests_new RENAME TO local_requests")


@dataclass(frozen=True)
class Task:
    """A claimed performance task."""

    id: int
    delivery_id: str
    branch: str
    sha: str
    author: str
    commit_url: str
    attempts: int
    local_path: str | None = None
    callback_url: str | None = None
    params: dict[str, Any] | None = None
    pipeline: str = pipelines.PERF
    baseline: str = "davinci"


@dataclass(frozen=True)
class SnapshotResult:
    """Outcome of comparing one complete remote branch snapshot."""

    seeded: bool
    changed: tuple[str, ...]
    deleted: tuple[str, ...]
    queued: int
    queued_by_pipeline: dict[str, int] | None = None


class Store:
    """Small transactional branch snapshot and task queue."""

    def __init__(self, path: Path):
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        """Create state storage and recover work interrupted by a restart."""

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            connection.executescript(
                f"""
                CREATE TABLE IF NOT EXISTS tasks (
{_TASKS_TABLE_COLUMNS}
                );
                CREATE INDEX IF NOT EXISTS tasks_status_id
                    ON tasks(status, id);
                CREATE TABLE IF NOT EXISTS baselines (
                    baseline TEXT NOT NULL DEFAULT 'davinci',
                    branch TEXT NOT NULL,
                    sha TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (baseline, branch)
                );
                CREATE TABLE IF NOT EXISTS remote_refs (
                    branch TEXT PRIMARY KEY,
                    sha TEXT NOT NULL,
                    observed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS poll_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    initialized INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS local_requests (
                    delivery_id TEXT PRIMARY KEY,
                    local_path TEXT NOT NULL,
                    branch_label TEXT NOT NULL,
                    callback_url TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    callback_error TEXT
                );
                CREATE TABLE IF NOT EXISTS task_params (
                    delivery_id TEXT PRIMARY KEY,
                    params_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            _migrate_tasks_status_check(connection)
            _migrate_tasks_pipeline(connection)
            _migrate_tasks_baseline(connection)
            _migrate_baselines_table(connection)
            _migrate_local_requests_nullable_path(connection)
            connection.execute(
                """
                UPDATE tasks
                SET status='pending', started_at=NULL
                WHERE status='running'
                """
            )

    def apply_remote_snapshot(
        self,
        refs: dict[str, str],
        *,
        github_repo: str,
        pipelines_for: Callable[[str, str], Sequence[str]] | None = None,
        baselines: Sequence[str] | str = ("davinci",),
    ) -> SnapshotResult:
        """Atomically seed or compare all remote heads and queue changes.

        ``pipelines_for(branch, baseline)`` returns the pipelines to enqueue
        for a changed branch (defaults to the perf mainline only).
        """

        if not refs:
            raise ValueError("remote branch snapshot must not be empty")
        names = (baselines,) if isinstance(baselines, str) else tuple(baselines)
        names = tuple(
            dict.fromkeys(str(name).strip() for name in names if str(name).strip())
        )
        if not names:
            raise ValueError("at least one baseline is required")
        now = _now()
        with self._connection() as connection:
            # Polling and the worker share one database; lock before reading the
            # old snapshot so comparison and task insertion are one transaction.
            connection.execute("BEGIN IMMEDIATE")
            initialized = connection.execute(
                "SELECT initialized FROM poll_state WHERE id=1"
            ).fetchone()
            old_rows = connection.execute(
                "SELECT branch, sha FROM remote_refs"
            ).fetchall()
            old = {str(row["branch"]): str(row["sha"]) for row in old_rows}
            if initialized is None:
                connection.executemany(
                    """
                    INSERT INTO remote_refs(branch, sha, observed_at)
                    VALUES (?, ?, ?)
                    """,
                    [(branch, sha, now) for branch, sha in sorted(refs.items())],
                )
                connection.execute(
                    "INSERT INTO poll_state(id, initialized) VALUES (1, 1)"
                )
                return SnapshotResult(True, (), (), 0)

            changed = tuple(
                branch
                for branch, sha in sorted(refs.items())
                if old.get(branch) != sha
            )
            deleted = tuple(sorted(set(old) - set(refs)))
            queued = 0
            queued_by_pipeline: dict[str, int] = {}
            for branch in changed:
                sha = refs[branch]
                for baseline in names:
                    selected = (
                        tuple(pipelines_for(branch, baseline))
                        if pipelines_for is not None
                        else (pipelines.PERF,)
                    )
                    if not selected:
                        selected = (pipelines.PERF,)
                    for pipeline in dict.fromkeys(selected):
                        delivery_id = pipelines.delivery_id(
                            f"poll:{branch}:{sha}:{baseline}", pipeline
                        )
                        cursor = connection.execute(
                            """
                            INSERT OR IGNORE INTO tasks(
                                delivery_id, branch, sha, author, commit_url,
                                status, created_at, pipeline, baseline
                            ) VALUES (?, ?, ?, '', ?, 'pending', ?, ?, ?)
                            """,
                            (
                                delivery_id,
                                branch,
                                sha,
                                f"https://github.com/{github_repo}/commit/{sha}",
                                now,
                                pipeline,
                                baseline,
                            ),
                        )
                        queued += cursor.rowcount
                        if cursor.rowcount:
                            connection.execute(
                                "INSERT OR REPLACE INTO task_params VALUES (?, ?)",
                                (
                                    delivery_id,
                                    json.dumps({"baseline": baseline}),
                                ),
                            )
                            queued_by_pipeline[pipeline] = (
                                queued_by_pipeline.get(pipeline, 0) + 1
                            )
            connection.executemany(
                """
                INSERT INTO remote_refs(branch, sha, observed_at)
                VALUES (?, ?, ?)
                ON CONFLICT(branch) DO UPDATE SET
                    sha=excluded.sha,
                    observed_at=excluded.observed_at
                """,
                [(branch, sha, now) for branch, sha in sorted(refs.items())],
            )
            connection.executemany(
                "DELETE FROM remote_refs WHERE branch=?",
                [(branch,) for branch in deleted],
            )
            return SnapshotResult(False, changed, deleted, queued, queued_by_pipeline)

    def remote_refs(self) -> dict[str, str]:
        """Return the persisted branch snapshot for diagnostics and tests."""

        with self._connection() as connection:
            rows = connection.execute(
                "SELECT branch, sha FROM remote_refs ORDER BY branch"
            ).fetchall()
        return {str(row["branch"]): str(row["sha"]) for row in rows}

    def enqueue(
        self,
        *,
        delivery_id: str,
        branch: str,
        sha: str,
        github_repo: str,
        params: dict[str, Any] | None = None,
        pipeline: str = pipelines.PERF,
        baseline: str = "davinci",
    ) -> bool:
        """Persist one externally requested task, deduplicated by delivery ID.

        ``params`` (manual pycc flags / env vars) are stored separately and
        attached to the task when it is claimed.
        """

        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO tasks(
                    delivery_id, branch, sha, author, commit_url,
                    status, created_at, pipeline, baseline
                ) VALUES (?, ?, ?, '', ?, 'pending', ?, ?, ?)
                """,
                (
                    delivery_id,
                    branch,
                    sha,
                    f"https://github.com/{github_repo}/commit/{sha}",
                    _now(),
                    pipeline,
                    baseline,
                ),
            )
            if cursor.rowcount == 1 and params:
                connection.execute(
                    "INSERT OR REPLACE INTO task_params VALUES (?, ?)",
                    (delivery_id, json.dumps(params, sort_keys=True)),
                )
        return cursor.rowcount == 1

    def setting(self, key: str) -> str:
        """Read one small persisted runtime setting."""

        with self._connection() as connection:
            row = connection.execute(
                "SELECT value FROM settings WHERE key=?", (key,)
            ).fetchone()
        return str(row["value"]) if row is not None else ""

    _PIPELINE_SETTING_KEYS = {
        pipelines.MT: "pipeline:mt",
        pipelines.BACKEND: "pipeline:backend",
    }

    def pipeline_config(self, name: str) -> dict[str, Any]:
        """Load one pipeline configuration, falling back to safe defaults."""

        key = self._PIPELINE_SETTING_KEYS[name]
        raw = self.setting(key)
        if not raw:
            return pipelines.defaults(name)
        try:
            parsed = json.loads(raw)
        except ValueError:
            return pipelines.defaults(name)
        if not isinstance(parsed, dict):
            return pipelines.defaults(name)
        config, errors = pipelines.normalize(name, parsed)
        return pipelines.defaults(name) if errors else config

    def pipeline_configs(self) -> dict[str, dict[str, Any]]:
        """Return both editable pipeline configurations."""

        return {
            name: self.pipeline_config(name)
            for name in (pipelines.MT, pipelines.BACKEND)
        }

    def pipeline_revision(self) -> str:
        """Revision of the current editable pipeline configuration."""

        return pipelines.config_revision(self.pipeline_configs())

    def save_pipeline_configs(
        self, payloads: dict[str, Any]
    ) -> tuple[dict[str, dict[str, Any]], str]:
        """Validate and persist one or both pipeline configurations atomically."""

        configs: dict[str, dict[str, Any]] = {}
        errors: list[str] = []
        for name, payload in payloads.items():
            if name not in self._PIPELINE_SETTING_KEYS:
                errors.append(f"unknown pipeline: {name}")
                continue
            if not isinstance(payload, dict):
                errors.append(f"{name}: configuration must be an object")
                continue
            config, config_errors = pipelines.normalize(name, payload)
            errors.extend(f"{name}: {error}" for error in config_errors)
            configs[name] = config
        if errors:
            raise pipelines.PipelineConfigError(tuple(errors))
        with self._connection() as connection:
            for name, config in configs.items():
                connection.execute(
                    """
                    INSERT INTO settings(key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value=excluded.value,
                        updated_at=excluded.updated_at
                    """,
                    (
                        self._PIPELINE_SETTING_KEYS[name],
                        json.dumps(config, sort_keys=True, ensure_ascii=False),
                        _now(),
                    ),
                )
        merged = self.pipeline_configs()
        return merged, pipelines.config_revision(merged)

    def seed_pipeline_config(self, name: str, seed: dict[str, Any]) -> bool:
        """Persist an env-provided seed only when no configuration exists yet."""

        if self.setting(self._PIPELINE_SETTING_KEYS[name]):
            return False
        config, errors = pipelines.normalize(name, seed)
        if errors:
            return False
        with self._connection() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO settings(key, value, updated_at)
                VALUES (?, ?, ?)
                """,
                (
                    self._PIPELINE_SETTING_KEYS[name],
                    json.dumps(config, sort_keys=True, ensure_ascii=False),
                    _now(),
                ),
            )
        return True


    def save_setting(self, key: str, value: str) -> None:
        """Persist a runtime setting such as the command group's chat ID."""

        if not key or not value:
            raise ValueError("setting key and value must not be empty")
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO settings(key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value=excluded.value,
                    updated_at=excluded.updated_at
                """,
                (key, value, _now()),
            )

    def delete_setting(self, key: str) -> None:
        """Remove one persisted runtime setting."""

        with self._connection() as connection:
            connection.execute("DELETE FROM settings WHERE key=?", (key,))

    def enqueue_local(
        self,
        *,
        delivery_id: str,
        branch_label: str,
        sha: str,
        callback_url: str,
        local_path: str | None = None,
        pipeline: str = pipelines.PERF,
        params: dict[str, Any] | None = None,
        baseline: str = "davinci",
    ) -> bool:
        """Persist one externally-submitted test request.

        ``local_path=None`` marks a GitHub commit/branch request without a
        local tree. Deduplicated by delivery ID like every other task
        source; returns False when the delivery ID already exists.
        """

        with self._connection() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO local_requests(
                    delivery_id, local_path, branch_label,
                    callback_url, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (delivery_id, local_path, branch_label, callback_url, _now()),
            )
            if cursor.rowcount != 1:
                return False
            connection.execute(
                """
                INSERT OR IGNORE INTO tasks(
                    delivery_id, branch, sha, author, commit_url,
                    status, created_at, pipeline, baseline
                ) VALUES (?, ?, ?, 'local', '', 'pending', ?, ?, ?)
                """,
                (delivery_id, branch_label, sha, _now(), pipeline, baseline),
            )
            if params:
                connection.execute(
                    "INSERT OR REPLACE INTO task_params VALUES (?, ?)",
                    (delivery_id, json.dumps(params, sort_keys=True)),
                )
        return True

    def local_request(self, delivery_id: str) -> dict[str, Any] | None:
        """Load one local request row for diagnostics and callbacks."""

        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM local_requests WHERE delivery_id=?",
                (delivery_id,),
            ).fetchone()
        if row is None:
            return None
        return dict(row)

    def record_callback_error(
        self, delivery_id: str, error: str
    ) -> None:
        """Persist a callback delivery failure for diagnostics."""

        with self._connection() as connection:
            connection.execute(
                """
                UPDATE local_requests
                SET callback_error=?
                WHERE delivery_id=?
                """,
                (error, delivery_id),
            )

    def claim(self, pipeline: str = pipelines.PERF) -> Task | None:
        """Atomically claim the oldest pending task for one pipeline worker."""

        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT t.*, r.local_path, r.callback_url, p.params_json
                FROM tasks t
                LEFT JOIN local_requests r ON r.delivery_id = t.delivery_id
                LEFT JOIN task_params p ON p.delivery_id = t.delivery_id
                WHERE t.status='pending' AND t.pipeline=?
                ORDER BY t.id
                LIMIT 1
                """,
                (pipeline,),
            ).fetchone()
            if row is None:
                connection.commit()
                return None
            connection.execute(
                """
                UPDATE tasks
                SET status='running', attempts=attempts+1, started_at=?
                WHERE id=? AND status='pending'
                """,
                (_now(), row["id"]),
            )
            connection.commit()
            return Task(
                id=int(row["id"]),
                delivery_id=str(row["delivery_id"]),
                branch=str(row["branch"]),
                sha=str(row["sha"]),
                author=str(row["author"]),
                commit_url=str(row["commit_url"]),
                attempts=int(row["attempts"]) + 1,
                local_path=(
                    str(row["local_path"]) if row["local_path"] else None
                ),
                callback_url=(
                    str(row["callback_url"]) if row["callback_url"] else None
                ),
                params=(
                    json.loads(row["params_json"]) if row["params_json"] else None
                ),
                pipeline=str(row["pipeline"] or pipelines.PERF),
                baseline=str(row["baseline"] or "davinci"),
            )
        finally:
            connection.close()

    def finish(
        self,
        task_id: int,
        *,
        status: str,
        result: dict[str, Any],
        notification_error: str = "",
    ) -> None:
        """Complete a claimed task and retain its structured result."""

        if status not in FINAL_STATUSES:
            raise ValueError(f"invalid final task status: {status}")
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE tasks
                SET status=?, result_json=?, notification_error=?, finished_at=?
                WHERE id=? AND status='running'
                """,
                (
                    status,
                    json.dumps(result, ensure_ascii=False),
                    notification_error,
                    _now(),
                    task_id,
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(f"task {task_id} is not running")

    def baseline(
        self, branch: str, baseline_id: str = "davinci"
    ) -> dict[str, Any] | None:
        """Load the last all-pass result for one branch and baseline."""

        with self._connection() as connection:
            row = connection.execute(
                "SELECT result_json FROM baselines "
                "WHERE branch=? AND baseline=?",
                (branch, baseline_id),
            ).fetchone()
        if row is None:
            return None
        parsed = json.loads(str(row["result_json"]))
        return parsed if isinstance(parsed, dict) else None

    def save_baseline(
        self,
        branch: str,
        sha: str,
        result: dict[str, Any],
        baseline_id: str = "davinci",
    ) -> None:
        """Replace one branch's baseline after an all-pass task."""

        encoded = json.dumps(result, ensure_ascii=False)
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO baselines(baseline, branch, sha, result_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(baseline, branch) DO UPDATE SET
                    sha=excluded.sha,
                    result_json=excluded.result_json,
                    updated_at=excluded.updated_at
                """,
                (baseline_id, branch, sha, encoded, _now()),
            )

    def counts(self) -> dict[str, int]:
        """Return task counts used by the health endpoint."""

        counts = {name: 0 for name in _TASK_STATUSES}
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT status, COUNT(*) AS count FROM tasks GROUP BY status"
            ).fetchall()
        for row in rows:
            counts[str(row["status"])] = int(row["count"])
        return counts

    def counts_by_pipeline(self) -> dict[str, dict[str, int]]:
        """Return per-pipeline task counts for the health/dashboard views."""

        counts = {
            name: {status: 0 for status in _TASK_STATUSES}
            for name in pipelines.PIPELINES
        }
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT pipeline, status, COUNT(*) AS count
                FROM tasks
                GROUP BY pipeline, status
                """
            ).fetchall()
        for row in rows:
            pipeline = str(row["pipeline"] or pipelines.PERF)
            bucket = counts.setdefault(
                pipeline, {status: 0 for status in _TASK_STATUSES}
            )
            bucket[str(row["status"])] = int(row["count"])
        return counts

    def active_tasks(self) -> list[dict[str, Any]]:
        """Return the running task and pending queue, execution order first."""

        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT delivery_id, branch, sha, status, created_at, started_at,
                       pipeline, baseline
                FROM tasks
                WHERE status IN ('pending', 'running')
                ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END, id
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def recent_finished(
        self,
        limit: int = 10,
        pipeline: str = pipelines.PERF,
        baseline: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return the newest completed tasks, newest first."""

        if limit < 1:
            raise ValueError("recent_finished limit must be at least 1")
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT branch, sha, status, started_at, finished_at,
                       result_json, baseline
                FROM tasks
                WHERE status IN ('pass', 'partial', 'fail', 'timeout')
                  AND pipeline=?
                  AND (? IS NULL OR baseline = ?)
                ORDER BY finished_at DESC, id DESC
                LIMIT ?
                """,
                (pipeline, baseline, baseline, limit),
            ).fetchall()
        records: list[dict[str, Any]] = []
        for row in rows:
            parsed: dict[str, Any] = {}
            raw = row["result_json"]
            if raw:
                loaded = json.loads(str(raw))
                if isinstance(loaded, dict):
                    parsed = loaded
            records.append(
                {
                    "branch": str(row["branch"]),
                    "sha": str(row["sha"]),
                    "status": str(row["status"]),
                    "started_at": str(row["started_at"] or ""),
                    "finished_at": str(row["finished_at"] or ""),
                    "baseline": str(row["baseline"] or "davinci"),
                    "result": parsed,
                }
            )
        return records

    def latest_finished(
        self,
        branch: str,
        sha: str,
        pipeline: str = pipelines.PERF,
        baseline: str | None = None,
    ) -> dict[str, Any] | None:
        """Return the newest finished task for one branch head, or None.

        Matches the exact branch label and full head SHA so the branch-best
        view never shows numbers from an older commit of the same branch.
        """

        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT branch, sha, status, started_at, finished_at,
                       result_json, baseline
                FROM tasks
                WHERE branch=? AND sha=?
                  AND status IN ('pass', 'partial', 'fail', 'timeout')
                  AND pipeline=?
                  AND (? IS NULL OR baseline = ?)
                ORDER BY finished_at DESC, id DESC
                LIMIT 1
                """,
                (branch, sha, pipeline, baseline, baseline),
            ).fetchone()
        if row is None:
            return None
        parsed: dict[str, Any] = {}
        raw = row["result_json"]
        if raw:
            loaded = json.loads(str(raw))
            if isinstance(loaded, dict):
                parsed = loaded
        return {
            "branch": str(row["branch"]),
            "sha": str(row["sha"]),
            "status": str(row["status"]),
            "started_at": str(row["started_at"] or ""),
            "finished_at": str(row["finished_at"] or ""),
            "baseline": str(row["baseline"] or "davinci"),
            "result": parsed,
        }

    def task_result(self, delivery_id: str) -> dict[str, Any] | None:
        """Load a task row for diagnostics and tests."""

        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM tasks WHERE delivery_id=?", (delivery_id,)
            ).fetchone()
        if row is None:
            return None
        output = dict(row)
        if output.get("result_json"):
            output["result"] = json.loads(output.pop("result_json"))
        return output
