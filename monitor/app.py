"""FastAPI application: API routers, static SPA hosting, app state."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse

from . import __version__
from .api import admin, artifacts, cpp, health, ir, logs, stats, submit, tasks, uploads
from .settings import Settings
from .store.registry_sync import sync_registry
from .store.repo import Repo

API_PREFIX = "/api/v1"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.ensure_dirs()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        from .api.uploads import cleanup_uploads

        cleanup_uploads(settings, app.state.repo)
        scheduler = None
        if settings.scheduler_enabled:
            from .engine.notify import notify_finished
            from .engine.scheduler import Scheduler

            scheduler = Scheduler(
                settings,
                app.state.repo,
                notify=lambda task, result: notify_finished(
                    settings, app.state.repo, task, result
                ),
            )
            scheduler.start()
            app.state.scheduler = scheduler
        bot = None
        if settings.feishu_bot_enabled and settings.feishu_app_id:
            bot = _start_command_bot(settings, app.state.repo)
        watcher = None
        if settings.poller_enabled:
            from .engine.watcher import Watcher

            watcher = Watcher(settings, app.state.repo)
            watcher.start()
            app.state.watcher = watcher
        try:
            yield
        finally:
            if bot is not None:
                bot.stop()
            if watcher is not None:
                watcher.stop()
            if scheduler is not None:
                scheduler.stop()

    app = FastAPI(
        title="pyCircuit monitor",
        version=__version__,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
        telemetry={
            "tracing": False,
            "metrics": False,
            "logs": False,
            "operation_spans": False,
        },
    )
    app.state.settings = settings
    app.state.repo = Repo(settings.state_db)
    sync_registry(settings)
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    for module in (health, tasks, logs, stats, admin, cpp, ir, artifacts, submit, uploads):
        app.include_router(module.router, prefix=API_PREFIX)

    _mount_frontend(app, settings)
    return app


def _start_command_bot(settings: Settings, repo: Repo):
    from .engine import pipelines
    from .engine.runtime import config_for
    from .integrations.command_bot import FeishuCommandBot
    from .integrations.repo_store import RepoStore

    baseline = repo.get_setting("baselines:default") or "rocket"
    config = config_for(settings, baseline)
    cache: dict[str, object] = {}

    def pipelines_for(branch: str, selected_baseline: str) -> tuple[str, ...]:
        configs = repo.pipeline_configs()
        mt = (configs.get("mt") or {}).get("config") or {}
        backend = (configs.get("backend") or {}).get("config") or {}
        chosen = pipelines.pipelines_for_branch(
            branch=branch, mt_config=mt, backend_config=backend
        )
        key = selected_baseline or baseline
        if key not in cache:
            cache[key] = config_for(settings, key)
        supported = cache[key].supported_pipelines
        return tuple(name for name in chosen if name in supported)

    bot = FeishuCommandBot(
        config, RepoStore(repo), lambda: None, pipelines_for=pipelines_for
    )
    bot.start()
    return bot


def _mount_frontend(app: FastAPI, settings: Settings) -> None:
    dist = settings.frontend_dist
    index = dist / "index.html"

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            return JSONResponse(
                {"error": path, "code": "not_found"}, status_code=404
            )
        if path:
            target = (dist / path).resolve()
            if target.is_file() and dist in target.parents:
                if path == "index.html" or not path.startswith("assets/"):
                    return FileResponse(target, headers={"Cache-Control": "no-cache"})
                return FileResponse(target)
        if index.is_file():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return JSONResponse(
            {
                "error": "run: npm --prefix frontend run build",
                "code": "frontend_not_built",
            },
            status_code=503,
        )


app = create_app()
