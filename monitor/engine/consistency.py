"""Consistency classification for paired result rows.

A backend that ran out of its time budget reports `status=timeout` (or
`verdict=budget_exhausted`) with a partial cycle count.  Such a row has no
cycle comparison to make, so it must not be presented as a functional error.
"""

from __future__ import annotations

from typing import Any

MATCH = "match"
DIFF = "diff"
ERROR = "error"
TIMEOUT = "timeout"
UNKNOWN = "unknown"


def backend_timed_out(result: dict[str, Any] | None) -> bool:
    """True when one backend result declares budget exhaustion."""

    payload = result or {}
    status = str(payload.get("status") or "").strip().lower()
    verdict = str(payload.get("verdict") or "").strip().lower()
    return status == "timeout" or verdict == "budget_exhausted"


def _text_timed_out(value: object) -> bool:
    text = str(value or "").lower()
    return "timeout" in text or "timed out" in text


def cpp_partial(row: dict[str, Any]) -> bool:
    """True when the C++ cycle count is only a partial run.

    Legacy rows carry neither `cpp_completed` nor the timeout flags, so the
    error text is the only signal that the backend stopped early.
    """

    completed = row.get("cpp_completed")
    if completed is not None:
        return completed is False
    if row.get("cpp_timed_out"):
        return True
    return _text_timed_out(row.get("error"))


def classify(row: dict[str, Any]) -> str:
    """Classify one paired row as match/diff/error/timeout/unknown.

    Rows written before the timeout flags existed only carry an error string,
    so the text fallback keeps legacy results classified correctly.
    """

    if row.get("common_metrics_match") is True:
        return MATCH
    if row.get("cpp_timed_out") or row.get("verilator_timed_out"):
        return TIMEOUT
    error = row.get("error")
    verilator_error = row.get("verilator_error")
    if _text_timed_out(error) or _text_timed_out(verilator_error):
        return TIMEOUT
    if error or verilator_error:
        return ERROR
    if row.get("mismatched_metrics"):
        return ERROR
    if row.get("common_metrics_match") is False:
        return DIFF
    return UNKNOWN
