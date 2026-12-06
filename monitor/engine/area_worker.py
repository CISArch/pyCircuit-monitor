"""Bounded-concurrency background area synthesis for passed perf runs."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
import json
import logging
from pathlib import Path
import queue
import threading
from typing import Any

from .area import run_area_synthesis
from .config import Config
from ..integrations.feishu import build_area_card


LOGGER = logging.getLogger("auto_perf")


class AreaWorker:
    """Run Nangate45 area synthesis without blocking the perf worker.

    Jobs are enqueued only after a performance run fully passes. A small
    thread pool (AUTO_PERF_AREA_MAX_CONCURRENT) caps how many Yosys
    processes run at once; the queue itself is unbounded, so submitting
    never blocks the performance pipeline.
    """

    def __init__(
        self,
        config: Config,
        send_notification: Callable[[dict[str, Any]], str],
        send_card_fn: Callable[..., tuple[str, str]] | None = None,
    ):
        self.config = config
        self.send_notification = send_notification
        self.send_card_fn = send_card_fn or (
            lambda message, reply_to="": (self.send_notification(message), "")
        )
        self.stop_event = threading.Event()
        self._queue: queue.SimpleQueue[dict[str, Any] | None] = queue.SimpleQueue()
        self._dispatcher = threading.Thread(
            target=self._loop, name="area-dispatcher", daemon=True
        )
        self._executor: ThreadPoolExecutor | None = None

    def start(self) -> None:
        if not self.config.area_enabled:
            LOGGER.info("area testing is disabled")
            return
        self._executor = ThreadPoolExecutor(
            max_workers=self.config.area_max_concurrent,
            thread_name_prefix="area-worker",
        )
        self._dispatcher.start()
        recovered = self._recover_interrupted()
        if recovered:
            LOGGER.info("recovered %d interrupted area job(s)", recovered)

    def _recover_interrupted(self) -> int:
        """Re-enqueue area jobs lost to a restart.

        The queue is in-memory; a job that was mid-flight when the process
        died has area/input.v saved but no area_result.json. Resubmit each
        such task using its persisted perf result for identity.
        """

        if not self.config.area_enabled:
            return 0
        recovered = 0
        log_root = self.config.log_dir
        try:
            candidates = sorted(log_root.glob("task-*/area"))
        except OSError:
            return 0
        for area_dir in candidates:
            try:
                if not (area_dir / "input.v").is_file():
                    continue
                if (area_dir / "area_result.json").is_file():
                    continue
                result_path = area_dir.parent / "result.json"
                if not result_path.is_file():
                    continue
                perf_result = json.loads(
                    result_path.read_text(encoding="utf-8")
                )
                if not isinstance(perf_result, dict):
                    continue
                job = self._job_from_result(perf_result)
                if job is None:
                    continue
                self._queue.put(job)
                recovered += 1
            except (OSError, ValueError) as exc:
                LOGGER.warning(
                    "area recovery skipped %s: %s", area_dir, exc
                )
        return recovered

    def stop(self) -> None:
        self.stop_event.set()
        self._queue.put(None)
        if self._dispatcher.is_alive():
            self._dispatcher.join(timeout=10)
        executor = self._executor
        if executor is not None:
            executor.shutdown(wait=True)
            self._executor = None

    def submit(
        self,
        perf_result: dict[str, Any],
        task: Any = None,
    ) -> bool:
        """Queue one area job from a passed performance result.

        Non-blocking: returns True when a job was enqueued for the perf
        result saved Verilog. Missing inputs are logged and skipped.
        """

        if not self.config.area_enabled:
            return False
        job = self._job_from_result(perf_result)
        if job is None:
            return False
        if task is not None:
            job["callback_url"] = getattr(task, "callback_url", None)
            job["delivery_id"] = getattr(task, "delivery_id", "")
        self._queue.put(job)
        return True

    def _job_from_result(
        self, perf_result: dict[str, Any]
    ) -> dict[str, Any] | None:
        log_dir = perf_result.get("local_log_dir")
        if not log_dir:
            LOGGER.warning("area skipped: perf result has no local log dir")
            return None
        verilog_path = Path(str(log_dir)) / "area" / "input.v"
        if not verilog_path.is_file():
            LOGGER.warning(
                "area skipped: saved Verilog not found at %s", verilog_path
            )
            return None
        return {
            "card_message_id": str(perf_result.get("card_message_id") or ""),
            "branch": str(perf_result.get("branch") or "unknown"),
            "sha": str(perf_result.get("sha") or ""),
            "commit_url": str(perf_result.get("commit_url") or ""),
            "author": str(perf_result.get("author") or "unknown"),
            "top": str(perf_result.get("area_top") or verilog_path.stem),
            "verilog_path": verilog_path,
            "log_dir": Path(str(log_dir)),
        }

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            job = self._queue.get()
            if job is None:
                break
            executor = self._executor
            if executor is None or self.stop_event.is_set():
                break
            executor.submit(self._run_job, job)

    def _run_job(self, job: dict[str, Any]) -> None:
        if self.stop_event.is_set():
            return
        work_dir = job["log_dir"] / "area" / "synthesis"
        includes_dir = job["log_dir"] / "area" / "includes"
        include_dirs = (includes_dir,) if includes_dir.is_dir() else ()
        result = run_area_synthesis(
            job["verilog_path"],
            job["top"],
            work_dir,
            yosys=self.config.area_yosys,
            liberty=self.config.area_liberty,
            timeout_s=self.config.area_timeout_s,
            include_dirs=include_dirs,
        )
        result.update(
            {
                "branch": job["branch"],
                "sha": job["sha"],
                "commit_url": job["commit_url"],
                "author": job["author"],
            }
        )
        self._save_result(job["log_dir"], result)
        self._notify(job, result)
        LOGGER.info(
            "area synthesis finished status=%s branch=%s sha=%s area=%s",
            result.get("status"),
            job["branch"],
            job["sha"][:8],
            result.get("chip_area"),
        )

    def _notify(self, job: dict[str, Any], result: dict[str, Any]) -> None:
        """Deliver an area result via callback (local) or Feishu card."""

        callback_url = job.get("callback_url")
        if callback_url:
            from ..integrations.callback import post_callback

            payload = {
                "task_id": job["delivery_id"],
                "branch": job["branch"],
                "sha": job["sha"],
                "kind": "area",
                "status": str(result.get("status") or "fail"),
                "result": result,
            }
            error = post_callback(str(callback_url), payload)
            if error:
                LOGGER.error("area callback failed: %s", error)
            return
        card = build_area_card(result)
        reply_to = str(job.get("card_message_id") or "")
        if self.config.dry_run_feishu:
            LOGGER.info(
                "dry-run Feishu area card for %s/%s",
                job["branch"],
                job["sha"][:8],
            )
        else:
            # Reply into the perf card's thread when its message id is
            # known, so perf and area stay in one topic.
            error, _ = self.send_card_fn(card, reply_to=reply_to)
            if error:
                LOGGER.error("area notification failed: %s", error)

    @staticmethod
    def _save_result(log_dir: Path, result: dict[str, Any]) -> None:
        try:
            path = log_dir / "area" / "area_result.json"
            path.write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            LOGGER.error("area result write failed: %s", exc)
