"""Advisory process lock preventing concurrent auto-perf workers."""

from __future__ import annotations

import fcntl
from pathlib import Path
from typing import IO


class InstanceLock:
    """Hold an exclusive non-blocking lock for the process lifetime."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.stream: IO[str] = path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.stream.close()
            raise RuntimeError("another auto-perf instance is already running")

    def close(self) -> None:
        if self.stream.closed:
            return
        fcntl.flock(self.stream.fileno(), fcntl.LOCK_UN)
        self.stream.close()
