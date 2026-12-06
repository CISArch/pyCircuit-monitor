"""App factory smoke tests: health endpoint and SPA fallback."""

from pathlib import Path

from fastapi.testclient import TestClient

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


def test_health_ok(tmp_path: Path) -> None:
    client = TestClient(create_app(make_settings(tmp_path)))
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["queue"] == {}


def test_spa_reports_missing_build(tmp_path: Path) -> None:
    client = TestClient(create_app(make_settings(tmp_path)))
    response = client.get("/dashboard")
    assert response.status_code == 503
    assert response.json()["code"] == "frontend_not_built"


def test_unknown_api_route_is_404(tmp_path: Path) -> None:
    client = TestClient(create_app(make_settings(tmp_path)))
    assert client.get("/api/v1/nope").status_code == 404
