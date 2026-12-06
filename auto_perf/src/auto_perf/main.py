"""Command-line entry point for the auto-perf polling program."""

from __future__ import annotations

import argparse
import logging
import signal
import sys

from . import logspace
from . import pipelines
from .command_bot import FeishuCommandBot
from .area_worker import AreaWorker
from .backend_runner import run_backend_task
from .config import Config
from .http_api import LocalTaskApi
from .feishu import build_text_message, send_card_message, send_app_message
from .instance_lock import InstanceLock
from .mt_runner import run_mt_task
from .poller import Poller
from .runner import run_task
from .store import Store
from .worker import Worker


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="validate configuration and exit",
    )
    return parser


def main() -> int:
    """Validate configuration, then poll and process until signalled."""

    args = _parser().parse_args()
    try:
        config = Config.from_env()
    except ValueError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    errors = config.validate(require_secrets=True)
    if errors:
        for error in errors:
            print(f"configuration error: {error}", file=sys.stderr)
        return 2
    if args.check_config:
        print("configuration is valid")
        return 0

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("auto_perf").info(
        "baseline=%s mode=%s root=%s",
        config.baseline,
        config.baseline_mode,
        config.davincioo_root,
    )
    try:
        instance_lock = InstanceLock(config.state_db.with_suffix(".lock"))
    except RuntimeError as exc:
        logging.getLogger("auto_perf").error("startup refused: %s", exc)
        return 3
    store = Store(config.state_db)
    store.initialize()
    for name, seed in config.pipeline_seeds().items():
        store.seed_pipeline_config(name, seed)

    def target_chat_id() -> str:
        return config.feishu_chat_id or store.setting("feishu_chat_id")

    def send_notification(message: dict[str, object]) -> str:
        error, _ = send_card_notification(message)
        return error

    def send_card_notification(
        message: dict[str, object],
        reply_to: str = "",
    ) -> tuple[str, str]:
        """Send a card, optionally replying into a message thread/topic."""

        chat_id = target_chat_id()
        if not chat_id:
            return "Feishu target chat ID is not known yet", ""
        return send_card_message(
            config.feishu_app_id,
            config.feishu_app_secret,
            chat_id,
            message,
            reply_to=reply_to,
        )

    area_worker = AreaWorker(config, send_notification, send_card_notification)
    workers = {
        pipelines.PERF: Worker(
            config,
            store,
            send_notification,
            lambda: bool(target_chat_id()),
            area_submitter=area_worker.submit,
            send_card_fn=send_card_notification,
            pipeline=pipelines.PERF,
            runner=run_task,
        ),
        pipelines.MT: Worker(
            config,
            store,
            send_notification,
            lambda: bool(target_chat_id()),
            send_card_fn=send_card_notification,
            pipeline=pipelines.MT,
            runner=run_mt_task,
            pipeline_options=lambda: store.pipeline_config(pipelines.MT),
        ),
        pipelines.BACKEND: Worker(
            config,
            store,
            send_notification,
            lambda: bool(target_chat_id()),
            send_card_fn=send_card_notification,
            pipeline=pipelines.BACKEND,
            runner=run_backend_task,
            pipeline_options=lambda: store.pipeline_config(pipelines.BACKEND),
        ),
    }

    def wake_all() -> None:
        for worker in workers.values():
            worker.wake()

    def pipelines_for(branch: str, baseline: str) -> tuple[str, ...]:
        configs = store.pipeline_configs()
        selected = pipelines.pipelines_for_branch(
            branch=branch,
            mt_config=configs[pipelines.MT],
            backend_config=configs[pipelines.BACKEND],
        )
        supported = config.for_baseline(baseline).supported_pipelines
        return tuple(name for name in selected if name in supported)

    def notify_changes(message: str) -> None:
        if config.dry_run_feishu:
            logging.getLogger("auto_perf").info("dry-run notification: %s", message)
            return
        notification_error = send_notification(build_text_message(message))
        if notification_error:
            logging.getLogger("auto_perf").error(
                "branch update notification failed: %s", notification_error
            )

    poller = Poller(
        config, store, wake_all, notify_changes, pipelines_for=pipelines_for
    )
    command_bot = FeishuCommandBot(
        config, store, wake_all, pipelines_for=pipelines_for
    )
    http_api = LocalTaskApi(
        config, store, wake_all, pipelines_for=pipelines_for
    )

    def stop_program(signum: int, _frame: object) -> None:
        logging.getLogger("auto_perf").info("received signal %s", signum)
        for worker in workers.values():
            worker.stop_event.set()

    signal.signal(signal.SIGTERM, stop_program)
    signal.signal(signal.SIGINT, stop_program)
    logspace.sweep_at_startup(config)
    for worker in workers.values():
        worker.start()
    area_worker.start()
    command_bot.start()
    http_api.start()
    logging.getLogger("auto_perf").info(
        "polling %s every %ss", config.github_repo, config.poll_interval_s
    )
    try:
        poller.run(workers[pipelines.PERF].stop_event)
    finally:
        http_api.stop()
        command_bot.stop()
        for worker in workers.values():
            worker.stop()
        area_worker.stop()
        instance_lock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
