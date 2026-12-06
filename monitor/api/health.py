"""Liveness and queue endpoints."""

from __future__ import annotations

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
    return {"rows": repo.queue_rows(baseline), "counts": repo.queue_counts()}
