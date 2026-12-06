"""Scheduler: claim, execute through a runner, persist results."""

from __future__ import annotations

import json
from pathlib import Path

from monitor.engine.scheduler import Scheduler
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
    )


def test_tick_persists_result_and_artifacts(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    repo = Repo(settings.state_db)
    task_id = repo.insert_task(
        delivery_id="d1", pipeline="perf", baseline="rocket", branch="main", sha="a" * 40
    )
    out = settings.tasks_dir / "task-fake-x--rocket"

    def fake_runner(task, config):
        (out / "cpp").mkdir(parents=True)
        (out / "cpp" / "index.json").write_text(
            json.dumps(
                {"module": "T", "files": [{"path": "a.cpp", "size": 1, "sha1": "abc"}]}
            ),
            encoding="utf-8",
        )
        return {
            "status": "pass",
            "stage": "complete",
            "total_seconds": 1.5,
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
            "local_log_dir": str(out),
        }

    scheduler = Scheduler(settings, repo, runners={"perf": fake_runner})
    assert scheduler.tick("perf") == task_id
    task = repo.get_task(task_id)
    assert task is not None
    assert task["status"] == "pass"
    assert task["task_dir"] == "task-fake-x--rocket"
    assert repo.list_cases(task_id)[0]["match"] == 1
    assert repo.list_artifacts(task_id, "cpp")[0]["sha1"] == "abc"


def test_failed_runner_is_recorded_as_fail(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    repo = Repo(settings.state_db)
    task_id = repo.insert_task(
        delivery_id="d2", pipeline="perf", baseline="rocket", sha="b" * 40
    )

    def broken(task, config):
        raise RuntimeError("boom")

    scheduler = Scheduler(settings, repo, runners={"perf": broken})
    scheduler.tick("perf")
    task = repo.get_task(task_id)
    assert task is not None and task["status"] == "fail"
    assert "boom" in task["error"]


def test_recover_running_requeues(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    repo = Repo(settings.state_db)
    task_id = repo.insert_task(
        delivery_id="d3", pipeline="perf", baseline="rocket", sha="c" * 40
    )
    repo.update_task(task_id, status="running")
    assert repo.recover_running() == 1
    assert repo.get_task(task_id)["status"] == "pending"
