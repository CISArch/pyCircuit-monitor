"""Branch watcher: seed on first poll, enqueue on SHA change, dedupe."""

from __future__ import annotations

from pathlib import Path

from monitor.engine.watcher import Watcher
from monitor.settings import Settings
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
        auto_baselines=("rocket",),
    )


def test_first_poll_seeds_only(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    repo = Repo(settings.state_db)
    watcher = Watcher(settings, repo)
    watcher._ls_remote = lambda: {"main": "a" * 40}  # type: ignore[method-assign]
    report = watcher.poll_once()
    assert report == {"seeded": 1, "changed": 0, "queued": 0}
    assert repo.list_tasks()[0] == []


def test_sha_change_queues_and_dedupes(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    repo = Repo(settings.state_db)
    watcher = Watcher(settings, repo)
    state = {"main": "a" * 40}
    watcher._ls_remote = lambda: dict(state)  # type: ignore[method-assign]
    watcher.poll_once()
    state["main"] = "b" * 40
    report = watcher.poll_once()
    assert report["changed"] == 1 and report["queued"] == 1
    tasks, _ = repo.list_tasks()
    assert tasks[0]["branch"] == "main" and tasks[0]["pipeline"] == "perf"
    assert repo.list_tasks()[0][0]["status"] == "pending"
    assert watcher.poll_once()["queued"] == 0