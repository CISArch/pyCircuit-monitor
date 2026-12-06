"""Resolution and durable queuing of Feishu performance-test commands."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
from typing import Any

from ..engine import baselines
from ..engine import pipelines
from ..engine.config import Config
from .feishu import (
    _average_metrics,
    build_branch_best_markdown,
    build_help_markdown,
    build_history_markdown,
    build_status_markdown,
)
from .poller import PollError, list_remote_branches
from ..engine.security import log_tail


_HEX_PREFIX = re.compile(r"^[0-9a-fA-F]{7,40}$")
_MENTION = re.compile(r"<at\b[^>]*>.*?</at>|@_user_\d+", re.IGNORECASE)
_VISIBLE_MENTION = re.compile(r"^@\S+\s*")
_COMMAND = re.compile(r"^(?:run|test|perf|测试|运行|执行)\s+", re.IGNORECASE)
_HISTORY = frozenset({"历史", "history"})
_BEST = frozenset({"最佳", "best", "branchbest", "分支最佳"})
_STATUS = frozenset({"状态", "status"})
_HISTORY_LIMIT = 100
_HELP = frozenset({"help", "帮助"})
_MIRROR_LOCK = threading.Lock()
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PARAM_USAGE = (
    "手动参数示例：`@机器人 test ldz/exp/para-instances-pr "
    "--cpp-parallel-instances=4`"
)


class ParamError(ValueError):
    """Manual test parameters were malformed or not allowed."""


def parse_params(tokens: list[str]) -> dict[str, Any]:
    """Split tokens after the target into pycc flags and runtime env vars.

    ``-flag[=value]`` is forwarded to the C++ pycc invocation; ``NAME=value``
    is exported to the matrix run (generation + replay). No allowlist: any
    flag or variable is accepted (tokens are never passed through a shell).
    """

    flags: list[str] = []
    env: dict[str, str] = {}
    for raw in tokens:
        token = raw.replace("\u2014", "--").replace("\u2013", "--")
        if token.startswith("-"):
            if token not in flags:
                flags.append(token)
            continue
        name, sep, value = token.partition("=")
        if not sep or not _ENV_NAME.fullmatch(name):
            raise ParamError(
                f"无法识别参数 `{raw}`：环境变量写成 `NAME=值`，"
                f"pycc 旗标以 `-` 开头。{PARAM_USAGE}"
            )
        env[name] = value
    return {"pycc_args": flags, "env": env}


def params_label(params: dict[str, Any]) -> str:
    """Stable short text, used in the branch label and replies."""

    parts = list(params.get("pycc_args", []))
    parts += [f"{k}={v}" for k, v in sorted(params.get("env", {}).items())]
    return " ".join(parts)


@dataclass(frozen=True)
class ResolvedTarget:
    """One exact commit selected by a branch name or commit prefix."""

    label: str
    sha: str
    source: str


class ResolutionError(RuntimeError):
    """A user target could not be resolved safely and uniquely."""


def normalize_command(text: str) -> str:
    """Remove bot mentions and an optional command verb."""

    value = _MENTION.sub(" ", text).strip()
    value = _VISIBLE_MENTION.sub("", value).strip()
    return _COMMAND.sub("", value).strip()


def _branch_choices(refs: dict[str, str]) -> str:
    lines = ["可选分支（当前 HEAD）："]
    lines.extend(f"- `{name}` (`{sha[:8]}`)" for name, sha in sorted(refs.items()))
    return "\n".join(lines)


def _git(
    command: list[str], *, cwd: Path, timeout_s: int
) -> tuple[int, str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        process = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired as exc:
        raise ResolutionError("同步 GitHub commit 历史超时，请稍后重试。") from exc
    except OSError as exc:
        raise ResolutionError(f"无法启动 git：{type(exc).__name__}") from exc
    return process.returncode, process.stdout


def _sync_mirror(config: Config) -> None:
    cache = config.commit_cache
    cache.parent.mkdir(parents=True, exist_ok=True)
    clone_url = f"https://github.com/{config.github_repo}.git"
    if not cache.is_dir():
        temporary = cache.with_name(f"{cache.name}.tmp-{os.getpid()}")
        shutil.rmtree(temporary, ignore_errors=True)
        code, output = _git(
            [
                "git",
                "clone",
                "--mirror",
                "--filter=blob:none",
                clone_url,
                str(temporary),
            ],
            cwd=cache.parent,
            timeout_s=max(config.poll_timeout_s, 300),
        )
        if code != 0:
            shutil.rmtree(temporary, ignore_errors=True)
            raise ResolutionError(
                f"同步 GitHub commit 历史失败：{log_tail(output, limit=300)}"
            )
        temporary.replace(cache)
        return
    code, output = _git(
        ["git", "remote", "update", "--prune"],
        cwd=cache,
        timeout_s=max(config.poll_timeout_s, 300),
    )
    if code != 0:
        raise ResolutionError(
            f"更新 GitHub commit 历史失败：{log_tail(output, limit=300)}"
        )


def _resolve_commit_prefix(prefix: str, config: Config) -> str:
    with _MIRROR_LOCK:
        _sync_mirror(config)
        code, output = _git(
            ["git", "rev-parse", "--verify", f"{prefix}^{{commit}}"],
            cwd=config.commit_cache,
            timeout_s=30,
        )
    sha = output.strip().splitlines()[0] if code == 0 and output.strip() else ""
    if len(sha) != 40 or any(character not in "0123456789abcdef" for character in sha.lower()):
        raise ResolutionError("commit 前缀不存在或不唯一。")
    return sha.lower()


def resolve_target(
    query: str, refs: dict[str, str], config: Config
) -> ResolvedTarget:
    """Resolve an exact branch first, otherwise a unique commit prefix."""

    if query in refs:
        return ResolvedTarget(query, refs[query], "branch")
    if not _HEX_PREFIX.fullmatch(query):
        raise ResolutionError(
            f"未找到分支 `{query}`。commit ID 前缀至少需要 7 位十六进制字符。\n"
            f"{_branch_choices(refs)}"
        )
    try:
        sha = _resolve_commit_prefix(query.lower(), config)
    except ResolutionError as exc:
        raise ResolutionError(f"{exc}\n{_branch_choices(refs)}") from exc
    return ResolvedTarget(f"commit/{sha[:8]}", sha, "commit")


class CommandProcessor:
    """Turn one normalized Feishu message into a queued task and reply text."""

    def __init__(
        self,
        config: Config,
        store: Any,
        wake_worker: Callable[[], None],
        pipelines_for: Callable[[str], tuple[str, ...]] | None = None,
    ):
        self.config = config
        self.store = store
        self.wake_worker = wake_worker
        self.pipelines_for = pipelines_for

    def _baseline_arg(self, tokens: list[str]) -> tuple[str, str]:
        """Resolve an optional baseline argument for history/best commands."""

        name = self.config.baseline
        if not tokens:
            return name, ""
        candidate = tokens[0].strip()
        if self.config.baselines_file is None:
            return candidate, ""
        try:
            baselines.load_registry(self.config.baselines_file).get(candidate)
        except baselines.BaselineError as exc:
            return candidate, f"未知 baseline：{exc}"
        return candidate, ""

    def _branch_best_reply(self, baseline: str | None = None) -> str:
        """Build the per-branch best-performance summary.

        Pulls all remote heads from GitHub, then looks up the newest finished
        task for each head (branch label + head SHA). Branches never tested
        at their current head are listed without numbers at the bottom.
        """

        try:
            refs = list_remote_branches(self.config)
        except (PollError, ResolutionError) as exc:
            return f"获取远端分支失败：{exc}"
        if not refs:
            return "暂无远端分支，无法汇总各分支最佳性能。"
        scope = baseline or self.config.baseline
        entries: list[dict[str, Any]] = []
        for branch in sorted(refs):
            sha = refs[branch]
            record = self.store.latest_finished(branch, sha, baseline=scope)
            entry: dict[str, Any] = {
                "branch": branch,
                "sha": sha,
                "tested": record is not None,
                "status": "",
                "finished_at": "",
                "started_at": "",
                "pycircuit": None,
                "verilator": None,
                "ratio": None,
            }
            if record is not None:
                result = record.get("result")
                rows = []
                if isinstance(result, dict):
                    raw_rows = result.get("rows")
                    if isinstance(raw_rows, list):
                        rows = [item for item in raw_rows if isinstance(item, dict)]
                pycircuit, verilator, ratio = _average_metrics(rows)
                entry.update(
                    {
                        "status": record.get("status"),
                        "finished_at": record.get("finished_at"),
                        "started_at": record.get("started_at"),
                        "pycircuit": pycircuit,
                        "verilator": verilator,
                        "ratio": ratio,
                    }
                )
            entries.append(entry)
        return build_branch_best_markdown(entries, scope)

    def process(self, text: str, message_id: str, chat_id: str = "") -> str:
        if chat_id:
            self.store.save_setting("feishu_chat_id", chat_id)
            self.wake_worker()
        query = normalize_command(text)
        if not query:
            refs = self.store.remote_refs()
            suffix = f"\n{_branch_choices(refs)}" if refs else ""
            return (
                "请在 @机器人 后发送完整分支名、至少 7 位 commit ID 前缀，"
                "发送 `历史` 查看最近测试平均，发送 `最佳` 查看各分支最佳性能，"
                "发送 `状态` 查看测试排队情况，或发送 `help` 查看全部功能。"
                f"{suffix}"
            )
        tokens = query.split()
        head = tokens[0].casefold() if tokens else ""
        if len(tokens) == 1 and head in _HELP:
            return build_help_markdown(self.config.baseline)
        if head in _HISTORY:
            name, error = self._baseline_arg(tokens[1:])
            if error:
                return error
            return build_history_markdown(
                self.store.recent_finished(
                    limit=_HISTORY_LIMIT, baseline=name
                ),
                baseline=name,
            )
        if head in _BEST:
            name, error = self._baseline_arg(tokens[1:])
            if error:
                return error
            return self._branch_best_reply(name)
        if len(tokens) == 1 and head in _STATUS:
            return build_status_markdown(
                self.store.active_tasks(), self.store.counts()
            )
        target_query, *param_tokens = query.split()
        try:
            params = parse_params(param_tokens) if param_tokens else None
        except ParamError as exc:
            return str(exc)
        try:
            refs = list_remote_branches(self.config)
            target = resolve_target(target_query, refs, self.config)
        except (PollError, ResolutionError) as exc:
            return str(exc)
        label = target.label
        if params is not None:
            # Parameterised runs get their own label so they never overwrite
            # the branch baseline or show up as the branch's default result.
            label = f"{target.label} [{params_label(params)}]"
        selected = (
            self.pipelines_for(target.label, self.config.baseline)
            if self.pipelines_for is not None
            else (pipelines.PERF,)
        )
        if not selected:
            selected = (pipelines.PERF,)
        queued_names: list[str] = []
        duplicates: list[str] = []
        for pipeline in selected:
            queued = self.store.enqueue(
                delivery_id=pipelines.delivery_id(
                    f"feishu:{message_id}", pipeline
                ),
                branch=label,
                sha=target.sha,
                github_repo=self.config.github_repo,
                params=params,
                pipeline=pipeline,
                baseline=self.config.baseline,
            )
            (queued_names if queued else duplicates).append(pipeline)
        if not queued_names:
            return f"该指令已经接收过：`{label}` / `{target.sha[:8]}`。"
        self.wake_worker()
        kind = "分支" if target.source == "branch" else "commit"
        extra = (
            f"\n手动参数：`{params_label(params)}`" if params is not None else ""
        )
        skipped = [
            name
            for name in pipelines.PIPELINES
            if name not in selected and name != pipelines.PERF
        ]
        lines = [
            f"正在执行 {kind} `{target_query}`：`{label}` / `{target.sha[:8]}`。",
            f"Baseline：`{self.config.baseline}`",
            "流水线：" + "、".join(queued_names),
        ]
        if skipped:
            lines.append(
                "跳过：" + "、".join(skipped) + "（未启用或白名单未命中）"
            )
        if duplicates:
            lines.append("已存在：" + "、".join(duplicates))
        lines.append("各流水线结果完成后会分别发送到本群。")
        return "\n".join(lines) + extra
