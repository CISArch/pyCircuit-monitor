"""Read-API tests: task summaries/detail/cases, log paging, stats, admin."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from monitor.app import create_app
from monitor.settings import Settings
from monitor.store.repo import Repo

SHA = "abcdef1234567890abcdef1234567890abcdef12"
TASK_MAIN = "task-20261204T010203Z-main-abcdef12--rocket"
TASK_RUNNING = "task-20261204T040506123Z-main-abcdef12--rocket"


def make_settings(tmp_path: Path) -> Settings:
    data = tmp_path / "data"
    return Settings(
        root=Path(__file__).resolve().parents[1],
        data_dir=data,
        state_db=data / "state.db",
        tasks_dir=data / "tasks",
        work_dir=data / "work",
        frontend_dist=tmp_path / "dist",
    )


def _rows() -> list[dict]:
    return [
        {
            "variant": "v1",
            "trace_name": "trace_a",
            "record_count": 10,
            "simulated_cycles": 1000,
            "verilator_simulated_cycles": 2000,
            "sim_wall_time_s": 1.0,
            "cycles_per_s": 1000.0,
            "verilator_cycles_per_s": 500.0,
            "verilator_sim_wall_time_s": 2.0,
            "verilator_chisel_cycles_per_s": 400.0,
            "verilator_chisel_simulated_cycles": 900,
            "verilator_chisel_status": "pass",
            "verilator_chisel_error": "",
            "pycircuit_to_verilator_ratio": 2.0,
            "common_metrics_match": True,
            "error": "",
        },
        {
            "variant": "v1",
            "trace_name": "trace_b",
            "record_count": 20,
            "simulated_cycles": 3000,
            "verilator_simulated_cycles": 6000,
            "sim_wall_time_s": 3.0,
            "cycles_per_s": 3000.0,
            "verilator_cycles_per_s": 1500.0,
            "verilator_sim_wall_time_s": 4.0,
            "pycircuit_to_verilator_ratio": 2.0,
            "common_metrics_match": True,
            "error": "",
        },
    ]


def _cases() -> list[dict]:
    return [
        {
            "id": "trace_a",
            "group": "rv32",
            "label": "v1",
            "status": "pass",
            "match": True,
            "backends": {
                "cpp": {
                    "status": "pass",
                    "cycles": 1000,
                    "seconds": 1.0,
                    "cycles_per_s": 1000.0,
                    "extra": {"instructions": 10},
                },
                "verilator": {
                    "status": "pass",
                    "cycles": 2000,
                    "seconds": 2.0,
                    "cycles_per_s": 500.0,
                },
                "verilator_chisel": {
                    "status": "pass",
                    "cycles": 900,
                    "seconds": 1.5,
                    "cycles_per_s": 400.0,
                },
            },
            "metrics": [{"name": "cycles", "cpp": 1000, "rtl": 2000, "match": False}],
        },
        {
            "id": "trace_b",
            "group": "rv32",
            "label": "v1",
            "status": "pass",
            "match": True,
            "backends": {
                "cpp": {"status": "pass", "cycles": 3000, "seconds": 3.0, "cycles_per_s": 3000.0},
                "verilator": {"status": "pass", "cycles": 6000, "seconds": 4.0, "cycles_per_s": 1500.0},
            },
            "metrics": [],
        },
    ]


def _seed(repo: Repo, settings: Settings) -> int:
    repo.upsert_baseline(
        "rocket",
        "/srv/baselines/rocket",
        visibility="public",
        capabilities={"mode": "program", "top": "TestSocVn"},
        enabled=True,
    )
    repo.upsert_baseline("davinci", "/srv/baselines/davinci", enabled=False)

    repo.insert_task(
        delivery_id=TASK_MAIN,
        pipeline="perf",
        baseline="rocket",
        branch="main",
        sha=SHA,
        status="running",
        task_id=TASK_MAIN,
        params={"baseline": "rocket"},
    )
    result = {
        "status": "pass",
        "stage": "matrix",
        "error": "",
        "branch": "main",
        "sha": SHA,
        "author": "dev",
        "commit_url": "https://example.com/commit",
        "pipeline": "perf",
        "baseline": "rocket",
        "total_seconds": 61.6,
        "compile_seconds": 10.0,
        "matrix_seconds": 50.0,
        "area_top": "TestSocVn",
        "rows": _rows(),
        "log_tail": "tail line\n",
        "params": {"pycc_args": ["-O2"], "env": {"A": "1"}},
        "local_log_dir": "/data/tasks/" + TASK_MAIN,
    }
    repo.finish_task(
        TASK_MAIN,
        status="pass",
        result_json=json.dumps(result),
        total_seconds=61.6,
        compile_seconds=10.0,
        matrix_seconds=50.0,
        finished_at="2026-12-04T01:02:03+00:00",
    )
    repo.replace_cases(TASK_MAIN, _cases())

    repo.insert_task(
        delivery_id=TASK_RUNNING,
        pipeline="perf",
        baseline="rocket",
        branch="main",
        sha=SHA,
        status="running",
        task_id=TASK_RUNNING,
        params={"baseline": "rocket", "pycc_args": ["-O3"], "env": {"T": "1"}},
    )

    main_dir = settings.tasks_dir / TASK_MAIN
    (main_dir / "cpp").mkdir(parents=True)
    (main_dir / "cpp" / "index.json").write_text(
        json.dumps(
            {
                "module": "TestSocVn",
                "total_bytes": 1234,
                "files": [
                    {"path": "a.cpp", "size": 1000, "sha1": "x"},
                    {"path": "b.cpp", "size": 234, "sha1": "y"},
                ],
            }
        ),
        encoding="utf-8",
    )
    (main_dir / "pass_ir" / "sub").mkdir(parents=True)
    (main_dir / "pass_ir" / "a.mlir").write_text("module {}\n", encoding="utf-8")
    (main_dir / "pass_ir" / "sub" / "b.mlir").write_text("module {}\n", encoding="utf-8")
    log_path = main_dir / "execution.log"
    log_path.write_text(
        "\n".join(f"line {index}" for index in range(1, 251)) + "\n",
        encoding="utf-8",
    )

    running_dir = settings.tasks_dir / TASK_RUNNING
    running_dir.mkdir(parents=True)
    (running_dir / "execution.log").write_text("running 1\nrunning 2\n", encoding="utf-8")

    repo.replace_refs({"main": SHA, "feature/untested": "0" * 40})
    return len(log_path.read_bytes())


@pytest.fixture()
def api(tmp_path: Path) -> tuple[TestClient, Settings, Repo, int]:
    settings = make_settings(tmp_path)
    app = create_app(settings)
    repo = app.state.repo
    log_size = _seed(repo, settings)
    client = TestClient(app)
    return client, settings, repo, log_size


def test_task_list_summary(api) -> None:
    client, settings, _repo, _size = api
    response = client.get("/api/v1/tasks")
    assert response.status_code == 200
    body = response.json()
    assert body["root"] == str(settings.tasks_dir)
    assert body["defaultBaseline"] == "rocket"
    assert body["nextCursor"] is None
    assert [task["name"] for task in body["tasks"]] == [TASK_RUNNING, TASK_MAIN]

    task = body["tasks"][1]
    assert task["hasResult"] is True
    assert task["pipeline"] == "perf"
    assert task["baseline"] == "rocket"
    assert task["sha8"] == "abcdef12"
    assert task["branch"] == "main"
    assert task["status"] == "pass"
    assert task["params"] == {"pycc_args": ["-O2"], "env": {"A": "1"}}
    assert task["cppFiles"] == 2
    assert task["cppBytes"] == 1234
    assert task["fileCount"] == 2
    assert task["rowN"] == 2
    assert task["matchN"] == 2
    assert task["gmCps"] == pytest.approx(math.sqrt(1000.0 * 3000.0))
    assert task["gmVerilator"] == pytest.approx(math.sqrt(500.0 * 1500.0))
    assert task["gmPV"] == pytest.approx(2.0)
    assert task["totalSeconds"] == pytest.approx(61.6)
    assert task["mtime"] > 0

    running = body["tasks"][0]
    assert running["hasResult"] is False
    assert running["status"] == "running"
    assert running["params"] == {"pycc_args": ["-O3"], "env": {"T": "1"}}
    assert running["logSize"] == len((settings.tasks_dir / TASK_RUNNING / "execution.log").read_bytes())


def test_task_list_filters_and_cursor(api) -> None:
    client, _settings, _repo, _size = api

    assert len(client.get("/api/v1/tasks", params={"status": "pass"}).json()["tasks"]) == 1
    assert len(client.get("/api/v1/tasks", params={"pipeline": "perf"}).json()["tasks"]) == 2
    assert len(client.get("/api/v1/tasks", params={"baseline": "nope"}).json()["tasks"]) == 0

    first = client.get("/api/v1/tasks", params={"limit": 1}).json()
    assert [task["name"] for task in first["tasks"]] == [TASK_RUNNING]
    assert first["nextCursor"] == 2

    second = client.get("/api/v1/tasks", params={"before": first["nextCursor"]}).json()
    assert [task["name"] for task in second["tasks"]] == [TASK_MAIN]
    assert second["nextCursor"] is None

    assert client.get("/api/v1/tasks", params={"limit": "abc"}).status_code == 400
    assert client.get("/api/v1/tasks", params={"before": "abc"}).status_code == 400


def test_task_detail(api) -> None:
    client, _settings, _repo, log_size = api
    body = client.get(f"/api/v1/tasks/{TASK_MAIN}").json()
    assert body["name"] == TASK_MAIN
    assert body["ts"] == "2026-12-04T01:02:03Z"
    assert len(body["rows"]) == 2
    assert body["result"]["rows"][0]["trace_name"] == "trace_a"
    assert body["result"]["rows"][0]["verilator_chisel_cycles_per_s"] == 400.0
    assert body["summary"]["gmPV"] == pytest.approx(2.0)
    assert body["params"] == {"pycc_args": ["-O2"], "env": {"A": "1"}}
    assert body["baseline"] == "rocket"
    assert body["pipeline"] == "perf"
    assert body["logTail"] == "tail line\n"
    assert body["logSize"] == log_size
    assert body["logMtime"] is not None
    assert body["fileCount"] == 2
    assert body["cppFiles"] == 2
    assert body["entries"] == ["cpp", "execution.log"]
    assert body["artifacts"] == []

    running = client.get(f"/api/v1/tasks/{TASK_RUNNING}").json()
    assert running["result"] is None
    assert running["summary"] is None
    assert running["rows"] == []
    assert running["logTail"] == "running 1\nrunning 2\n"
    assert running["params"] == {"pycc_args": ["-O3"], "env": {"T": "1"}}


def test_task_detail_errors(api) -> None:
    client, _settings, _repo, _size = api
    missing = client.get("/api/v1/tasks/task-20990101T000000Z-x-00000000")
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"

    invalid = client.get("/api/v1/tasks/bad$id")
    assert invalid.status_code == 403
    assert invalid.json()["code"] == "forbidden"


def test_cases_normalized_and_rows(api) -> None:
    client, _settings, _repo, _size = api
    body = client.get(f"/api/v1/tasks/{TASK_MAIN}/cases").json()
    assert body["task"] == TASK_MAIN
    assert [case["id"] for case in body["cases"]] == ["trace_a", "trace_b"]
    first = body["cases"][0]
    assert first["match"] is True
    assert first["group"] == "rv32"
    assert first["backends"]["cpp"]["cycles_per_s"] == 1000.0
    assert body["rows"][0]["trace_name"] == "trace_a"
    assert body["rows"][0]["common_metrics_match"] is True
    assert body["rows"][0]["pycircuit_to_verilator_ratio"] == pytest.approx(2.0)
    assert body["rows"][0]["verilator_chisel_cycles_per_s"] == 400.0
    assert body["rows"][0]["record_count"] == 10


def test_log_page_mode(api) -> None:
    client, _settings, _repo, log_size = api
    body = client.get(
        f"/api/v1/tasks/{TASK_MAIN}/log", params={"page": 1, "lines": 100}
    ).json()
    assert body["path"] == "execution.log"
    assert body["size"] == log_size
    assert body["truncated"] is False
    assert body["totalLines"] == 250
    assert body["totalPages"] == 3
    assert body["page"] == 1
    assert body["startLine"] == 1
    assert len(body["lines"]) == 100
    assert body["lines"][0] == "line 1"

    last = client.get(
        f"/api/v1/tasks/{TASK_MAIN}/log", params={"page": "last", "lines": 100}
    ).json()
    assert last["page"] == 3
    assert len(last["lines"]) == 50
    assert last["lines"][-1] == "line 250"


def test_log_byte_range_mode(api) -> None:
    client, _settings, _repo, log_size = api
    body = client.get(
        f"/api/v1/tasks/{TASK_MAIN}/log", params={"offset": 0, "limit": 10}
    ).json()
    assert body["offset"] == 0
    assert body["size"] == log_size
    assert body["text"] == "line 1\nlin"
    assert body["nextOffset"] == 10
    assert body["eof"] is False

    tail = client.get(
        f"/api/v1/tasks/{TASK_MAIN}/log", params={"offset": log_size + 10}
    ).json()
    assert tail["text"] == ""
    assert tail["eof"] is True


def test_log_path_validation(api) -> None:
    client, _settings, _repo, _size = api
    assert client.get(
        f"/api/v1/tasks/{TASK_MAIN}/log", params={"path": "../secret.log"}
    ).status_code == 403
    assert client.get(
        f"/api/v1/tasks/{TASK_MAIN}/log", params={"path": "notes.bin"}
    ).status_code == 400
    assert client.get(
        f"/api/v1/tasks/{TASK_MAIN}/log", params={"path": "missing.log"}
    ).status_code == 404


def test_stats_pv(api) -> None:
    client, _settings, _repo, _size = api
    body = client.get("/api/v1/stats/pv", params={"baseline": "rocket"}).json()
    assert body["baseline"] == "rocket"
    assert body["total"] == 1
    assert len(body["points"]) == 1
    point = body["points"][0]
    assert point["task"] == TASK_MAIN
    assert point["pv"] == pytest.approx(2.0)
    assert point["branch"] == "main"


def test_stats_best(api) -> None:
    client, _settings, _repo, _size = api
    body = client.get("/api/v1/stats/best", params={"baseline": "rocket"}).json()
    assert body["available"] is True
    assert body["baseline"] == "rocket"
    assert body["total"] == 2
    assert body["tested"] == 1
    assert [entry["branch"] for entry in body["entries"]] == ["main", "feature/untested"]

    main = body["entries"][0]
    assert main["tested"] is True
    assert main["status"] == "pass"
    assert main["pycircuit"] == pytest.approx(2000.0)
    assert main["verilator"] == pytest.approx(1000.0)
    assert main["ratio"] == pytest.approx(2.0)
    assert main["matchN"] == 2
    assert main["rowN"] == 2
    assert main["mismatch"] is False
    assert main["taskDir"] == TASK_MAIN
    assert body["entries"][1]["tested"] is False


def test_stats_count(api) -> None:
    client, _settings, _repo, _size = api
    body = client.get("/api/v1/stats/count", params={"baseline": "rocket"}).json()
    assert body["counts"] == {"pass": 1, "running": 1}
    assert body["total"] == 2
    assert body["baseline"] == "rocket"

    other = client.get("/api/v1/stats/count", params={"baseline": "nope"}).json()
    assert other["counts"] == {}
    assert other["total"] == 0


def test_refs_and_baselines(api) -> None:
    client, _settings, _repo, _size = api
    refs = client.get("/api/v1/refs").json()
    assert refs["available"] is True
    assert {row["branch"]: row["sha"] for row in refs["branches"]} == {
        "main": SHA,
        "feature/untested": "0" * 40,
    }

    baselines = client.get("/api/v1/baselines").json()
    assert [row["id"] for row in baselines["baselines"]] == ["davinci", "rocket"]
    assert baselines["default"] == "rocket"


def test_cpp_settings_roundtrip(api) -> None:
    client, _settings, _repo, _size = api
    body = client.get("/api/v1/settings/cpp").json()
    assert body["cpp_params_source"] == "default"
    assert body["cpp_params_explicit"] == {}
    assert body["cpp_params"]["hierarchy"] == "flatten"
    assert body["cpp_params_default"]["logic_depth"] == 65535

    saved = client.put(
        "/api/v1/settings/cpp",
        json={"cpp_params": {"hierarchy": "hierarchical", "pch": False}},
    )
    assert saved.status_code == 200
    payload = saved.json()
    assert payload["ok"] is True
    assert payload["cpp_params"]["hierarchy"] == "hierarchical"
    assert payload["cpp_params"]["pch"] is False
    assert payload["cpp_params"]["logic_depth"] == 65535
    assert payload["cpp_params_explicit"] == {"hierarchy": "hierarchical", "pch": False}
    assert payload["cpp_params_source"] == "ui"
    assert client.get("/api/v1/settings/cpp").json()["cpp_params_source"] == "ui"

    invalid = client.put(
        "/api/v1/settings/cpp", json={"cpp_params": {"hierarchy": "wide"}}
    )
    assert invalid.status_code == 400
    assert invalid.json()["code"] == "bad_request"


def test_pipelines_roundtrip_and_conflict(api) -> None:
    client, _settings, _repo, _size = api
    body = client.get("/api/v1/pipelines").json()
    assert body["revision"] == "0"
    assert body["pipelines"]["perf"]["readonly"] is True
    assert body["pipelines"]["mt"]["enabled"] is True
    assert body["pipelines"]["mt"]["threads"] == [1, 0, 2, 4, 8]
    assert body["pipelines"]["backend"]["enabled"] is False

    saved = client.put(
        "/api/v1/pipelines",
        json={
            "expected_revision": "0",
            "pipelines": {
                "mt": {"patterns": ["^main$"], "threads": [1, 4], "timeout_s": 600}
            },
        },
    )
    assert saved.status_code == 200
    payload = saved.json()
    assert payload["ok"] is True
    assert payload["revision"] == "1"
    assert payload["pipelines"]["mt"]["patterns"] == ["^main$"]
    assert payload["pipelines"]["mt"]["threads"] == [1, 4]
    assert payload["pipelines"]["mt"]["timeout_s"] == 600

    stale = client.put(
        "/api/v1/pipelines",
        json={"expected_revision": "0", "pipelines": {"mt": {"threads": [2]}}},
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "conflict"
    assert stale.json()["revision"] == "1"

    invalid = client.put(
        "/api/v1/pipelines",
        json={"expected_revision": "1", "pipelines": {"mt": {"threads": []}}},
    )
    assert invalid.status_code == 400
    assert invalid.json()["code"] == "bad_request"


def test_pipelines_probe(api) -> None:
    client, _settings, _repo, _size = api
    assert (
        client.post(
            "/api/v1/pipelines/probe", json={"pipeline": "perf"}
        ).status_code
        == 400
    )

    backend = client.get("/api/v1/pipelines").json()["pipelines"]["backend"]
    backend.update(
        {"vivado_bin": "/nonexistent/vivado", "yosys_bin": "/nonexistent/yosys"}
    )
    saved = client.put(
        "/api/v1/pipelines",
        json={"expected_revision": "0", "pipelines": {"backend": backend}},
    )
    assert saved.status_code == 200

    probed = client.post("/api/v1/pipelines/probe", json={"pipeline": "backend"})
    assert probed.status_code == 200
    assert probed.json()["available"] is False
    assert (
        client.get("/api/v1/pipelines").json()["tools"]["backend"]["available"]
        is False
    )
