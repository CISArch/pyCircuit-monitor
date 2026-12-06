"""Load the deployment baseline registry into the SQLite table at startup."""

from __future__ import annotations

from pathlib import Path

import yaml

from ..settings import Settings
from .db import write_tx as db_write
from .repo import Repo


def sync_registry(settings: Settings) -> int:
    path = settings.baselines_file
    if path is None or not path.is_file():
        return 0
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return 0
    specs = payload.get("baselines") if isinstance(payload, dict) else None
    if not isinstance(specs, dict):
        return 0
    repo = Repo(settings.state_db)
    count = 0
    known = set()
    for name, raw in specs.items():
        if not isinstance(raw, dict):
            continue
        root_path = Path(str(raw.get("root") or ""))
        if not root_path.is_absolute():
            root_path = path.parent / root_path
        cases = [
            str(item.get("id"))
            for item in raw.get("cases") or []
            if isinstance(item, dict) and item.get("id")
        ]
        repo.upsert_baseline(
            str(name),
            str(root_path),
            visibility=str(raw.get("visibility") or "private"),
            contract_version=str(raw.get("contract") or ""),
            capabilities={
                "mode": raw.get("mode") or "",
                "top": raw.get("top") or "",
                "cases": cases,
            },
            enabled=bool(raw.get("enabled", True)),
        )
        known.add(str(name))
        count += 1
    for item in repo.list_baselines():
        if item["id"] not in known:
            with db_write(repo.path) as conn:
                conn.execute("DELETE FROM baselines WHERE id = ?", (item["id"],))
    default = str(payload.get("default") or "").strip()
    if default:
        repo.set_setting("baselines:default", default)
    auto = payload.get("auto")
    if isinstance(auto, list) and auto:
        repo.set_setting("baselines:auto", ",".join(str(item) for item in auto))
    return count
