"""Periodic discovery of all remote pycircuit branch heads."""

from __future__ import annotations

from collections.abc import Callable
import logging
import os
import subprocess
import threading
import time

from .config import Config
from .security import log_tail
from .store import SnapshotResult, Store


LOGGER = logging.getLogger("auto_perf")
_REMOTE_RETRIES = 10
_REMOTE_ATTEMPTS = _REMOTE_RETRIES + 1
_REMOTE_RETRY_DELAY_S = 5


class PollError(RuntimeError):
    """A remote snapshot could not be obtained safely."""


def parse_ls_remote(output: str) -> dict[str, str]:
    """Parse strict `git ls-remote --heads` output into branch SHA values."""

    refs: dict[str, str] = {}
    for number, raw_line in enumerate(output.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        fields = line.split()
        if len(fields) != 2:
            raise PollError(f"invalid ls-remote line {number}")
        sha, ref = fields
        if (
            len(sha) != 40
            or any(character not in "0123456789abcdefABCDEF" for character in sha)
            or not ref.startswith("refs/heads/")
        ):
            raise PollError(f"invalid remote head on line {number}")
        branch = ref.removeprefix("refs/heads/")
        if not branch or branch in refs:
            raise PollError(f"duplicate or empty branch on line {number}")
        refs[branch] = sha.lower()
    if not refs:
        raise PollError("remote returned no branch heads")
    return refs


def _list_remote_branches_once(config: Config) -> dict[str, str]:
    """Perform one complete, validated remote branch query."""

    url = f"https://github.com/{config.github_repo}.git"
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        process = subprocess.run(
            ["git", "ls-remote", "--heads", url],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            timeout=config.poll_timeout_s,
        )
    except subprocess.TimeoutExpired as exc:
        raise PollError("git ls-remote timed out") from exc
    except OSError as exc:
        raise PollError(f"could not start git: {type(exc).__name__}") from exc
    if process.returncode != 0:
        raise PollError(
            f"git ls-remote failed: {log_tail(process.stdout, limit=500)}"
        )
    return parse_ls_remote(process.stdout)


def list_remote_branches(config: Config) -> dict[str, str]:
    """Fetch remote heads, retrying transient or incomplete queries ten times."""

    for attempt in range(1, _REMOTE_ATTEMPTS + 1):
        try:
            return _list_remote_branches_once(config)
        except PollError as exc:
            if attempt == _REMOTE_ATTEMPTS:
                raise
            LOGGER.warning(
                "remote branch poll attempt %s/%s failed: %s; retrying in %ss",
                attempt,
                _REMOTE_ATTEMPTS,
                exc,
                _REMOTE_RETRY_DELAY_S,
            )
            time.sleep(_REMOTE_RETRY_DELAY_S)
    raise AssertionError("unreachable")


class Poller:
    """Compare remote heads on an interval and wake the task worker."""

    def __init__(
        self,
        config: Config,
        store: Store,
        wake_worker: Callable[[], None],
        notify_changes: Callable[[str], None] | None = None,
        pipelines_for: Callable[[str, str], tuple[str, ...]] | None = None,
    ):
        self.config = config
        self.store = store
        self.wake_worker = wake_worker
        self.notify_changes = notify_changes
        self.pipelines_for = pipelines_for

    def _baselines(self) -> tuple[str, ...]:
        return tuple(self.config.auto_baselines) or (self.config.baseline,)

    def poll_once(self) -> SnapshotResult:
        """Apply one complete remote snapshot and wake for queued changes."""

        previous = self.store.remote_refs()
        refs = list_remote_branches(self.config)
        result = self.store.apply_remote_snapshot(
            refs,
            github_repo=self.config.github_repo,
            pipelines_for=self.pipelines_for,
            baselines=self._baselines(),
        )
        if result.seeded:
            LOGGER.info("seeded %s remote branches; no tasks queued", len(refs))
        else:
            LOGGER.info(
                "polled %s branches: changed=%s deleted=%s queued=%s by_pipeline=%s",
                len(refs),
                len(result.changed),
                len(result.deleted),
                result.queued,
                result.queued_by_pipeline or {},
            )
        if result.changed and self.notify_changes is not None:
            lines = ["发现 pycircuit 分支更新："]
            for branch in result.changed:
                old_sha = previous.get(branch)
                targets: list[str] = []
                for baseline in self._baselines():
                    selected = (
                        self.pipelines_for(branch, baseline)
                        if self.pipelines_for is not None
                        else ("perf",)
                    )
                    extra = "".join(
                        f" +{name}" for name in selected if name != "perf"
                    )
                    targets.append(f"`{baseline}`{extra}")
                joined = "、".join(targets)
                if old_sha is None:
                    lines.append(
                        f"- 新分支 `{branch}`：`{refs[branch][:8]}`，"
                        f"已加入测试队列（{joined}）"
                    )
                else:
                    lines.append(
                        f"- `{branch}`：`{old_sha[:8]}` -> "
                        f"`{refs[branch][:8]}`，已加入测试队列（{joined}）"
                    )
            try:
                self.notify_changes("\n".join(lines))
            except Exception as exc:
                LOGGER.error(
                    "branch update notification failed: %s", type(exc).__name__
                )
        if result.queued:
            self.wake_worker()
        return result

    def run(self, stop_event: threading.Event) -> None:
        """Poll immediately, then every configured interval until stopped."""

        while not stop_event.is_set():
            try:
                self.poll_once()
            except PollError as exc:
                LOGGER.error("remote branch poll failed: %s", exc)
            stop_event.wait(self.config.poll_interval_s)
