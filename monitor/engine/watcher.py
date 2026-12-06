"""Poll GitHub branch heads and enqueue perf tasks for changed branches.

This replaces the old poller's Store-backed snapshot logic with the Repo API:
the first successful poll only seeds refs (no tasks), later SHA changes queue
one perf task per auto baseline.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import threading
from typing import Any

from ..settings import Settings
from ..store.repo import Repo

_REMOTE_TIMEOUT_S = 60


class Watcher:
    def __init__(
        self,
        settings: Settings,
        repo: Repo,
        *,
        interval: int | None = None,
    ):
        self.settings = settings
        self.repo = repo
        self.interval = int(interval or settings.poll_interval_s)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._loop, name="monitor-poller", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:
                pass
            self._stop.wait(self.interval)

    def _auto_baselines(self) -> tuple[str, ...]:
        if self.settings.auto_baselines:
            return self.settings.auto_baselines
        stored = self.repo.get_setting("baselines:auto") or ""
        values = tuple(part.strip() for part in stored.split(",") if part.strip())
        return values or ("rocket",)

    def _ls_remote(self) -> dict[str, str]:
        url = "https://github.com/" + self.settings.github_repo + ".git"
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        done = subprocess.run(
            ["git", "ls-remote", "--heads", url],
            capture_output=True,
            text=True,
            timeout=_REMOTE_TIMEOUT_S,
            env=env,
        )
        if done.returncode != 0:
            raise RuntimeError("git ls-remote failed")
        refs: dict[str, str] = {}
        for line in done.stdout.splitlines():
            parts = line.split()
            if len(parts) != 2:
                continue
            sha, ref = parts
            if ref.startswith("refs/heads/") and len(sha) == 40:
                refs[ref[len("refs/heads/"):]] = sha
        return refs

    def poll_once(self) -> dict[str, Any]:
        refs = self._ls_remote()
        previous = {row["branch"]: row["sha"] for row in self.repo.list_refs()}
        if not previous:
            self.repo.replace_refs(refs)
            return {"seeded": len(refs), "changed": 0, "queued": 0}
        changed = [
            (branch, sha)
            for branch, sha in refs.items()
            if previous.get(branch) != sha
        ]
        queued = 0
        for branch, sha in changed:
            for baseline in self._auto_baselines():
                delivery = "auto:" + baseline + ":" + branch + ":" + sha
                try:
                    task_id = self.repo.insert_task(
                        delivery_id=delivery,
                        pipeline="perf",
                        baseline=baseline,
                        branch=branch,
                        sha=sha,
                        kind="git",
                        commit_url=(
                            "https://github.com/"
                            + self.settings.github_repo
                            + "/commit/"
                            + sha
                        ),
                        source={"kind": "auto"},
                    )
                except sqlite3.IntegrityError:
                    continue
                self.repo.add_event(
                    task_id, "queued", {"pipeline": "perf", "baseline": baseline}
                )
                queued += 1
        self.repo.replace_refs(refs)
        return {"seeded": 0, "changed": len(changed), "queued": queued}
