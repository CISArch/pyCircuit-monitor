PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_meta (
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    delivery_id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'git',
    pipeline TEXT NOT NULL,
    baseline TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT '',
    sha TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    commit_url TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    params_json TEXT NOT NULL DEFAULT '{}',
    source_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    total_seconds REAL,
    compile_seconds REAL,
    matrix_seconds REAL,
    task_dir TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS tasks_baseline_status_id
    ON tasks(baseline, status, id DESC);
CREATE INDEX IF NOT EXISTS tasks_branch_sha ON tasks(branch, sha);
CREATE INDEX IF NOT EXISTS tasks_pipeline_status ON tasks(pipeline, status);

CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    grp TEXT NOT NULL DEFAULT '',
    label TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    match INTEGER,
    error TEXT NOT NULL DEFAULT '',
    error_detail TEXT NOT NULL DEFAULT '',
    params_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(task_id, case_id)
);

CREATE TABLE IF NOT EXISTS case_backends (
    case_row INTEGER NOT NULL,
    backend TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '',
    cycles INTEGER,
    seconds REAL,
    cycles_per_s REAL,
    extra_json TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    error_detail TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (case_row, backend)
);

CREATE TABLE IF NOT EXISTS case_metrics (
    case_row INTEGER NOT NULL,
    name TEXT NOT NULL,
    cpp TEXT,
    rtl TEXT,
    match INTEGER,
    PRIMARY KEY (case_row, name)
);

CREATE TABLE IF NOT EXISTS artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    bytes INTEGER NOT NULL DEFAULT 0,
    sha1 TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(task_id, kind, rel_path)
);

CREATE INDEX IF NOT EXISTS artifacts_task ON artifacts(task_id, kind);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS events_task ON events(task_id, id);

CREATE TABLE IF NOT EXISTS baselines (
    id TEXT PRIMARY KEY,
    root TEXT NOT NULL,
    visibility TEXT NOT NULL DEFAULT 'private',
    contract_version TEXT NOT NULL DEFAULT '',
    capabilities_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_config (
    name TEXT PRIMARY KEY,
    config_json TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS uploads (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    file_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS remote_refs (
    branch TEXT PRIMARY KEY,
    sha TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS poll_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

INSERT INTO schema_meta(version) SELECT 1
WHERE NOT EXISTS (SELECT 1 FROM schema_meta);
