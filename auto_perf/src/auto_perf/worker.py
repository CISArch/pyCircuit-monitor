"""Serialized execution of persisted build and performance tasks."""

from __future__ import annotations

import json
import logging
import threading
import traceback
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from . import pipelines
from .config import CPP_PARAMS_SETTING, Config, normalize_cpp_params
from .feishu import build_card
from .runner import run_task
from .security import redact
from .store import FINAL_STATUSES, Store, Task


LOGGER = logging.getLogger("auto_perf")


class Worker:
    """Claim and execute one durable task at a time."""

    def __init__(
        self,
        config: Config,
        store: Store,
        send_notification: Callable[[dict[str, Any]], str],
        can_process: Callable[[], bool],
        area_submitter: Callable[..., bool] | None = None,
        send_card_fn: Callable[..., tuple[str, str]] | None = None,
        pipeline: str = pipelines.PERF,
        runner: Callable[..., dict[str, Any]] | None = None,
        pipeline_options: Callable[[], dict[str, Any]] | None = None,
    ):
        self.config = config
        self.store = store
        self.send_notification = send_notification
        self.can_process = can_process
        self.area_submitter = area_submitter
        self.pipeline = pipeline
        self.runner = runner
        self.pipeline_options = pipeline_options
        # send_card_fn(message, reply_to="") -> (error, message_id); when
        # absent the plain notification sender is adapted (no thread id).
        self.send_card_fn = send_card_fn or (
            lambda message, reply_to="": (self.send_notification(message), "")
        )
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.thread = threading.Thread(
            target=self._loop, name=f"auto-perf-worker-{pipeline}", daemon=True
        )

    def start(self) -> None:
        """Start the background consumer."""

        self.thread.start()

    def stop(self) -> None:
        """Request shutdown and wait briefly for the current task."""

        self.stop_event.set()
        self.wake_event.set()
        self.thread.join(timeout=30)

    def wake(self) -> None:
        """Wake an idle worker after polling queued new work."""

        self.wake_event.set()

    def _unexpected_failure(self, task: Task, exc: BaseException) -> dict[str, Any]:
        LOGGER.error("task %s crashed: %s", task.id, redact(traceback.format_exc()))
        return {
            "status": "fail",
            "stage": "internal",
            "error": f"internal worker error: {type(exc).__name__}",
            "branch": task.branch,
            "sha": task.sha,
            "author": task.author,
            "commit_url": task.commit_url,
            "pipeline": task.pipeline,
            "total_seconds": None,
            "compile_seconds": None,
            "matrix_seconds": None,
            "rows": [],
            "log_tail": "",
        }

    def _process(self, task: Task) -> None:
        task_baseline = str(
            (task.params or {}).get("baseline")
            or task.baseline
            or self.config.baseline
        )
        perf_baseline = self.store.baseline(task.branch, task_baseline)
        area_allowed = False
        try:
            task_config = self.config.for_baseline(task_baseline)
            area_allowed = task_config.baseline_adapter == "davinci"
            # 控制台保存的生成参数优先于 AUTO_PERF_CPP_PARAMS 默认值。
            stored = self.store.setting(CPP_PARAMS_SETTING)
            if stored:
                try:
                    payload = json.loads(stored)
                except ValueError:
                    payload = None
                if isinstance(payload, dict):
                    params, _ = normalize_cpp_params(payload)
                    task_config = replace(task_config, cpp_params=params)
        except (ValueError, KeyError) as exc:
            result = {
                "status": "fail",
                "stage": "baseline",
                "error": f"unknown or unavailable baseline {task_baseline!r}: {exc}",
                "branch": task.branch,
                "sha": task.sha,
                "author": task.author,
                "commit_url": task.commit_url,
                "pipeline": task.pipeline,
                "baseline": task_baseline,
                "total_seconds": None,
                "compile_seconds": None,
                "matrix_seconds": None,
                "rows": [],
                "log_tail": "",
            }
        else:
            try:
                runner = self.runner or run_task
                options = (
                    self.pipeline_options()
                    if self.pipeline_options is not None
                    else None
                )
                if options is not None and task_config.baseline_top:
                    options = {**options, "top": task_config.baseline_top}
                result = (
                    runner(task, task_config, options)
                    if options is not None
                    else runner(task, task_config)
                )
            except BaseException as exc:  # keep the durable worker alive
                result = self._unexpected_failure(task, exc)
        is_local = task.callback_url is not None
        notification_error = ""
        if is_local:
            # Locally-submitted tasks report back to the requester endpoint;
            # they do not post performance cards to the Feishu chat.
            card = None
        else:
            if self.pipeline == pipelines.MT:
                from .feishu import build_mt_card

                card = build_mt_card(result)
            elif self.pipeline == pipelines.BACKEND:
                from .feishu import build_backend_card

                card = build_backend_card(result)
            else:
                card = build_card(result, perf_baseline)
            if self.config.dry_run_feishu:
                LOGGER.info(
                    "dry-run Feishu card for %s/%s", task.branch, task.sha[:8]
                )
            else:
                # The card becomes the thread/topic root; the later area
                # card replies into it via result["card_message_id"].
                notification_error, card_message_id = self.send_card_fn(card)
                if card_message_id:
                    result["card_message_id"] = card_message_id
                if notification_error:
                    LOGGER.error(
                        "task %s notification failed: %s",
                        task.id,
                        notification_error,
                    )
        status = str(result.get("status") or "fail")
        if status not in FINAL_STATUSES:
            status = "fail"
            result["status"] = status
            result["error"] = "runner returned an invalid status"
        try:
            self.store.finish(
                task.id,
                status=status,
                result=result,
                notification_error=notification_error,
            )
        except RuntimeError as exc:
            LOGGER.error("task %s completion was superseded: %s", task.id, exc)
            return
        if status == "pass" and self.pipeline == pipelines.PERF:
            self.store.save_baseline(
                task.branch, task.sha, result, task_baseline
            )
            if self.area_submitter is not None and area_allowed:
                try:
                    # Fire-and-forget: area synthesis runs on its own
                    # bounded pool and must never block the perf worker.
                    self.area_submitter(result, task)
                except Exception as exc:
                    LOGGER.error(
                        "task %s area submission failed: %s", task.id, exc
                    )
        if is_local:
            self._deliver_callback(task, status, result)
        LOGGER.info(
            "task %s finished status=%s branch=%s sha=%s",
            task.id,
            status,
            task.branch,
            task.sha[:8],
        )

    def _deliver_callback(
        self, task: Task, status: str, result: dict[str, Any]
    ) -> None:
        """POST the finished result to the requester callback URL."""

        from .callback import post_callback

        payload = {
            "task_id": task.delivery_id,
            "branch": task.branch,
            "sha": task.sha,
            "kind": self.pipeline,
            "status": status,
            "result": result,
        }
        error = post_callback(str(task.callback_url), payload)
        if error:
            LOGGER.error("task %s callback failed: %s", task.id, error)
            try:
                self.store.record_callback_error(task.delivery_id, error)
            except Exception as exc:
                LOGGER.error(
                    "task %s callback error record failed: %s", task.id, exc
                )

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            if not self.can_process():
                self.wake_event.wait(timeout=5)
                self.wake_event.clear()
                continue
            task = self.store.claim(self.pipeline)
            if task is None:
                self.wake_event.wait(timeout=5)
                self.wake_event.clear()
                continue
            self._process(task)
