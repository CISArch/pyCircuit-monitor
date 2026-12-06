"""Feishu notification hook: target resolution, dry run, scheduler wiring."""

from __future__ import annotations

from pathlib import Path

from monitor.engine.notify import card_for, notify_finished
from monitor.engine.scheduler import Scheduler
from monitor.settings import Settings
from monitor.store.repo import Repo


def make_settings(tmp_path: Path, **overrides) -> Settings:
    data = tmp_path / "data"
    return Settings(
        root=tmp_path,
        data_dir=data,
        state_db=data / "state.db",
        tasks_dir=data / "tasks",
        work_dir=data / "work",
        frontend_dist=tmp_path / "dist",
        **overrides,
    )


def test_notify_skips_without_credentials(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    repo = Repo(settings.state_db)
    task = {"id": "t1", "source": {"kind": "auto"}}
    assert notify_finished(settings, repo, task, {"status": "pass"}) == ""


def test_notify_dry_run_records_event(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        feishu_app_id="cli_x",
        feishu_app_secret="secret",
        feishu_chat_id="oc_x",
        feishu_dry_run=True,
    )
    settings.ensure_dirs()
    repo = Repo(settings.state_db)
    assert notify_finished(settings, repo, {"id": "t2", "source": {}}, {"status": "pass"}) == ""
    events = repo.list_events("t2")
    assert events and events[-1]["kind"] == "notify_dry_run"


def test_notify_skips_local_tasks(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        feishu_app_id="cli_x",
        feishu_app_secret="secret",
        feishu_chat_id="oc_x",
    )
    settings.ensure_dirs()
    repo = Repo(settings.state_db)
    task = {"id": "t3", "source": {"kind": "local"}}
    assert notify_finished(settings, repo, task, {"status": "pass"}) == ""


def test_card_for_picks_pipeline_card() -> None:
    perf = card_for({"pipeline": "perf", "status": "pass", "rows": []})
    assert perf["card"]["header"]["template"] == "green"
    mt = card_for({"pipeline": "mt", "status": "fail", "runs": [], "mt": {"runs": []}})
    assert mt["card"]["header"]["template"] == "red"


def test_scheduler_calls_notify(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    repo = Repo(settings.state_db)
    task_id = repo.insert_task(
        delivery_id="d1", pipeline="perf", baseline="rocket", sha="a" * 40
    )
    seen = []
    scheduler = Scheduler(
        settings,
        repo,
        runners={"perf": lambda task, config: {"status": "pass", "rows": []}},
        notify=lambda task, result: seen.append((task["id"], result["status"])),
    )
    scheduler.tick("perf")
    assert seen == [(task_id, "pass")]