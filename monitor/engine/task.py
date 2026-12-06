"""Engine-facing task description, decoupled from the storage layer.

The executors only read the fields below; callers (scheduler, HTTP layer) build
a TaskSpec from whatever record they keep.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import pipelines


@dataclass
class TaskSpec:
    """One unit of work handed to an executor."""

    id: str = ""
    delivery_id: str = ""
    branch: str = ""
    sha: str = ""
    author: str = ""
    commit_url: str = ""
    pipeline: str = pipelines.PERF
    params: dict[str, Any] | None = None
    local_path: str | None = None
    baseline: str = "davinci"
    # Resolved PYC_OPT_* environment injected by the scheduler.
    options_env: dict[str, str] = field(default_factory=dict)
