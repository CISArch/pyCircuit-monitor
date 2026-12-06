"""POST /api/v1/tasks: commit submission and validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from monitor.api import submit as submit_module
from monitor.app import create_app
from monitor.engine.scheduler import Scheduler
from monitor.settings import Settings
from monitor.store.repo import Repo

SHA = "a" * 40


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


def seed_baseline(app, mode: str) -> None:
    app.state.repo.upsert_baseline("rocket", "/tmp/rocket", capabilities={"mode": mode})
    app.state.repo.set_setting("baselines:default", "rocket")


@pytest.fixture()
def client(tmp_path: Path, monkeypatch) -> TestClient:
    monkeypatch.setattr(
        submit_module, "_resolve_commit", lambda settings, ref: ("main", SHA)
    )
    app = create_app(make_settings(tmp_path))
    seed_baseline(app, "program")
    return TestClient(app)


def test_submit_commit_queues_task(client: TestClient) -> None:
    response = client.post("/api/v1/tasks", json={"commit": "main", "pipelines": ["perf"]})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True and body["sha"] == SHA
    task = Repo(client.app.state.settings.state_db).get_task(body["tasks"][0]["task_id"])
    assert task is not None
    assert task["status"] == "pending"
    assert task["sha"] == SHA
    assert task["source"]["kind"] == "git"


def test_submit_rejects_local_path(client: TestClient) -> None:
    response = client.post("/api/v1/tasks", json={"pycircuit_path": "/tmp/tree"})
    assert response.status_code == 400
    assert response.json()["code"] == "bad_request"


def test_submit_rejects_unknown_commit(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(submit_module, "_resolve_commit", lambda settings, ref: None)
    response = client.post("/api/v1/tasks", json={"commit": "no-such-branch"})
    assert response.status_code == 400
    assert response.json()["code"] == "unknown_commit"


def test_submit_rejects_unknown_baseline(client: TestClient) -> None:
    response = client.post(
        "/api/v1/tasks", json={"commit": "main", "baseline": "nope"}
    )
    assert response.status_code == 400
    assert response.json()["code"] == "unknown_baseline"


def test_submit_rejects_mt_for_program_baseline(client: TestClient) -> None:
    response = client.post(
        "/api/v1/tasks", json={"commit": "main", "pipelines": ["perf", "mt"]}
    )
    assert response.status_code == 400
    assert response.json()["code"] == "unsupported_pipeline"


def test_submit_allows_mt_for_trace_matrix(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        submit_module, "_resolve_commit", lambda settings, ref: ("main", SHA)
    )
    app = create_app(make_settings(tmp_path))
    seed_baseline(app, "trace-matrix")
    response = TestClient(app).post(
        "/api/v1/tasks", json={"commit": "main", "pipelines": ["perf", "mt"]}
    )
    assert response.status_code == 200
    assert [item["pipeline"] for item in response.json()["tasks"]] == ["perf", "mt"]


def test_submit_then_scheduler_then_detail(client: TestClient) -> None:
    body = client.post("/api/v1/tasks", json={"commit": "main"}).json()
    task_id = body["tasks"][0]["task_id"]
    out = client.app.state.settings.tasks_dir / "task-e2e--rocket"

    def fake_runner(task, config):
        out.mkdir(parents=True)
        return {
            "status": "pass",
            "stage": "complete",
            "rows": [
                {
                    "variant": "dhrystone",
                    "trace_name": "dhrystone",
                    "simulated_cycles": 5,
                    "verilator_simulated_cycles": 5,
                    "common_metrics_match": True,
                    "cycles_per_s": 10.0,
                }
            ],
            "local_log_dir": str(out),
        }

    Scheduler(
        client.app.state.settings,
        client.app.state.repo,
        runners={"perf": fake_runner},
    ).tick("perf")
    detail = client.get("/api/v1/tasks/" + task_id).json()
    assert detail["result"]["status"] == "pass"
    assert detail["rows"][0]["common_metrics_match"] is True
    assert detail["summary"]["matchN"] == 1
