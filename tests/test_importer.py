"""Legacy import: task directories, cases, artifacts and remote refs."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3

from monitor.settings import Settings
from monitor.store.importer import case_from_row, import_legacy
from monitor.store.repo import Repo


def make_settings(tmp_path: Path) -> Settings:
    data = tmp_path / "data"
    return Settings(
        root=tmp_path,
        data_dir=data,
        state_db=data / "state.db",
        tasks_dir=data / "tasks",
        work_dir=data / "work",
        frontend_dist=tmp_path / "dist",
    )


def write_task(tasks: Path, name: str) -> None:
    directory = tasks / name
    (directory / "cpp").mkdir(parents=True)
    (directory / "cpp" / "index.json").write_text(
        json.dumps({"module": "Top", "files": [{"path": "Top.cpp", "size": 3, "sha1": "abc"}]}),
        encoding="utf-8",
    )
    (directory / "execution.log").write_text("hello\n", encoding="utf-8")
    payload = {
        "status": "pass",
        "pipeline": "perf",
        "baseline": "rocket",
        "branch": "main",
        "sha": "a" * 40,
        "rows": [
            {
                "variant": "dhrystone",
                "trace_name": "dhrystone",
                "simulated_cycles": 10,
                "verilator_simulated_cycles": 10,
                "common_metrics_match": True,
                "cycles_per_s": 100.0,
            }
        ],
    }
    (directory / "result.json").write_text(json.dumps(payload), encoding="utf-8")


def test_import_is_idempotent(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    write_task(settings.tasks_dir, "task-20260101T000000000000Z-main-aaaaaaaa--rocket")
    first = import_legacy(settings)
    assert first.imported == 1
    second = import_legacy(settings)
    assert second.imported == 0 and second.skipped == 1
    repo = Repo(settings.state_db)
    task = repo.get_task("task-20260101T000000000000Z-main-aaaaaaaa--rocket")
    assert task is not None and task["status"] == "pass"
    assert repo.list_cases(task["id"])[0]["match"] == 1
    assert repo.list_artifacts(task["id"], "cpp")[0]["sha1"] == "abc"


def test_import_refs_from_legacy_state_db(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    legacy = tmp_path / "legacy.sqlite3"
    conn = sqlite3.connect(legacy)
    conn.execute("CREATE TABLE remote_refs (branch TEXT, sha TEXT)")
    conn.execute("INSERT INTO remote_refs VALUES ('main', 'deadbeef')")
    conn.commit()
    conn.close()
    settings = Settings(
        root=settings.root,
        data_dir=settings.data_dir,
        state_db=settings.state_db,
        tasks_dir=settings.tasks_dir,
        work_dir=settings.work_dir,
        frontend_dist=settings.frontend_dist,
        legacy_state_db=legacy,
    )
    report = import_legacy(settings)
    assert report.refs == 1
    assert Repo(settings.state_db).list_refs()[0]["branch"] == "main"


def test_case_from_row_keeps_optional_chisel_backend() -> None:
    base = {
        "variant": "median",
        "trace_name": "median",
        "simulated_cycles": 10,
        "verilator_simulated_cycles": 10,
        "common_metrics_match": True,
        "cycles_per_s": 100.0,
        "verilator_cycles_per_s": 90.0,
    }
    legacy = case_from_row(base)
    assert "verilator_chisel" not in legacy["backends"]
    case = case_from_row(
        {
            **base,
            "verilator_chisel_cycles_per_s": 80.0,
            "verilator_chisel_simulated_cycles": 10,
            "verilator_chisel_status": "pass",
        }
    )
    chisel = case["backends"]["verilator_chisel"]
    assert chisel["status"] == "pass"
    assert chisel["cycles_per_s"] == 80.0
