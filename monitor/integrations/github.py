from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import re
import subprocess
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ..settings import Settings

API_URL = "https://api.github.com"
PAGE_SIZE = 100
MAX_PAGES = 10
TIMEOUT_S = 20
CACHE_TTL_S = 300
FAIL_TTL_S = 30
TOKEN_TTL_S = 3600

_NEXT_LINK = re.compile(r'<([^>]+)>;\s*rel="next"')
_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, float, dict[str, Any]]] = {}
_TOKEN_LOCK = threading.Lock()
_TOKEN: dict[str, Any] = {"value": "", "at": 0.0}


def _token_from_git() -> str:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        done = subprocess.run(
            ["git", "credential", "fill"],
            input="protocol=https\nhost=github.com\n\n",
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if done.returncode != 0:
        return ""
    for line in done.stdout.splitlines():
        key, sep, value = line.partition("=")
        if sep and key == "password" and value.strip():
            return value.strip()
    return ""


def _github_token(settings: Settings) -> str:
    if settings.github_token:
        return settings.github_token
    with _TOKEN_LOCK:
        if _TOKEN["value"] and time.monotonic() - _TOKEN["at"] < TOKEN_TTL_S:
            return _TOKEN["value"]
        if not _TOKEN["value"] and time.monotonic() - _TOKEN["at"] < TOKEN_TTL_S:
            return ""
        _TOKEN["value"] = _token_from_git()
        _TOKEN["at"] = time.monotonic()
        return _TOKEN["value"]


def _drop_token() -> None:
    with _TOKEN_LOCK:
        _TOKEN["value"] = ""
        _TOKEN["at"] = time.monotonic()


def _fetch(url: str, token: str) -> tuple[Any, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "pycircuit-monitor",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    with urlopen(Request(url, headers=headers), timeout=TIMEOUT_S) as response:
        payload = json.loads(response.read().decode("utf-8"))
        return payload, response.headers.get("Link") or ""


def _list_pages(repo: str, token: str) -> list[dict[str, Any]]:
    url = f"{API_URL}/repos/{repo}/pulls?state=all&per_page={PAGE_SIZE}"
    items: list[dict[str, Any]] = []
    for _page in range(MAX_PAGES):
        payload, link = _fetch(url, token)
        if not isinstance(payload, list):
            raise ValueError("unexpected pulls payload")
        items.extend(item for item in payload if isinstance(item, dict))
        match = _NEXT_LINK.search(link)
        if not match:
            break
        url = match.group(1)
    return items


def _normalize(item: dict[str, Any], repo: str) -> dict[str, Any] | None:
    number = item.get("number")
    head = item.get("head") if isinstance(item.get("head"), dict) else {}
    branch = head.get("ref")
    if isinstance(number, bool) or not isinstance(number, int):
        return None
    if not isinstance(branch, str) or not branch:
        return None
    url = item.get("html_url")
    if not isinstance(url, str) or not url.startswith("https://"):
        url = f"https://github.com/{repo}/pull/{number}"
    created_at = item.get("created_at")
    closed_at = item.get("closed_at")
    return {
        "number": number,
        "branch": branch,
        "sha": str(head.get("sha") or "").lower(),
        "state": "open" if item.get("state") == "open" else "closed",
        "merged": bool(item.get("merged_at")),
        "title": str(item.get("title") or ""),
        "url": url,
        "createdAt": created_at if isinstance(created_at, str) else None,
        "closedAt": closed_at if isinstance(closed_at, str) else None,
    }


def _unavailable(repo: str, error: str) -> dict[str, Any]:
    return {
        "available": False,
        "repo": repo,
        "pulls": [],
        "fetchedAt": None,
        "error": error[:200],
    }


def _refresh(repo: str, settings: Settings) -> dict[str, Any]:
    token = _github_token(settings)
    try:
        try:
            items = _list_pages(repo, token)
        except HTTPError as exc:
            if token and exc.code in (401, 403):
                _drop_token()
                items = _list_pages(repo, "")
            else:
                raise
    except HTTPError as exc:
        return _unavailable(repo, f"github http {exc.code}")
    except (URLError, OSError, ValueError) as exc:
        return _unavailable(repo, f"{type(exc).__name__}: {exc}")
    pulls = [
        pull for pull in (_normalize(item, repo) for item in items) if pull is not None
    ]
    return {
        "available": True,
        "repo": repo,
        "pulls": pulls,
        "fetchedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "error": None,
    }


def list_pulls(settings: Settings, *, force: bool = False) -> dict[str, Any]:
    repo = settings.github_repo.strip().strip("/")
    now = time.monotonic()
    with _LOCK:
        cached = _CACHE.get(repo)
        if not force and cached is not None and now - cached[0] < cached[1]:
            return cached[2]
        value = _refresh(repo, settings)
        if not value["available"] and cached is not None:
            value = cached[2]
        ttl = CACHE_TTL_S if value["available"] else FAIL_TTL_S
        _CACHE[repo] = (now, ttl, value)
        return value
