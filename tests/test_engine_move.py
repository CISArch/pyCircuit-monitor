"""Import and pure-function checks for the engine/integrations move."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from monitor.engine import prepare
from monitor.engine.executor import _rates_from_elapsed
from monitor.engine.program_runner import parse_result_lines, rows_from_results
from monitor.engine.task import TaskSpec


def test_rates_from_elapsed() -> None:
    summary = _rates_from_elapsed({"elapsed_ms": 2000, "cycles": 5000, "instructions": 900})
    assert summary["sim_wall_time_s"] == 2.0
    assert summary["cycles_per_s"] == 2500.0
    assert summary["inst_per_s"] == 450.0

    recorded = {"elapsed_ms": 2000, "cycles": 5000, "cycles_per_s": 1.0}
    assert _rates_from_elapsed(recorded)["cycles_per_s"] == 1.0
    assert _rates_from_elapsed({"elapsed_ms": 0, "cycles": 5000}) == {
        "elapsed_ms": 0,
        "cycles": 5000,
    }
    assert _rates_from_elapsed({"cycles": 1}) == {"cycles": 1}


def test_parse_result_lines() -> None:
    output = "\n".join(
        [
            'AUTO_PERF_RESULT {"backend": "cpp", "cycles": 1}',
            "noise line",
            'AUTO_PERF_RESULT {"backend": "cpp", "cycles": 2}',
            'AUTO_PERF_RESULT {"backend": "verilator", "cycles": 3}',
            'AUTO_PERF_RESULT {"backend": "verilator_chisel", "cycles": 4}',
            'AUTO_PERF_RESULT {"backend": "other", "cycles": 4}',
            "AUTO_PERF_RESULT not-json",
        ]
    )
    parsed = parse_result_lines(output)
    assert set(parsed) == {"cpp", "verilator", "verilator_chisel"}
    assert parsed["cpp"]["cycles"] == 2
    assert parsed["verilator"]["cycles"] == 3
    assert parsed["verilator_chisel"]["cycles"] == 4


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


def test_chisel_backend_is_shown_without_comparison():
    row = _row(
        {
            "cpp": _backend(),
            "verilator": _backend(),
            "verilator_chisel": _backend(cycles=1200, cycles_per_s=800.0),
        }
    )
    assert row["common_metrics_match"] is True
    assert row["mismatched_metrics"] == []
    assert row["verilator_chisel_cycles_per_s"] == 800.0
    assert row["verilator_chisel_simulated_cycles"] == 1200
    assert row["verilator_chisel_status"] == "pass"
    assert row["verilator_chisel_error"] == ""


def test_chisel_failure_does_not_fail_row():
    row = _row(
        {
            "cpp": _backend(),
            "verilator": _backend(),
            "verilator_chisel": _backend(
                status="fail", cycles=None, seconds=None, cycles_per_s=None
            ),
        },
        exit_code=1,
    )
    assert row["error"] == ""
    assert row["common_metrics_match"] is True
    assert row["verilator_chisel_error"] == "chisel status fail"


class _Recorder:
    """Collect the commands prepare_source would hand to subprocesses."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str], Path]] = []

    def run(self, stage, command, *, cwd, env, timeout_s):
        self.calls.append((stage, [str(part) for part in command], Path(cwd)))
        if stage == "pycc-build":
            pycc = Path(cwd) / ".pycircuit_out/toolchain/install/bin/pycc"
            pycc.parent.mkdir(parents=True, exist_ok=True)
            pycc.write_text("", encoding="utf-8")
        return 0, "", False


def test_prepare_clone_and_build_commands(tmp_path: Path, monkeypatch) -> None:
    config = SimpleNamespace(
        github_repo="CISArch/pyCircuit",
        build_timeout_s=60,
        pycircuit_build_command=("cmake", "--build", "build"),
    )
    network: list[list[str]] = []

    def fake_network(artifacts, stage, command, **kwargs):
        network.append([str(part) for part in command])
        return 0, "", False

    monkeypatch.setattr(prepare, "_run_network_command", fake_network)

    artifacts = _Recorder()
    task = TaskSpec(branch="main", sha="a" * 40, author="dev")
    root = tmp_path / "work"
    prepared = prepare.prepare_source(task, config, artifacts, root)

    clone_url = "https://github.com/CISArch/pyCircuit.git"
    clone_dir = root / "pycircuit"
    assert network[0] == [
        "git", "clone", "--filter=blob:none", "--no-checkout", clone_url, str(clone_dir),
    ]
    assert network[1] == ["git", "fetch", "--force", "origin", task.sha]
    assert prepared.clone == clone_dir
    assert prepared.pycc == clone_dir / ".pycircuit_out/toolchain/install/bin/pycc"
    build_commands = [command for stage, command, _ in artifacts.calls if stage == "pycc-build"]
    assert build_commands == [list(config.pycircuit_build_command)]
    assert prepared.task.author == "dev"
