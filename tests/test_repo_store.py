"""RepoStore adapter: dedupe, recent/latest lookup, counts."""

from __future__ import annotations

from pathlib import Path

from monitor.integrations.repo_store import RepoStore
from monitor.settings import Settings
from monitor.store.repo import Repo


def make_repo(tmp_path: Path) -> Repo:
    data = tmp_path / "data"
    Settings(
        root=tmp_path,
        data_dir=data,
        state_db=data / "state.db",
        tasks_dir=data / "tasks",
        work_dir=data / "work",
        frontend_dist=tmp_path / "dist",
    ).ensure_dirs()
    return Repo(data / "state.db")


def test_enqueue_dedupes_by_delivery(tmp_path: Path) -> None:
    store = RepoStore(make_repo(tmp_path))
    kwargs = dict(
        delivery_id="feishu:m1:perf",
        branch="main",
        sha="a" * 40,
        github_repo="CISArch/pyCircuit",
        pipeline="perf",
        baseline="rocket",
    )
    assert store.enqueue(**kwargs) is True
    assert store.enqueue(**kwargs) is False
    assert store.counts()["pending"] == 1


def test_recent_and_latest_finished(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    store = RepoStore(repo)
    task_id = repo.insert_task(
        delivery_id="d1", pipeline="perf", baseline="rocket", branch="main", sha="b" * 40
    )
    repo.finish_task(task_id, status="pass", result_json="{}")
    repo.insert_task(
        delivery_id="d2", pipeline="perf", baseline="rocket", branch="dev", sha="c" * 40
    )
    recent = store.recent_finished(limit=5, baseline="rocket")
    assert [item["id"] for item in recent] == [task_id]
    assert store.latest_finished("main", "b" * 40, baseline="rocket")["id"] == task_id
    assert store.latest_finished("main", "c" * 40, baseline="rocket") is None
