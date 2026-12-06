"""Task artifact registry endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter()


@router.get("/tasks/{task_id}/artifacts")
def task_artifacts(request: Request, task_id: str, kind: str | None = None) -> object:
    repo = request.app.state.repo
    if repo.get_task(task_id) is None:
        return JSONResponse(
            {"error": "unknown task", "code": "unknown_task"},
            status_code=404,
        )
    return {"task": task_id, "artifacts": repo.list_artifacts(task_id, kind)}
