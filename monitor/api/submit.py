"""Task submission: turn a branch/SHA into queued rows."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import uuid
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..engine import pipelines
from ..integrations.commands import ParamError, parse_params

router = APIRouter()

_SHA = re.compile(r"^[0-9a-f]{40}$")
_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9./_: -]*$")


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": message, "code": code}, status_code=status)


def _resolve_commit(settings, ref: str) -> tuple[str, str] | None:
    if _SHA.fullmatch(ref):
        return ref, ref
    url = "https://github.com/" + settings.github_repo + ".git"
    try:
        done = subprocess.run(
            ["git", "ls-remote", "--heads", url, ref],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    for line in done.stdout.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        sha, name = parts[0], parts[1]
        if name == "refs/heads/" + ref and _SHA.fullmatch(sha):
            return ref, sha
    return None


def _params(raw: Any) -> dict[str, Any]:
    if raw in (None, ""):
        return {}
    if isinstance(raw, str):
        return parse_params(raw.split())
    if isinstance(raw, dict):
        payload: dict[str, Any] = {}
        flags = raw.get("pycc_args")
        if isinstance(flags, list) and flags:
            payload["pycc_args"] = [str(item) for item in flags]
        env = raw.get("env")
        if isinstance(env, dict) and env:
            payload["env"] = {str(k): str(v) for k, v in env.items()}
        options = raw.get("options")
        if isinstance(options, dict) and options:
            payload["options"] = options
        return payload
    raise ParamError("params must be a string or an object")


def _pipelines(raw: Any, mode: str) -> list[str] | str:
    if raw in (None, "", "auto"):
        selected = [pipelines.PERF]
    elif isinstance(raw, str):
        selected = [raw]
    elif isinstance(raw, list):
        selected = [str(item) for item in raw]
    else:
        return "pipelines must be a list"
    unknown = [item for item in selected if item not in pipelines.PIPELINES]
    if unknown:
        return "unknown pipeline(s): " + ", ".join(unknown)
    if mode != "trace-matrix":
        unsupported = [item for item in selected if item != pipelines.PERF]
        if unsupported:
            return "baseline does not support pipeline(s): " + ", ".join(unsupported)
    return list(dict.fromkeys(selected))


@router.post("/tasks")
async def submit(request: Request) -> Any:
    settings = request.app.state.settings
    repo = request.app.state.repo
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return _error(400, "bad_request", "invalid JSON body")
    if not isinstance(body, dict):
        return _error(400, "bad_request", "body must be a JSON object")

    commit = str(body.get("commit") or "").strip()
    upload_id = str(body.get("upload_id") or "").strip()
    if bool(commit) == bool(upload_id):
        return _error(
            400, "bad_request", "exactly one of commit or upload_id is required"
        )

    baseline = str(body.get("baseline") or "").strip()
    if not baseline:
        baseline = str(repo.get_setting("baselines:default") or "")
    if not baseline:
        rows = repo.list_baselines()
        baseline = str(rows[0]["id"]) if rows else ""
    spec = repo.get_baseline(baseline) if baseline else None
    if spec is None:
        return _error(400, "unknown_baseline", "unknown baseline: " + baseline)

    mode = str((spec.get("capabilities") or {}).get("mode") or "trace-matrix")
    selected = _pipelines(body.get("pipelines") or [pipelines.PERF], mode)
    if isinstance(selected, str):
        return _error(400, "unsupported_pipeline", selected)

    if upload_id:
        record = repo.get_upload(upload_id)
        if record is None:
            return _error(400, "unknown_upload", "unknown upload: " + upload_id)
        root_dir = settings.upload_dir
        tree = (root_dir / str(record["path"])) if root_dir is not None else None
        if tree is None or not tree.is_dir():
            return _error(404, "upload_missing", "upload payload is gone")
        label = str(
            body.get("branch_label")
            or ("upload:" + Path(str(record["name"])).stem)
        ).strip()
        if not _LABEL.fullmatch(label):
            label = "upload"
        sha = str(record["sha256"])[:40]
        source: dict[str, Any] = {
            "kind": "upload",
            "upload_id": upload_id,
            "local_path": str(tree),
        }
        commit_url = ""
        kind = "upload"
    else:
        resolved = _resolve_commit(settings, commit)
        if resolved is None:
            return _error(400, "unknown_commit", "cannot resolve commit: " + commit)
        branch, sha = resolved
        label = str(body.get("branch_label") or branch).strip() or branch
        if not _LABEL.fullmatch(label):
            label = "upload"
        source = {"kind": "git", "commit": commit}
        kind = "git"
        commit_url = "https://github.com/" + settings.github_repo + "/commit/" + sha

    callback = str(body.get("callback_url") or "").strip()
    if callback:
        source["callback_url"] = callback

    try:
        params = _params(body.get("params"))
    except ParamError as exc:
        return _error(400, "bad_params", str(exc))

    delivery = "local:" + uuid.uuid4().hex[:12]
    created: list[dict[str, str]] = []
    for pipeline in selected:
        delivery_id = delivery if pipeline == pipelines.PERF else delivery + ":" + pipeline
        task_id = repo.insert_task(
            delivery_id=delivery_id,
            pipeline=pipeline,
            baseline=baseline,
            branch=label,
            sha=sha,
            kind=kind,
            commit_url=commit_url,
            params=params,
            source=source,
        )
        repo.add_event(task_id, "queued", {"pipeline": pipeline, "baseline": baseline})
        created.append({"pipeline": pipeline, "task_id": task_id})

    return {
        "ok": True,
        "branch": label,
        "sha": sha,
        "baseline": baseline,
        "tasks": created,
        "warnings": [],
    }
