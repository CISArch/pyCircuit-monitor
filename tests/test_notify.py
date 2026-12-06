"""Feishu notification rule: only auto (poller) and feishu (@bot) tasks notify."""

from __future__ import annotations

import pytest
from pathlib import Path

from monitor.engine.notify import card_for, notify_finished
from monitor.engine.scheduler import Scheduler
from monitor.settings import Settings
from monitor.store.repo import Repo


def make_settings(tmp_path: Path, **overrides) -> Settings:
    data = tmp_path / "data"
    values = dict(
        root=tmp_path,
        data_dir=data,
        state_db=data / "state.db",
        tasks_dir=data / "tasks",
        work_dir=data / "work",
        frontend_dist=tmp_path / "dist",
        feishu_app_id="cli_x",
        feishu_app_secret="secret",
        feishu_chat_id="oc_x",
        feishu_dry_run=True,
    )
    values.update(overrides)
    return Settings(**values)


def notified_kinds(repo: Repo, task_id: str) -> list[str]:
    return [e["kind"] for e in repo.list_events(task_id)]


@pytest.mark.parametrize(
    "kind, expected",
    [("auto", True), ("feishu", True), ("git", False), ("upload", False)],
)
def test_notify_scope_by_source_kind(tmp_path: Path, kind: str, expected: bool) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    repo = Repo(settings.state_db)
    notify_finished(settings, repo, {"id": "t-" + kind, "source": {"kind": kind}}, {"status": "pass"})
    kinds = notified_kinds(repo, "t-" + kind)
    assert ("notify_dry_run" in kinds) == expected


def test_notify_requires_credentials(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path, feishu_app_id="", feishu_app_secret="", feishu_chat_id=""
    )
    settings.ensure_dirs()
    repo = Repo(settings.state_db)
    assert notify_finished(settings, repo, {"id": "t", "source": {"kind": "auto"}}, {}) == ""
    assert notified_kinds(repo, "t") == []


def test_notify_requires_chat_id(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path, feishu_app_id="cli_x", feishu_app_secret="secret"
    )
    settings.ensure_dirs()
    repo = Repo(settings.state_db)
    assert notify_finished(settings, repo, {"id": "t", "source": {"kind": "auto"}}, {}) == ""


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
