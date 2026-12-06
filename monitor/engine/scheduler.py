"""In-process scheduler: claim pending tasks and run the matching executor.

One thread per pipeline keeps the old serial semantics; the DB row is the only
hand-off between the HTTP layer and the executor.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable

from ..settings import Settings
from ..store.importer import case_from_row, register_artifacts
from ..store.repo import Repo
from . import pipelines
from .backend_runner import run_backend_task
from .executor import run_task
from .mt_runner import run_mt_task
from .options import cpp_params_json, resolve
from .runtime import config_for
from .task import TaskSpec

Runner = Callable[..., dict[str, Any]]

DEFAULT_RUNNERS: dict[str, Runner] = {
    pipelines.PERF: run_task,
    pipelines.MT: run_mt_task,
    pipelines.BACKEND: run_backend_task,
}

_FINAL = {"pass", "partial", "fail", "timeout"}


class Scheduler:
    def __init__(
        self,
        settings: Settings,
        repo: Repo,
        *,
        runners: dict[str, Runner] | None = None,
        poll_interval: float = 2.0,
        notify: Callable[[dict[str, Any], dict[str, Any]], Any] | None = None,
    ):
        self.settings = settings
        self.repo = repo
        self.runners = dict(runners) if runners is not None else dict(DEFAULT_RUNNERS)
        self.poll_interval = poll_interval
        self.notify = notify
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._configs: dict[str, Any] = {}

    def start(self) -> int:
        recovered = self.repo.recover_running()
        if recovered:
            self.repo.add_event(None, "scheduler.recovered", {"tasks": recovered})
        for pipeline in pipelines.PIPELINES:
            thread = threading.Thread(
                target=self._loop,
                args=(pipeline,),
                name="monitor-" + pipeline,
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)
        return recovered

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=timeout)
        self._threads.clear()

    def tick(self, pipeline: str) -> str | None:
        task = self.repo.claim_pending(pipeline)
        if task is None:
            return None
        self.run_task(task)
        return str(task["id"])

    def run_task(self, task: dict[str, Any]) -> None:
        try:
            result = self._execute(task)
        except BaseException as exc:  # keep the scheduler alive
            result = {
                "status": "fail",
                "stage": "scheduler",
                "error": type(exc).__name__ + ": " + str(exc),
            }
        self._persist(task, result)

    def _apply_options(self, task: dict[str, Any], spec: TaskSpec) -> TaskSpec:
        """Merge unified options into the task env before execution."""

        try:
            env = resolve(
                self.settings,
                spec.baseline,
                knobs_options=(spec.params or {}).get("options") or {},
                db_settings=self.repo.all_settings(),
            )
        except Exception:
            return spec
        env["PYC_CPP_PARAMS"] = cpp_params_json(env)
        params = dict(spec.params or {})
        params["env"] = {**env, **params.get("env", {})}
        return dataclasses.replace(spec, params=params)

    def _execute(self, task: dict[str, Any]) -> dict[str, Any]:
        source = task.get("source") or {}
        spec = self._apply_options(
            task,
            TaskSpec(
            id=str(task["id"]),
            delivery_id=str(task["delivery_id"]),
            branch=str(task.get("branch") or ""),
            sha=str(task.get("sha") or ""),
            author=str(task.get("author") or ""),
            commit_url=str(task.get("commit_url") or ""),
            pipeline=str(task["pipeline"]),
            params=task.get("params") or {},
            local_path=source.get("local_path"),
            baseline=str(task.get("baseline") or ""),
            ),
        )
        config = self._config(spec.baseline)
        cxx = (spec.params or {}).get("env", {}).get("PYC_OPT_BUILD_CXX")
        if cxx:
            config = dataclasses.replace(config, cxx=cxx)
        runner = self.runners.get(spec.pipeline)
        if runner is None:
            return {
                "status": "fail",
                "stage": "unsupported-pipeline",
                "error": "no runner for pipeline " + spec.pipeline,
            }
        return runner(spec, config)

    def _config(self, baseline: str):
        key = baseline or ""
        if key not in self._configs:
            self._configs[key] = config_for(self.settings, baseline)
        return self._configs[key]

    def _persist(self, task: dict[str, Any], result: dict[str, Any]) -> None:
        task_id = str(task["id"])
        status = str(result.get("status") or "fail")
        if status not in _FINAL:
            status = "fail"
        local_dir = str(result.get("local_log_dir") or "")
        task_dir = Path(local_dir).name if local_dir else ""
        rows = result.get("rows") or []
        try:
            self.repo.finish_task(
                task_id,
                status=status,
                stage=str(result.get("stage") or ""),
                error=str(result.get("error") or ""),
                result_json=json.dumps(result, ensure_ascii=False),
                task_dir=task_dir,
                total_seconds=result.get("total_seconds"),
                compile_seconds=result.get("compile_seconds"),
                matrix_seconds=result.get("matrix_seconds"),
            )
            self.repo.replace_cases(
                task_id,
                [case_from_row(row) for row in rows if isinstance(row, dict)],
            )
            if task_dir:
                register_artifacts(
                    self.repo, task_id, self.settings.tasks_dir / task_dir
                )
            self.repo.add_event(task_id, "finished", {"status": status})
            if self.notify is not None:
                self.notify(task, result)
        except Exception as exc:
            self.repo.add_event(
                task_id,
                "persist_failed",
                {"error": type(exc).__name__ + ": " + str(exc)},
            )

    def _loop(self, pipeline: str) -> None:
        while not self._stop.is_set():
            try:
                ran = self.tick(pipeline)
            except Exception:
                ran = None
            if ran is None:
                self._stop.wait(self.poll_interval)
