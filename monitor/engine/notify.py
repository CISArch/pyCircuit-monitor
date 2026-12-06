"""Feishu notifications for finished tasks (best effort, never blocking)."""

from __future__ import annotations

import threading
from typing import Any, Callable

from ..integrations import feishu
from ..settings import Settings
from ..store.repo import Repo

# 仅这两类来源发飞书卡片：轮询自动提测与 @机器人 手动提测。
_NOTIFY_KINDS = {"auto", "feishu"}


def card_for(result: dict[str, Any]) -> dict[str, Any]:
    pipeline = str(result.get("pipeline") or "perf")
    if pipeline == "mt":
        return feishu.build_mt_card(result)
    if pipeline == "backend":
        return feishu.build_backend_card(result)
    return feishu.build_card(result, None)


def notify_finished(
    settings: Settings,
    repo: Repo,
    task: dict[str, Any],
    result: dict[str, Any],
) -> str:
    """Send one card for a finished task; returns '' when nothing was sent."""

    source = task.get("source") or {}
    if source.get("kind") not in _NOTIFY_KINDS:
        return ""
    chat_id = settings.feishu_chat_id or (repo.get_setting("feishu_chat_id") or "")
    app_id = settings.feishu_app_id
    app_secret = settings.feishu_app_secret
    if not (app_id and app_secret and chat_id):
        return ""
    if settings.feishu_dry_run:
        repo.add_event(str(task["id"]), "notify_dry_run", {"chat": chat_id})
        return ""
    card = card_for(result)

    def _send() -> None:
        try:
            error, _ = feishu.send_card_message(app_id, app_secret, chat_id, card)
        except Exception as exc:
            error = type(exc).__name__
        if error:
            repo.add_event(str(task["id"]), "notify_failed", {"error": error})
        else:
            repo.add_event(str(task["id"]), "notified", {})

    threading.Thread(target=_send, name="monitor-notify", daemon=True).start()
    return "scheduled"
