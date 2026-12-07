"""Liveness and queue endpoints."""

from __future__ import annotations

import re

from fastapi import APIRouter, Request

from .. import __version__

router = APIRouter()


@router.get("/health")
def health(request: Request) -> dict:
    repo = request.app.state.repo
    return {
        "status": "ok",
        "version": __version__,
        "queue": repo.queue_counts(),
        "counts": repo.status_counts(),
    }


@router.get("/queue")
def queue(request: Request, baseline: str | None = None) -> dict:
    repo = request.app.state.repo
    rows = [
        {**row, "group": re.sub(r":(mt|backend)$", "", str(row.get("delivery_id") or ""))}
        for row in repo.queue_rows(baseline)
    ]
    # 前端以 available 作为「队列权威」开关；缺失时运行中任务会被误判为已中断。
    return {"available": True, "rows": rows, "counts": repo.queue_counts()}
