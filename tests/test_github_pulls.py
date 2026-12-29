from __future__ import annotations

from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest
from fastapi.testclient import TestClient

from monitor.integrations import github
from monitor.app import create_app
from monitor.settings import Settings

REPO = "org/repo"
SHA_A = "a" * 40
SHA_B = "b" * 40
NEXT = f'<https://api.github.com/repos/{REPO}/pulls?state=all&per_page=100&page=2>; rel="next"'


def make_settings(tmp_path: Path, **overrides) -> Settings:
    data = tmp_path / "data"
    fields = dict(
        root=Path(__file__).resolve().parents[1],
        data_dir=data,
        state_db=data / "state.db",
        tasks_dir=data / "tasks",
        work_dir=data / "work",
        frontend_dist=tmp_path / "dist",
        github_repo=REPO,
    )
    fields.update(overrides)
    return Settings(**fields)


def _item(
    number: int,
    branch: str,
    sha: str,
    state: str = "open",
    merged_at=None,
    closed_at=None,
):
    return {
        "number": number,
        "state": state,
        "title": f"pr {number}",
        "merged_at": merged_at,
        "created_at": "2026-11-01T00:00:00Z",
        "closed_at": closed_at,
        "html_url": f"https://github.com/{REPO}/pull/{number}",
        "head": {"ref": branch, "sha": sha},
    }


@pytest.fixture()
def calls(monkeypatch):
    seen: list[tuple[str, str]] = []

    def fake_fetch(url: str, token: str):
        seen.append((url, token))
        if "page=2" in url:
            return [_item(7, "feat/b", SHA_B, "closed", "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z")], ""
        return [_item(5, "feat/a", SHA_A)], NEXT

    monkeypatch.setattr(github, "_fetch", fake_fetch)
    monkeypatch.setattr(github, "_token_from_git", lambda: "")
    github._CACHE.clear()
    github._TOKEN.update(value="", at=0.0)
    return seen


def test_lists_all_pages_and_normalizes(tmp_path: Path, calls) -> None:
    body = github.list_pulls(make_settings(tmp_path))
    assert body["available"] is True
    assert body["repo"] == REPO
    assert body["error"] is None
    assert [pull["number"] for pull in body["pulls"]] == [5, 7]
    assert [url for url, _token in calls] == [
        f"https://api.github.com/repos/{REPO}/pulls?state=all&per_page=100",
        f"https://api.github.com/repos/{REPO}/pulls?state=all&per_page=100&page=2",
    ]
    opened, merged = body["pulls"]
    assert opened == {
        "number": 5,
        "branch": "feat/a",
        "sha": SHA_A,
        "state": "open",
        "merged": False,
        "title": "pr 5",
        "url": f"https://github.com/{REPO}/pull/5",
        "createdAt": "2026-11-01T00:00:00Z",
        "closedAt": None,
    }
    assert merged["state"] == "closed"
    assert merged["merged"] is True
    assert merged["closedAt"] == "2026-12-01T00:00:00Z"


def test_cache_hit_and_force(tmp_path: Path, calls) -> None:
    settings = make_settings(tmp_path)
    github.list_pulls(settings)
    github.list_pulls(settings)
    assert len(calls) == 2
    github.list_pulls(settings, force=True)
    assert len(calls) == 4


def test_env_token_wins_over_git(tmp_path: Path, calls, monkeypatch) -> None:
    monkeypatch.setattr(github, "_token_from_git", lambda: "git-token")
    github.list_pulls(make_settings(tmp_path, github_token="env-token"))
    assert {token for _url, token in calls} == {"env-token"}


def test_git_credential_token(tmp_path: Path, calls, monkeypatch) -> None:
    monkeypatch.setattr(github, "_token_from_git", lambda: "git-token")
    github.list_pulls(make_settings(tmp_path))
    github.list_pulls(make_settings(tmp_path), force=True)
    assert {token for _url, token in calls} == {"git-token"}


def test_token_dropped_and_retried_anonymously(tmp_path: Path, calls, monkeypatch) -> None:
    def fake_fetch(url: str, token: str):
        calls.append((url, token))
        if token:
            raise HTTPError(url, 401, "Unauthorized", None, None)
        return [_item(9, "feat/c", SHA_A)], ""

    monkeypatch.setattr(github, "_fetch", fake_fetch)
    body = github.list_pulls(make_settings(tmp_path, github_token="bad-token"))
    assert body["available"] is True
    assert [pull["number"] for pull in body["pulls"]] == [9]
    assert [token for _url, token in calls] == ["bad-token", ""]


def test_http_error_is_unavailable(tmp_path: Path, calls, monkeypatch) -> None:
    def fake_fetch(url: str, token: str):
        raise HTTPError(url, 404, "Not Found", None, None)

    monkeypatch.setattr(github, "_fetch", fake_fetch)
    body = github.list_pulls(make_settings(tmp_path))
    assert body == {
        "available": False,
        "repo": REPO,
        "pulls": [],
        "fetchedAt": None,
        "error": "github http 404",
    }


def test_network_error_keeps_stale_list(tmp_path: Path, calls, monkeypatch) -> None:
    settings = make_settings(tmp_path)
    fresh = github.list_pulls(settings)
    assert fresh["available"] is True

    def fake_fetch(url: str, token: str):
        raise URLError("proxy down")

    monkeypatch.setattr(github, "_fetch", fake_fetch)
    stale = github.list_pulls(settings, force=True)
    assert stale is fresh


def test_network_error_without_cache(tmp_path: Path, calls, monkeypatch) -> None:
    def fake_fetch(url: str, token: str):
        raise URLError("proxy down")

    monkeypatch.setattr(github, "_fetch", fake_fetch)
    body = github.list_pulls(make_settings(tmp_path))
    assert body["available"] is False
    assert body["pulls"] == []
    assert "URLError" in body["error"]


def test_skips_entries_without_branch(tmp_path: Path, calls, monkeypatch) -> None:
    def fake_fetch(url: str, token: str):
        return [_item(1, "", SHA_A), {"number": "x", "head": {}}, _item(2, "feat/a", SHA_A)], ""

    monkeypatch.setattr(github, "_fetch", fake_fetch)
    body = github.list_pulls(make_settings(tmp_path))
    assert [pull["number"] for pull in body["pulls"]] == [2]


def test_settings_read_token_from_env(monkeypatch) -> None:
    monkeypatch.setenv("MONITOR_GITHUB_TOKEN", "  secret  ")
    assert Settings.from_env().github_token == "secret"
    monkeypatch.delenv("MONITOR_GITHUB_TOKEN")
    assert Settings.from_env().github_token == ""


def test_pulls_endpoint(tmp_path: Path, calls) -> None:
    app = create_app(make_settings(tmp_path))
    client = TestClient(app)
    response = client.get("/api/v1/pulls")
    assert response.status_code == 200
    body = response.json()
    assert body["available"] is True
    assert body["repo"] == REPO
    assert [pull["branch"] for pull in body["pulls"]] == ["feat/a", "feat/b"]
    assert client.get("/api/v1/pulls").json() is not None
    assert len(calls) == 2
