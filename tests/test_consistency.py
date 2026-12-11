"""Consistency classification: MATCH / ERROR / TIMEOUT for paired rows."""

from __future__ import annotations

from monitor.engine.consistency import classify, cpp_partial
from monitor.engine.program_runner import _skipped_row, rows_from_results


def _backend(**overrides):
    payload = {
        "status": "pass",
        "cycles": 1000,
        "seconds": 1.0,
        "cycles_per_s": 1000.0,
        "verdict": "ok",
        "completed": True,
    }
    payload.update(overrides)
    return payload


def _row(results, **options):
    args = {"exit_code": 0, "timed_out": False, "output": ""}
    args.update(options)
    return rows_from_results("dhrystone", results, **args)


def test_equal_cycles_match():
    row = _row({"cpp": _backend(), "verilator": _backend()})
    assert row["common_metrics_match"] is True
    assert row["consistency"] == "match"
    assert row["mismatched_metrics"] == []


def test_cycle_mismatch_is_error():
    row = _row({"cpp": _backend(cycles=1000), "verilator": _backend(cycles=1200)})
    assert row["common_metrics_match"] is False
    assert row["mismatched_metrics"] == ["cycles"]
    assert row["consistency"] == "error"


def test_compile_failure_is_error():
    row = _row({"cpp": _backend(status="fail"), "verilator": _backend()})
    assert row["error"] == "cpp status fail"
    assert row["consistency"] == "error"


def test_budget_timeout_is_timeout_not_error():
    row = _row(
        {
            "cpp": _backend(
                status="timeout",
                verdict="budget_exhausted",
                completed=False,
                cycles=84224,
            ),
            "verilator": _backend(cycles=465703),
        }
    )
    assert row["common_metrics_match"] is False
    assert row["consistency"] == "timeout"
    assert row["error"] == "cpp timeout (budget_exhausted)"
    assert row["cpp_completed"] is False
    # The partial cycle count is kept for display, just not compared.
    assert row["simulated_cycles"] == 84224
    assert row["mismatched_metrics"] == []


def test_legacy_timeout_text_still_classified():
    assert classify({"common_metrics_match": False, "error": "cpp status timeout"}) == "timeout"


def test_skipped_case_is_timeout():
    assert _skipped_row("median")["consistency"] == "timeout"


def test_cpp_partial_inferred_from_legacy_row():
    assert cpp_partial({"error": "cpp status timeout"}) is True
    assert cpp_partial({"error": "program case timed out"}) is True
    assert cpp_partial({"error": "cpp status fail"}) is False
    # An explicit flag wins over the error text.
    assert cpp_partial({"cpp_completed": True, "error": "cpp status timeout"}) is False
    # A Verilator-side timeout leaves the C++ cycle count complete.
    assert cpp_partial({"verilator_error": "verilator timeout"}) is False
