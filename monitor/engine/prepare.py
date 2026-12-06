"""Shared source preparation for every auto_perf pipeline.

One task resolves to an isolated pycircuit tree plus a built ``pycc``.
``perf``, ``mt`` and ``backend`` all reuse this module so clone/fetch,
local-tree copying, author resolution and compile-failure semantics stay
identical across pipelines.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import time
from typing import Any, Callable, Sequence

from . import logspace
from . import pipelines
from ..integrations.commands import params_label
from .config import Config
from .security import redact
from .task import TaskSpec


_VARIANT_MARKER = re.compile(r"^=== (.+) ===$")
_ERROR_MARKER = re.compile(
    r"(?:error:|fatal:|cmake error|traceback|calledprocesserror|failed:)",
    re.IGNORECASE,
)
_ERROR_DETAIL_CHARS = 1500
_LOG_DIR_PREFIX = "task-"
_NETWORK_RETRIES = 10
_NETWORK_ATTEMPTS = _NETWORK_RETRIES + 1
_NETWORK_RETRY_DELAY_S = 5


def _safe_path_part(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._-")
    return cleaned[:80] or "unknown"


class _TaskArtifacts:
    """Persist redacted stage output without changing task success semantics."""

    def __init__(self, config: Config, task: TaskSpec):
        self.directory: Path | None = None
        self.log_path: Path | None = None
        self.errors: list[str] = []
        self.request_params: dict[str, Any] | None = {
            key: value
            for key, value in (task.params or {}).items()
            if key != "baseline"
        } or None
        self._cleanup(config)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        pipeline = getattr(task, "pipeline", pipelines.PERF) or pipelines.PERF
        suffix = "" if pipeline == pipelines.PERF else f"-{_safe_path_part(pipeline)}"
        baseline = _safe_path_part(config.baseline or "davinci")
        name = (
            f"{_LOG_DIR_PREFIX}{timestamp}-"
            f"{_safe_path_part(task.branch)}-{task.sha[:8]}{suffix}--{baseline}"
        )
        try:
            self.directory = config.log_dir / name
            self.directory.mkdir(parents=True, exist_ok=False)
            self.log_path = self.directory / "execution.log"
            header = (
                f"branch={task.branch}\nsha={task.sha}\n"
                f"pipeline={pipeline}\nbaseline={config.baseline}\n"
                f"commit_url={task.commit_url}\n"
            )
            if self.request_params:
                header += f"params={params_label(self.request_params)}\n"
            self.log_path.write_text(redact(header), encoding="utf-8")
        except OSError as exc:
            self.directory = None
            self.log_path = None
            self.errors.append(f"log initialization failed: {type(exc).__name__}")

    def _cleanup(self, config: Config) -> None:
        self.errors.extend(logspace.sweep(config))

    def run(
        self,
        stage: str,
        command: Sequence[str],
        *,
        cwd: Path,
        env: dict[str, str] | None,
        timeout_s: int,
    ) -> tuple[int, str, bool]:
        code, output, timed_out = _run(
            command, cwd=cwd, env=env, timeout_s=timeout_s
        )
        self.append(stage, command, cwd, code, timed_out, output)
        return code, output, timed_out

    def append(
        self,
        stage: str,
        command: Sequence[str],
        cwd: Path,
        code: int,
        timed_out: bool,
        output: str,
    ) -> None:
        if self.log_path is None:
            return
        block = (
            f"\n===== {stage} =====\n"
            f"cwd={cwd}\n"
            f"command={shlex.join([str(part) for part in command])}\n"
            f"exit_code={code}\ntimed_out={str(timed_out).lower()}\n"
            "----- output -----\n"
            f"{output}\n"
        )
        try:
            with self.log_path.open("a", encoding="utf-8") as stream:
                stream.write(redact(block))
        except OSError as exc:
            self.errors.append(f"{stage} log write failed: {type(exc).__name__}")

    def finish(self, result: dict[str, Any]) -> dict[str, Any]:
        if self.request_params:
            result["params"] = dict(self.request_params)
        if self.directory is not None:
            result["local_log_dir"] = str(self.directory)
        if self.errors:
            result["logging_error"] = "; ".join(dict.fromkeys(self.errors))
        if self.directory is None:
            return result
        try:
            encoded = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
            (self.directory / "result.json").write_text(
                redact(encoded), encoding="utf-8"
            )
        except OSError as exc:
            message = f"result log write failed: {type(exc).__name__}"
            result["logging_error"] = "; ".join(
                filter(None, [str(result.get("logging_error") or ""), message])
            )
        return result


def _matrix_sections(output: str) -> dict[str, str]:
    """Split matrix stdout using its stable per-variant headings."""

    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in output.splitlines():
        marker = _VARIANT_MARKER.fullmatch(line.strip())
        if marker:
            current = marker.group(1).strip()
            sections.setdefault(current, [])
            continue
        if current is not None:
            sections[current].append(line)
    return {name: "\n".join(lines) for name, lines in sections.items()}


def _error_excerpt(section: str, fallback: str) -> str:
    """Keep the first actionable error and nearby context, safely bounded."""

    lines = section.splitlines()
    error_index = next(
        (index for index, line in enumerate(lines) if _ERROR_MARKER.search(line)),
        None,
    )
    if error_index is None:
        text = "\n".join(lines[-20:]) or fallback
    else:
        start = max(0, error_index - 2)
        text = "\n".join(lines[start : error_index + 18])
    text = text.replace("```", "'''")
    text = redact(text)
    if len(text) > _ERROR_DETAIL_CHARS:
        return text[:_ERROR_DETAIL_CHARS] + "\n...[truncated]"
    return text


def _attach_failure_details(
    rows: list[dict[str, Any]], matrix_output: str
) -> None:
    """Attach each failed row's own diagnostic excerpt in place."""

    sections = _matrix_sections(matrix_output)
    for row in rows:
        if not row.get("error"):
            continue
        if row.get("error_detail"):
            continue
        variant = str(row.get("variant") or "")
        row["error_detail"] = _error_excerpt(
            sections.get(variant, ""), str(row.get("error") or "")
        )


def _run(
    command: Sequence[str],
    *,
    cwd: Path,
    env: dict[str, str] | None,
    timeout_s: int,
) -> tuple[int, str, bool]:
    """Run a command and terminate its process group on timeout."""

    process = subprocess.Popen(
        list(command),
        cwd=cwd,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        output, _ = process.communicate(timeout=timeout_s)
        return process.returncode, output, False
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            output, _ = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            output, _ = process.communicate()
        return process.returncode or -signal.SIGTERM, output, True


def _run_network_command(
    artifacts: _TaskArtifacts,
    stage: str,
    command: Sequence[str],
    *,
    cwd: Path,
    env: dict[str, str] | None,
    timeout_s: int,
    before_retry: Callable[[], None] | None = None,
) -> tuple[int, str, bool]:
    """Retry one GitHub transfer ten times while logging every attempt."""

    result = (-1, "", False)
    for attempt in range(1, _NETWORK_ATTEMPTS + 1):
        if attempt > 1:
            time.sleep(_NETWORK_RETRY_DELAY_S)
            if before_retry is not None:
                before_retry()
        result = artifacts.run(
            f"{stage} attempt {attempt}/{_NETWORK_ATTEMPTS}",
            command,
            cwd=cwd,
            env=env,
            timeout_s=timeout_s,
        )
        if result[0] == 0:
            break
    return result


def _copy_local_source(
    artifacts: _TaskArtifacts, source: Path, destination: Path
) -> tuple[bool, str]:
    """Copy a requester-supplied pycircuit tree into the workspace.

    Returns (ok, author); failures are logged and reported to the caller.
    """

    ignore = shutil.ignore_patterns(
        ".git", "__pycache__", "*.pyc", "build", ".pycircuit_out"
    )
    try:
        shutil.copytree(source, destination, ignore=ignore)
    except OSError as exc:
        artifacts.errors.append(
            f"local source copy failed: {type(exc).__name__}: {exc}"
        )
        return False, "local"
    author_code, author_output, _ = artifacts.run(
        "local-commit-author",
        ["git", "-C", str(source), "show", "-s", "--format=%an", "HEAD"],
        cwd=source,
        env=None,
        timeout_s=30,
    )
    author = "local"
    if author_code == 0 and author_output.strip():
        author = author_output.strip().splitlines()[0]
    return True, author


class PrepareFailure(Exception):
    """A source-preparation stage failed before any pipeline-specific work."""

    def __init__(
        self,
        *,
        stage: str,
        message: str,
        output: str = "",
        status: str = "fail",
        compile_seconds: float | None = None,
        extra: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.stage = stage
        self.message = message
        self.output = output
        self.status = status
        self.compile_seconds = compile_seconds
        self.extra = extra or {}


@dataclass
class PreparedSource:
    """One built pycircuit tree ready for a pipeline-specific run."""

    task: TaskSpec
    root: Path
    clone: Path
    pycc: Path
    compile_seconds: float | None = None
    build_output: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def prepare_source(
    task: TaskSpec,
    config: Config,
    artifacts: _TaskArtifacts,
    root: Path,
) -> PreparedSource:
    """Clone (or copy) one pycircuit tree and build ``pycc`` in the workspace."""

    is_local = task.local_path is not None
    clone_url = f"https://github.com/{config.github_repo}.git"
    try:
        shutil.rmtree(root, ignore_errors=True)
        root.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        raise PrepareFailure(
            stage="workspace",
            message=f"could not prepare fixed workspace: {type(exc).__name__}",
        ) from exc
    clone = root / "pycircuit"
    extra: dict[str, Any] = {}
    compile_seconds: float | None = None
    if is_local:
        local_source = Path(task.local_path).expanduser().resolve()  # type: ignore[arg-type]
        if not (local_source / "compiler/frontend").is_dir():
            raise PrepareFailure(
                stage="workspace",
                message=(
                    "local pycircuit path is not a pycircuit tree: "
                    f"{local_source}"
                ),
            )
        copy_started = time.monotonic()
        ok, local_author = _copy_local_source(artifacts, local_source, clone)
        if not ok:
            raise PrepareFailure(
                stage="workspace", message="local pycircuit copy failed"
            )
        task = replace(task, author=local_author)
        build_started = time.monotonic()
        build_code, build_output, build_timeout = artifacts.run(
            "pycc-build",
            config.pycircuit_build_command,
            cwd=clone,
            env=os.environ.copy(),
            timeout_s=config.build_timeout_s,
        )
        compile_seconds = round(time.monotonic() - build_started, 1)
        local_seconds = round(time.monotonic() - copy_started, 1)
        if build_code != 0:
            raise PrepareFailure(
                stage="compile",
                message=(
                    "pycc build timed out" if build_timeout else "pycc build failed"
                ),
                output=build_output,
                status="timeout" if build_timeout else "fail",
                compile_seconds=compile_seconds,
                extra={
                    "source": "local",
                    "local_path": str(local_source),
                    "local_copy_seconds": local_seconds,
                },
            )
        extra = {
            "source": "local",
            "local_path": str(local_source),
            "local_copy_seconds": local_seconds,
        }
    else:
        clone_code, clone_output, clone_timeout = _run_network_command(
            artifacts,
            "clone",
            [
                "git",
                "clone",
                "--filter=blob:none",
                "--no-checkout",
                clone_url,
                str(clone),
            ],
            cwd=root,
            env=None,
            timeout_s=min(config.build_timeout_s, 900),
            before_retry=lambda: shutil.rmtree(clone, ignore_errors=True),
        )
        if clone_code != 0:
            raise PrepareFailure(
                stage="clone",
                message=(
                    "pycircuit clone timed out"
                    if clone_timeout
                    else "pycircuit clone failed"
                ),
                output=clone_output,
                status="timeout" if clone_timeout else "fail",
            )
        fetch_code, fetch_output, fetch_timeout = _run_network_command(
            artifacts,
            "fetch",
            ["git", "fetch", "--force", "origin", task.sha],
            cwd=clone,
            env=None,
            timeout_s=min(config.build_timeout_s, 900),
        )
        if fetch_code != 0:
            raise PrepareFailure(
                stage="fetch",
                message=(
                    "pycircuit fetch timed out"
                    if fetch_timeout
                    else "SHA fetch failed"
                ),
                output=clone_output + fetch_output,
                status="timeout" if fetch_timeout else "fail",
            )
        checkout_code, checkout_output, _ = artifacts.run(
            "checkout",
            ["git", "checkout", "--detach", task.sha],
            cwd=clone,
            env=None,
            timeout_s=600,
        )
        if checkout_code != 0:
            raise PrepareFailure(
                stage="checkout",
                message="SHA checkout failed",
                output=checkout_output,
            )
        author_code, author_output, _ = artifacts.run(
            "commit-author",
            ["git", "show", "-s", "--format=%an", task.sha],
            cwd=clone,
            env=None,
            timeout_s=30,
        )
        if author_code == 0 and author_output.strip():
            task = replace(task, author=author_output.strip().splitlines()[0])

        compile_started = time.monotonic()
        build_code, build_output, build_timeout = artifacts.run(
            "pycc-build",
            config.pycircuit_build_command,
            cwd=clone,
            env=os.environ.copy(),
            timeout_s=config.build_timeout_s,
        )
        compile_seconds = round(time.monotonic() - compile_started, 1)
        if build_code != 0:
            raise PrepareFailure(
                stage="compile",
                message=(
                    "pycc build timed out" if build_timeout else "pycc build failed"
                ),
                output=build_output,
                status="timeout" if build_timeout else "fail",
                compile_seconds=compile_seconds,
            )

    pycc = clone / ".pycircuit_out/toolchain/install/bin/pycc"
    if not is_local and not pycc.is_file():
        raise PrepareFailure(
            stage="compile",
            message=f"pycc not found at expected path: {pycc}",
            output=build_output,
            compile_seconds=compile_seconds,
        )
    return PreparedSource(
        task=task,
        root=root,
        clone=clone,
        pycc=pycc,
        compile_seconds=compile_seconds,
        build_output=build_output,
        extra=extra,
    )
