#!/usr/bin/env python3
"""Single-command entry point for the pycircuit polling monitor."""

from __future__ import annotations

import os
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def load_private_env(path: Path = ROOT / ".env") -> None:
    """Load a non-executable KEY=VALUE file without overriding the shell."""

    if not path.is_file():
        return
    for number, raw_line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"{path}:{number}: expected KEY=VALUE")
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not _ENV_KEY.fullmatch(key):
            raise ValueError(f"{path}:{number}: invalid environment key")
        if value.startswith(("'", '"')):
            quote = value[0]
            if len(value) < 2 or not value.endswith(quote):
                raise ValueError(f"{path}:{number}: unterminated quoted value")
            value = value[1:-1]
        os.environ.setdefault(key, value)


def run() -> int:
    """Load local configuration and delegate to the package entry point."""

    load_private_env()
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))
    from auto_perf.main import main

    return main()


if __name__ == "__main__":
    raise SystemExit(run())
