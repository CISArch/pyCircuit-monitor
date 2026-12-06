"""Bundle uploads: extraction safety, submission and cleanup."""

from __future__ import annotations

import io
from pathlib import Path
import zipfile

from fastapi.testclient import TestClient

from monitor.api import submit as submit_module
from monitor.api.uploads import cleanup_uploads
from monitor.app import create_app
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
        upload_dir=data / "uploads",
        upload_max_mb=10,
    )
    values.update(overrides)
    return Settings(**values)


def make_zip(entries: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name, content in entries.items():
            bundle.writestr(name, content)
    return buffer.getvalue()


TREE = {
    "pycircuit/compiler/frontend/__init__.py": "",
    "pycircuit/flows/scripts/pyc": "#!/bin/sh\n",
    "pycircuit/README.md": "x",
}


def seed_baseline(app) -> None:
    app.state.repo.upsert_baseline("rocket", "/tmp/rocket", capabilities={"mode": "program"})
    app.state.repo.set_setting("baselines:default", "rocket")


def test_upload_accepts_pycircuit_tree(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    seed_baseline(app)
    client = TestClient(app)
    response = client.post(
        "/api/v1/uploads",
        files={"file": ("tree.zip", make_zip(TREE), "application/zip")},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["tree"] is True and body["file_count"] == 3
    assert len(body["sha256"]) == 64
    upload_id = body["upload_id"]
    tree = app.state.settings.upload_dir / upload_id / "tree"
    assert (tree / "compiler" / "frontend").is_dir()
    assert client.get("/api/v1/uploads/" + upload_id).status_code == 200


def test_upload_rejects_path_traversal(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    client = TestClient(app)
    payload = make_zip({"../evil.txt": "x"})
    response = client.post(
        "/api/v1/uploads", files={"file": ("x.zip", payload, "application/zip")}
    )
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_archive"


def test_upload_rejects_non_pycircuit_tree(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    client = TestClient(app)
    payload = make_zip({"readme.txt": "x"})
    response = client.post(
        "/api/v1/uploads", files={"file": ("x.zip", payload, "application/zip")}
    )
    assert response.status_code == 422
    assert "compiler/frontend" in response.json()["error"]


def test_upload_too_large(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path, upload_max_mb=1))
    client = TestClient(app)
    payload = make_zip({"big.bin": "x" * (2 * 1024 * 1024)})
    response = client.post(
        "/api/v1/uploads", files={"file": ("big.zip", payload, "application/zip")}
    )
    assert response.status_code == 413
    assert response.json()["code"] == "too_large"


def test_submit_with_upload_id_queues_local_task(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    seed_baseline(app)
    client = TestClient(app)
    body = client.post(
        "/api/v1/uploads",
        files={"file": ("tree.zip", make_zip(TREE), "application/zip")},
    ).json()
    response = client.post(
        "/api/v1/tasks",
        json={"upload_id": body["upload_id"], "pipelines": ["perf"]},
    )
    assert response.status_code == 200
    task = Repo(app.state.settings.state_db).get_task(response.json()["tasks"][0]["task_id"])
    assert task is not None
    assert task["kind"] == "upload"
    assert task["source"]["kind"] == "upload"
    assert task["source"]["local_path"].endswith("tree")
    assert task["branch"].startswith("upload:")


def test_submit_requires_exactly_one_source(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    seed_baseline(app)
    client = TestClient(app)
    assert client.post("/api/v1/tasks", json={}).status_code == 400
    both = client.post(
        "/api/v1/tasks", json={"commit": "main", "upload_id": "abc"}
    )
    assert both.status_code == 400
    assert both.json()["code"] == "bad_request"


def test_delete_upload_rejects_in_use(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    seed_baseline(app)
    client = TestClient(app)
    upload = client.post(
        "/api/v1/uploads",
        files={"file": ("tree.zip", make_zip(TREE), "application/zip")},
    ).json()
    client.post("/api/v1/tasks", json={"upload_id": upload["upload_id"]})
    response = client.delete("/api/v1/uploads/" + upload["upload_id"])
    assert response.status_code == 409
    assert response.json()["code"] == "upload_in_use"


def test_cleanup_expired_uploads(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, upload_ttl_hours=0)
    settings.ensure_dirs()
    repo = Repo(settings.state_db)
    app = create_app(settings)
    client = TestClient(app)
    upload = client.post(
        "/api/v1/uploads",
        files={"file": ("tree.zip", make_zip(TREE), "application/zip")},
    ).json()
    assert cleanup_uploads(settings, repo) == 1
    assert not (settings.upload_dir / upload["upload_id"]).exists()
    assert repo.get_upload(upload["upload_id"]) is None