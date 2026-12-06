"""Feishu WebSocket bot for group @ performance-test commands."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import threading
from typing import Any

from .commands import CommandProcessor
from ..engine.config import Config
from ..engine.security import redact


LOGGER = logging.getLogger("auto_perf")


def message_command_text(message: object) -> str:
    """Prefer the SDK's current-bot-mention-stripped message body."""

    body_text = getattr(message, "body_text", None)
    if isinstance(body_text, str):
        return body_text
    return str(getattr(message, "content_text", ""))


class FeishuCommandBot:
    """Run the Feishu Channel SDK in a dedicated asyncio thread."""

    def __init__(
        self,
        config: Config,
        store: Any,
        wake_worker: Callable[[], None],
        pipelines_for: Callable[[str], tuple[str, ...]] | None = None,
    ):
        self.config = config
        self.processor = CommandProcessor(
            config, store, wake_worker, pipelines_for=pipelines_for
        )
        self.enabled = bool(config.feishu_app_id and config.feishu_app_secret)
        self.thread = threading.Thread(
            target=self._thread_main,
            name="auto-perf-feishu",
            daemon=True,
        )
        self._channel: object | None = None

    def start(self) -> None:
        if self.enabled:
            self.thread.start()
        else:
            LOGGER.warning("Feishu command bot is disabled: app credentials are unset")

    def stop(self) -> None:
        if not self.enabled or not self.thread.is_alive():
            return
        if self._channel is not None:
            try:
                self._cancel_sdk_expiring_cache()
                getattr(self._channel, "stop")()
            except Exception as exc:
                LOGGER.warning("Feishu bot disconnect failed: %s", type(exc).__name__)
        self.thread.join(timeout=10)

    def _cancel_sdk_expiring_cache(self) -> None:
        """Work around lark-channel-sdk 1.2.0 closing its cache loop first."""

        channel = self._channel
        ws = getattr(channel, "ws_client", None)
        cache = getattr(ws, "_cache", None)
        task = getattr(cache, "_cron", None)
        loop = getattr(ws, "_loop", None)
        if task is None or loop is None or not loop.is_running():
            return

        async def cancel_task() -> None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        future = asyncio.run_coroutine_threadsafe(cancel_task(), loop)
        future.result(timeout=2)

    def _thread_main(self) -> None:
        try:
            from lark_channel import FeishuChannel, LogLevel, SecurityConfig

            channel = FeishuChannel(
                app_id=self.config.feishu_app_id,
                app_secret=self.config.feishu_app_secret,
                log_level=LogLevel.WARNING,
                security=SecurityConfig(mode="audit"),
            )
            self._channel = channel

            async def on_message(message: object) -> None:
                chat_type = str(getattr(message, "chat_type", ""))
                if chat_type not in {"p2p", "group", "topic"}:
                    return
                text = message_command_text(message)
                message_id = str(getattr(message, "message_id", ""))
                chat_id = str(getattr(message, "chat_id", ""))
                if not message_id or not chat_id:
                    return
                loop = asyncio.get_running_loop()
                reply = await loop.run_in_executor(
                    None, self.processor.process, text, message_id, chat_id
                )
                await channel.send(
                    chat_id,
                    {"markdown": reply},
                    {"reply_to": message_id},
                )

            async def on_error(error: object) -> None:
                LOGGER.error("Feishu channel error: %s", redact(str(error)))

            channel.on("message", on_message)
            channel.on("error", on_error)
            LOGGER.info("Feishu command bot connecting with WebSocket transport")
            channel.start()
        except Exception as exc:
            LOGGER.error("Feishu command bot stopped: %s", redact(str(exc)))
