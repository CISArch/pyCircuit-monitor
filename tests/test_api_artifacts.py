"""API tests for cpp snapshot, diff, IR and artifact endpoints."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from monitor.api import ir as ir_api
from monitor.app import create_app
from monitor.settings import Settings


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


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(make_settings(tmp_path)))


def settings_of(client: TestClient) -> Settings:
    return client.app.state.settings


def add_task(client: TestClient, task_id: str, baseline: str = "rocket") -> None:
    client.app.state.repo.insert_task(
        task_id=task_id,
        delivery_id=task_id,
        pipeline="perf",
        baseline=baseline,
        branch="main",
        sha="deadbeef",
    )


def add_cpp_snapshot(
    client: TestClient, task_id: str, files: dict[str, str], module: str = "top"
) -> None:
    repo = client.app.state.repo
    root = settings_of(client).tasks_dir / task_id / "cpp" / "files"
    root.mkdir(parents=True)
    for rel, text in files.items():
        data = text.encode("utf-8")
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        repo.add_artifact(
            task_id,
            "cpp",
            rel,
            bytes_=len(data),
            sha1=hashlib.sha1(data).hexdigest(),
            meta={"module": module},
        )


def write_ir(client: TestClient, task_id: str, rel: str, text: str) -> Path:
    path = settings_of(client).tasks_dir / task_id / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def test_cpp_files_lists_artifacts(client: TestClient) -> None:
    add_task(client, "t1")
    add_cpp_snapshot(client, "t1", {"a.cpp": "int a;\n", "b.hpp": "int b;\n"})
    body = client.get("/api/v1/cpp/files", params={"task": "t1"}).json()
    assert body == {
        "available": True,
        "task": "t1",
        "module": "top",
        "totalBytes": 14,
        "files": [
            {"path": "a.cpp", "size": 7, "sha1": sha1("int a;\n")},
            {"path": "b.hpp", "size": 7, "sha1": sha1("int b;\n")},
        ],
    }


def test_cpp_files_without_snapshot(client: TestClient) -> None:
    add_task(client, "t2")
    body = client.get("/api/v1/cpp/files", params={"task": "t2"}).json()
    assert body == {"available": False, "task": "t2", "totalBytes": 0, "files": []}


def test_cpp_files_unknown_and_escaped_task(client: TestClient) -> None:
    missing = client.get("/api/v1/cpp/files", params={"task": "nope"})
    assert missing.status_code == 404
    assert missing.json()["code"] == "unknown_task"
    escaped = client.get("/api/v1/cpp/files", params={"task": "../evil"})
    assert escaped.status_code == 403
    assert escaped.json()["code"] == "forbidden"


def test_cpp_files_reads_legacy_index(client: TestClient) -> None:
    add_task(client, "t3")
    root = settings_of(client).tasks_dir / "t3" / "cpp"
    root.mkdir(parents=True)
    index = {
        "module": "legacy",
        "generated_at": "2026-01-02T03:04:05Z",
        "baseline": "rocket",
        "total_bytes": 3,
        "files": [{"path": "x.cpp", "size": 3, "sha1": "abc"}],
    }
    (root / "index.json").write_text(json.dumps(index), encoding="utf-8")
    body = client.get("/api/v1/cpp/files", params={"task": "t3"}).json()
    assert body == {
        "available": True,
        "task": "t3",
        "module": "legacy",
        "generatedAt": "2026-01-02T03:04:05Z",
        "totalBytes": 3,
        "files": [{"path": "x.cpp", "size": 3, "sha1": "abc"}],
    }


def test_cpp_files_prefers_artifacts_over_index(client: TestClient) -> None:
    add_task(client, "t4")
    add_cpp_snapshot(client, "t4", {"a.cpp": "artifact\n"})
    index = {
        "module": "legacy",
        "total_bytes": 999,
        "files": [{"path": "legacy.cpp", "size": 9, "sha1": "zzz"}],
    }
    (settings_of(client).tasks_dir / "t4" / "cpp" / "index.json").write_text(
        json.dumps(index), encoding="utf-8"
    )
    body = client.get("/api/v1/cpp/files", params={"task": "t4"}).json()
    assert body["module"] == "top"
    assert [item["path"] for item in body["files"]] == ["a.cpp"]
    assert body["totalBytes"] == len("artifact\n")


def test_cpp_diff_file_list(client: TestClient) -> None:
    add_task(client, "base")
    add_task(client, "target")
    add_cpp_snapshot(
        client,
        "base",
        {"same.cpp": "same\n", "changed.cpp": "old\n", "removed.cpp": "gone\n"},
    )
    add_cpp_snapshot(
        client,
        "target",
        {"same.cpp": "same\n", "changed.cpp": "new\n", "added.cpp": "new file\n"},
    )
    body = client.get(
        "/api/v1/cpp/diff", params={"base": "base", "target": "target"}
    ).json()
    assert body["base"] == {
        "task": "base",
        "baseline": "rocket",
        "available": True,
        "files": 3,
        "bytes": 14,
    }
    assert body["target"] == {
        "task": "target",
        "baseline": "rocket",
        "available": True,
        "files": 3,
        "bytes": 18,
    }
    assert body["summary"] == {"same": 1, "changed": 1, "added": 1, "removed": 1}
    assert body["files"] == [
        {"path": "added.cpp", "status": "added", "baseSize": 0, "targetSize": 9},
        {"path": "changed.cpp", "status": "changed", "baseSize": 4, "targetSize": 4},
        {"path": "removed.cpp", "status": "removed", "baseSize": 5, "targetSize": 0},
        {"path": "same.cpp", "status": "same", "baseSize": 5, "targetSize": 5},
    ]


def test_cpp_diff_cross_baseline_conflict(client: TestClient) -> None:
    add_task(client, "base", baseline="rocket")
    add_task(client, "other", baseline="ibex")
    add_cpp_snapshot(client, "base", {"a.cpp": "a\n"})
    add_cpp_snapshot(client, "other", {"a.cpp": "a\n"})
    response = client.get(
        "/api/v1/cpp/diff", params={"base": "base", "target": "other"}
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "baseline_mismatch"
    assert "跨 baseline 不可比较" in body["error"]


def test_cpp_diff_uses_directory_baseline_suffix(client: TestClient) -> None:
    repo = client.app.state.repo
    tasks = settings_of(client).tasks_dir
    for name in ("task-a--rocket", "task-b--ibex"):
        root = tasks / name / "cpp"
        root.mkdir(parents=True)
        (root / "index.json").write_text(
            json.dumps({"files": [{"path": "a.cpp", "size": 1, "sha1": "x"}]}),
            encoding="utf-8",
        )
    response = client.get(
        "/api/v1/cpp/diff", params={"base": "task-a--rocket", "target": "task-b--ibex"}
    )
    assert response.status_code == 409
    assert repo.get_task("task-a--rocket") is None


def test_cpp_diff_single_file_and_pages(client: TestClient) -> None:
    add_task(client, "base")
    add_task(client, "target")
    add_cpp_snapshot(
        client,
        "base",
        {"changed.cpp": "alpha\nb\ngamma\n", "same.cpp": "same\n"},
    )
    add_cpp_snapshot(
        client,
        "target",
        {"changed.cpp": "alpha\nx\ngamma\n", "same.cpp": "same\n"},
    )
    params = {"base": "base", "target": "target", "path": "changed.cpp"}
    body = client.get("/api/v1/cpp/diff", params=params).json()
    assert body == {
        "path": "changed.cpp",
        "status": "changed",
        "baseSize": 14,
        "targetSize": 14,
        "additions": 1,
        "deletions": 1,
        "truncated": False,
        "totalLines": 4,
        "offset": 0,
        "limit": 1200,
        "nextOffset": 4,
        "hasMore": False,
        "hunks": [
            {
                "oldStart": 1,
                "oldLines": 3,
                "newStart": 1,
                "newLines": 3,
                "lines": [
                    {"t": " ", "s": "alpha", "o": 1, "n": 1},
                    {"t": "-", "s": "b", "o": 2},
                    {"t": "+", "s": "x", "n": 2},
                    {"t": " ", "s": "gamma", "o": 3, "n": 3},
                ],
            }
        ],
    }
    first = client.get(
        "/api/v1/cpp/diff", params={**params, "limit": 2}
    ).json()
    assert (first["offset"], first["nextOffset"], first["hasMore"]) == (0, 3, True)
    assert first["hunks"] == [
        {
            "oldStart": 1,
            "oldLines": 2,
            "newStart": 1,
            "newLines": 2,
            "lines": [
                {"t": " ", "s": "alpha", "o": 1, "n": 1},
                {"t": "-", "s": "b", "o": 2},
                {"t": "+", "s": "x", "n": 2},
            ],
        }
    ]
    second = client.get(
        "/api/v1/cpp/diff", params={**params, "offset": 3, "limit": 2}
    ).json()
    assert (second["offset"], second["nextOffset"], second["hasMore"]) == (3, 4, False)
    assert second["hunks"] == [
        {
            "oldStart": 3,
            "oldLines": 1,
            "newStart": 3,
            "newLines": 1,
            "lines": [{"t": " ", "s": "gamma", "o": 3, "n": 3}],
        }
    ]


def test_cpp_diff_same_file_and_unknown_path(client: TestClient) -> None:
    add_task(client, "base")
    add_task(client, "target")
    add_cpp_snapshot(client, "base", {"same.cpp": "same\n"})
    add_cpp_snapshot(client, "target", {"same.cpp": "same\n"})
    body = client.get(
        "/api/v1/cpp/diff",
        params={"base": "base", "target": "target", "path": "same.cpp"},
    ).json()
    assert body == {
        "path": "same.cpp",
        "status": "same",
        "baseSize": 5,
        "targetSize": 5,
        "additions": 0,
        "deletions": 0,
        "truncated": False,
        "totalLines": 0,
        "offset": 0,
        "limit": 1200,
        "nextOffset": 0,
        "hasMore": False,
        "hunks": [],
    }
    missing = client.get(
        "/api/v1/cpp/diff",
        params={"base": "base", "target": "target", "path": "ghost.cpp"},
    )
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_in_index"


def test_cpp_diff_missing_stored_file(client: TestClient) -> None:
    add_task(client, "base")
    add_task(client, "target")
    repo = client.app.state.repo
    repo.add_artifact("base", "cpp", "gone.cpp", bytes_=4, sha1="a", meta={"module": "top"})
    add_cpp_snapshot(client, "target", {"gone.cpp": "new\n"})
    response = client.get(
        "/api/v1/cpp/diff",
        params={"base": "base", "target": "target", "path": "gone.cpp"},
    )
    assert response.status_code == 404
    assert response.json()["code"] == "file_missing"


def test_cpp_stats(client: TestClient) -> None:
    add_task(client, "base")
    add_task(client, "target")
    add_cpp_snapshot(
        client,
        "base",
        {"changed.cpp": "alpha\nb\ngamma\n", "same.cpp": "same\n"},
    )
    add_cpp_snapshot(
        client,
        "target",
        {"changed.cpp": "alpha\nx\ngamma\n", "same.cpp": "same\n"},
    )
    response = client.get(
        "/api/v1/cpp/stats",
        params=[
            ("base", "base"),
            ("target", "target"),
            ("paths", "changed.cpp"),
            ("paths", "changed.cpp"),
            ("paths", "same.cpp"),
            ("paths", "ghost.cpp"),
        ],
    )
    assert response.json() == {
        "files": [
            {"path": "changed.cpp", "additions": 1, "deletions": 1},
            {"path": "same.cpp", "status": "same", "additions": 0, "deletions": 0},
            {"path": "ghost.cpp", "error": "not in snapshot"},
        ]
    }


def test_ir_files_scan_task_tree(client: TestClient) -> None:
    add_task(client, "t1")
    write_ir(client, "t1", "pass_ir/0_initial.mlir", "func.func @top() { return }")
    write_ir(client, "t1", "pass_ir/sub/1_opt.mlir", "func.func @top() { return }")
    write_ir(client, "t1", "extra.mlir", "func.func @top() { return }")
    write_ir(client, "t1", "cpp/ignored.mlir", "func.func @top() { return }")
    body = client.get("/api/v1/ir/files", params={"task": "t1"}).json()
    assert body == {
        "files": [
            "extra.mlir",
            "pass_ir/0_initial.mlir",
            "pass_ir/sub/1_opt.mlir",
        ]
    }


def test_ir_files_unknown_task(client: TestClient) -> None:
    response = client.get("/api/v1/ir/files", params={"task": "nope"})
    assert response.status_code == 404
    assert response.json()["code"] == "unknown_task"


def test_ir_file_streams_json(monkeypatch: pytest.MonkeyPatch, client: TestClient) -> None:
    add_task(client, "t1")
    text = 'line1 "quoted" \\ back\nCJK 中文 🙂\ncontrol \x01 end\n'
    write_ir(client, "t1", "pass_ir/a.mlir", text)
    monkeypatch.setattr(ir_api, "CHUNK", 3)
    response = client.get(
        "/api/v1/ir/file", params={"task": "t1", "path": "pass_ir/a.mlir"}
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"path": "pass_ir/a.mlir", "text": text}


def test_ir_file_rejects_bad_paths_and_large_file(
    monkeypatch: pytest.MonkeyPatch, client: TestClient
) -> None:
    add_task(client, "t1")
    write_ir(client, "t1", "pass_ir/a.mlir", "x")
    escaped = client.get(
        "/api/v1/ir/file", params={"task": "t1", "path": "../a.mlir"}
    )
    assert escaped.status_code == 403
    not_mlir = client.get(
        "/api/v1/ir/file", params={"task": "t1", "path": "pass_ir/a.txt"}
    )
    assert not_mlir.status_code == 400
    assert not_mlir.json()["code"] == "not_mlir"
    missing = client.get(
        "/api/v1/ir/file", params={"task": "t1", "path": "pass_ir/none.mlir"}
    )
    assert missing.status_code == 404
    monkeypatch.setattr(ir_api, "MAX_BYTES", 0)
    too_large = client.get(
        "/api/v1/ir/file", params={"task": "t1", "path": "pass_ir/a.mlir"}
    )
    assert too_large.status_code == 413
    assert too_large.json()["code"] == "too_large"


def test_ir_file_head_clamps_length(client: TestClient) -> None:
    add_task(client, "t1")
    text = "0123456789\nabcdef"
    write_ir(client, "t1", "pass_ir/a.mlir", text)
    params = {"task": "t1", "path": "pass_ir/a.mlir"}

    def head(n: int | None) -> str:
        query = dict(params)
        if n is not None:
            query["n"] = n
        return client.get("/api/v1/ir/file/head", params=query).json()["text"]

    assert head(4) == "0123"
    assert head(None) == text
    assert head(0) == text
    assert head(99999) == text
    body = client.get("/api/v1/ir/file/head", params={**params, "n": 4}).json()
    assert body["path"] == "pass_ir/a.mlir"


def test_task_artifacts_endpoint(client: TestClient) -> None:
    add_task(client, "t1")
    add_cpp_snapshot(client, "t1", {"a.cpp": "int a;\n"})
    repo = client.app.state.repo
    repo.add_artifact("t1", "pass_ir", "pass_ir", meta={"files": 2})
    body = client.get("/api/v1/tasks/t1/artifacts").json()
    assert body["task"] == "t1"
    assert [item["rel_path"] for item in body["artifacts"]] == ["a.cpp", "pass_ir"]
    cpp = body["artifacts"][0]
    assert cpp["kind"] == "cpp"
    assert cpp["bytes"] == 7
    assert cpp["sha1"] == sha1("int a;\n")
    assert cpp["meta"] == {"module": "top"}
    filtered = client.get(
        "/api/v1/tasks/t1/artifacts", params={"kind": "pass_ir"}
    ).json()
    assert [item["rel_path"] for item in filtered["artifacts"]] == ["pass_ir"]
    missing = client.get("/api/v1/tasks/nope/artifacts")
    assert missing.status_code == 404
    assert missing.json()["code"] == "unknown_task"
