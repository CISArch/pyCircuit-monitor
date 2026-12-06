"""Command-line entry point: serve, init-db, import-legacy."""

from __future__ import annotations

import argparse

from .settings import Settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="monitor")
    parser.add_argument(
        "command", nargs="?", default="serve", choices=["serve", "init-db", "import-legacy"]
    )
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    settings.ensure_dirs()

    if args.command == "init-db":
        from .store.repo import Repo

        Repo(settings.state_db)
        print("initialized", settings.state_db)
        return 0

    if args.command == "import-legacy":
        from .store.importer import import_legacy

        report = import_legacy(settings)
        print(report.summary())
        return 0 if not report.errors else 1

    import uvicorn

    uvicorn.run(
        "monitor.app:app",
        host=args.host or settings.bind,
        port=args.port or settings.port,
        reload=args.reload,
    )
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
