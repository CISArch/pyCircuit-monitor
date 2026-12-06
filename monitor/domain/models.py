"""Result-document types produced by baseline executors.

These mirror result.json (schema pycircuit.baseline.result/1): one case per
measured row, each carrying its backend metrics plus a deterministic metric
comparison list.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class BackendResult:
    backend: str
    status: str = "missing"
    cycles: int | None = None
    seconds: float | None = None
    cycles_per_s: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    error_detail: str = ""


@dataclass
class CaseResult:
    id: str
    group: str = ""
    label: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    backends: dict[str, BackendResult] = field(default_factory=dict)
    metrics: list[dict[str, Any]] = field(default_factory=list)
    match: bool = False
    error: str = ""
    error_detail: str = ""
    status: str = ""


@dataclass
class ResultDoc:
    status: str = "fail"
    cases: list[CaseResult] = field(default_factory=list)
    artifacts: dict[str, Any] = field(default_factory=dict)
    timing: dict[str, float] = field(default_factory=dict)
    notes: dict[str, Any] = field(default_factory=dict)
