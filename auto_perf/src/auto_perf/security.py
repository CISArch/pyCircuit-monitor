"""Secret redaction and path-display helpers shared by notifications."""

from __future__ import annotations

import os
import re


_PATTERNS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"x-access-token:[^@\s]+"),
    re.compile(
        r"https://open\.(?:feishu\.cn|larksuite\.com)/"
        r"open-apis/bot/v2/hook/[A-Za-z0-9-]+"
    ),
)


def _path_display_map() -> tuple[tuple[str, str], ...]:
    """Container-to-host path pairs from AUTO_PERF_PATH_DISPLAY_MAP.

    Format: "container_prefix=host_prefix[,container2=host2]". Cards are
    rendered inside the container, so their log paths start with container
    prefixes such as /app/auto_perf/logs; rewriting them here makes every
    path shown on a card directly usable on the host.
    """

    raw = os.environ.get("AUTO_PERF_PATH_DISPLAY_MAP", "").strip()
    pairs = []
    for part in raw.split(","):
        part = part.strip()
        if not part or "=" not in part:
            continue
        container_prefix, host_prefix = part.split("=", 1)
        container_prefix = container_prefix.strip().rstrip("/")
        host_prefix = host_prefix.strip().rstrip("/")
        if container_prefix and host_prefix:
            pairs.append((container_prefix, host_prefix))
    return tuple(pairs)


def redact(text: str) -> str:
    """Remove credentials and rewrite container paths for display."""

    output = text
    for container_prefix, host_prefix in _path_display_map():
        output = output.replace(container_prefix + "/", host_prefix + "/")
        if output.endswith(container_prefix):
            output = output[: -len(container_prefix)] + host_prefix
    for pattern in _PATTERNS:
        output = pattern.sub("[redacted]", output)
    return output


def log_tail(text: str, limit: int = 2000) -> str:
    """Return a bounded, redacted diagnostic tail."""

    return redact(text[-limit:])
