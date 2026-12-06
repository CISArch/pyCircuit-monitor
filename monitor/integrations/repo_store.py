"""Store adapter for the Feishu command processor.

The processor predates the Repo layer; this adapter implements the small
Store surface it uses on top of the SQLite repository.
"""

from __future__ import annotations

from typing import Any

from ..store.repo import Repo

_FINAL = {"pass", "partial", "fail", "timeout"}
_STATUSES = ("pending", "running", "pass", "partial", "fail", "timeout")


class RepoStore:
    def __init__(self, repo: Repo):
        self.repo = repo

    def save_setting(self, key: str, value: str) -> None:
        self.repo.set_setting(str(key), str(value))

    def remote_refs(self) -> dict[str, str]:
        return {row["branch"]: row["sha"] for row in self.repo.list_refs()}

    def counts(self) -> dict[str, int]:
        counts = {status: 0 for status in _STATUSES}
        counts.update(self.repo.status_counts())
        return counts

    def active_tasks(self) -> list[dict[str, Any]]:
        return self.repo.queue_rows()

    def recent_finished(
        self, limit: int = 10, baseline: str | None = None
    ) -> list[dict[str, Any]]:
        items, _ = self.repo.list_tasks(baseline=baseline or None, limit=limit * 4)
        return [item for item in items if item["status"] in _FINAL][:limit]

    def latest_finished(
        self, branch: str, sha: str, *, baseline: str | None = None
    ) -> dict[str, Any] | None:
        items, _ = self.repo.list_tasks(
            branch=branch, baseline=baseline or None, limit=200
        )
        for item in items:
            if item["sha"] == sha and item["status"] in _FINAL:
                return item
        return None

    def enqueue(
        self,
        *,
        delivery_id: str,
        branch: str,
        sha: str,
        github_repo: str = "",
        params: dict[str, Any] | None = None,
        pipeline: str = "perf",
        baseline: str = "davinci",
    ) -> bool:
        if self.repo.get_by_delivery(delivery_id) is not None:
            return False
        commit_url = ""
        if github_repo and sha:
            commit_url = "https://github.com/" + github_repo + "/commit/" + sha
        self.repo.insert_task(
            delivery_id=delivery_id,
            pipeline=pipeline,
            baseline=baseline,
            branch=branch,
            sha=sha,
            kind="git",
            commit_url=commit_url,
            params=params or {},
            source={"kind": "feishu"},
        )
        return True
