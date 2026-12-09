"""Pass IR dump command for program baselines."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from monitor.engine.program_runner import _dump_pass_ir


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
