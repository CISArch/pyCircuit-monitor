"""Pass IR dump command for program baselines."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from monitor.engine.program_runner import _dump_pass_ir, _program_env


class _Artifacts:
    def __init__(self, code: int) -> None:
        self.code = code
        self.errors: list[str] = []
        self.command: list[str] | None = None

    def run(self, name, command, cwd, env, timeout_s):
        self.command = command
        return self.code, "stats: regs=1", ""


def _run_dump(tmp_path: Path, code: int = 0) -> _Artifacts:
    design = tmp_path / "stage" / "case" / "device" / "design.pyc"
    design.parent.mkdir(parents=True)
    design.write_text("module {\n}\n", encoding="utf-8")
    config = SimpleNamespace(
        dump_pass_ir_phase="after",
        dump_pass_ir_max_lines=5000,
        cpp_params={"logic_depth": 4096},
        build_timeout_s=60,
    )
    artifacts = _Artifacts(code)
    _dump_pass_ir(
        artifacts, config, SimpleNamespace(pycc="/tools/pycc"),
        tmp_path / "stage", tmp_path / "root",
    )
    return artifacts


def test_pass_ir_dump_uses_cpp_pipeline(tmp_path: Path) -> None:
    artifacts = _run_dump(tmp_path)
    command = artifacts.command
    assert command is not None
    assert artifacts.errors == []
    assert "--emit=cpp" in command
    assert "--emit=none" not in command
    out = Path(command[command.index("-o") + 1])
    assert out.parent == tmp_path / "root" / "pass-ir-emit"
    assert not out.parent.exists()
    assert f"--dump-pass-ir={tmp_path / 'root' / 'pass-ir' / 'cpp'}" in command
    assert "--logic-depth=4096" in command


def test_pass_ir_dump_reports_failure_and_removes_emit_dir(
    tmp_path: Path,
) -> None:
    artifacts = _run_dump(tmp_path, code=1)
    assert len(artifacts.errors) == 1
    assert artifacts.errors[0].startswith("pass IR dump failed: ")
    assert not (tmp_path / "root" / "pass-ir-emit").exists()


def _case_env(tmp_path: Path, dump_pass_ir: bool, monkeypatch) -> dict[str, str]:
    monkeypatch.delenv("PYC_DUMP_PASS_IR", raising=False)
    config = SimpleNamespace(
        dump_pass_ir=dump_pass_ir,
        dump_pass_ir_phase="after",
        dump_pass_ir_max_lines=5000,
        cxx="g++",
        matrix_build_jobs=8,
        cpp_pch=False,
        riscv_gcc=None,
    )
    prepared = SimpleNamespace(
        clone=tmp_path / "clone", pycc=tmp_path / "toolchain" / "bin" / "pycc"
    )
    case = SimpleNamespace(env={"PYC_CASE_MARKER": "1"})
    return _program_env(config, prepared, case, tmp_path / "root")


def test_program_env_forwards_pass_ir_switch(
    tmp_path: Path, monkeypatch
) -> None:
    env = _case_env(tmp_path, True, monkeypatch)
    assert env["PYC_DUMP_PASS_IR"] == str(tmp_path / "root" / "pass-ir")
    assert env["PYC_DUMP_PASS_IR_PHASE"] == "after"
    assert env["PYC_DUMP_PASS_IR_MAX_LINES"] == "5000"
    assert env["PYC_CASE_MARKER"] == "1"


def test_program_env_omits_pass_ir_switch_when_disabled(
    tmp_path: Path, monkeypatch
) -> None:
    assert "PYC_DUMP_PASS_IR" not in _case_env(tmp_path, False, monkeypatch)
