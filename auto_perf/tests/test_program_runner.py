from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from auto_perf.config import Config
from auto_perf.program_runner import (
    parse_result_lines,
    rows_from_results,
    run_program_task,
)
from auto_perf.store import Task


SHA = "a" * 40


def _registry(root: Path, script: str) -> Path:
    baseline = root / "baseline-root"
    (baseline / "flows" / "scripts").mkdir(parents=True)
    (baseline / "flows" / "scripts" / "case.sh").write_text(
        script, encoding="utf-8"
    )
    path = root / "baselines.yaml"
    path.write_text(
        "version: 1\n"
        "default: fake\n"
        "auto: [fake]\n"
        "baselines:\n"
        "  fake:\n"
        "    adapter: pycircuit\n"
        "    mode: program\n"
        "    root: " + str(baseline) + "\n"
        "    stage_paths: [flows/scripts]\n"
        "    cases:\n"
        "      - id: demo\n"
        "        command: [\"bash\", \"flows/scripts/case.sh\"]\n"
        "        timeout_s: 30\n",
        encoding="utf-8",
    )
    return path


def _config(root: Path, script: str) -> Config:
    registry = _registry(root, script)
    with mock.patch.dict(
        os.environ,
        {
            "AUTO_PERF_BASELINES": str(registry),
            "AUTO_PERF_BASELINE": "fake",
            "AUTO_PERF_DRY_RUN_FEISHU": "1",
            "AUTO_PERF_LOCAL_ROOTS": str(root),
            "AUTO_PERF_DUMP_PASS_IR": "0",
            "PATH": os.environ["PATH"],
        },
        clear=True,
    ):
        config = Config.from_env()
    return config


def _task() -> Task:
    return Task(
        id=1,
        delivery_id="local:x",
        branch="b",
        sha=SHA,
        author="",
        commit_url="",
        attempts=1,
        pipeline="perf",
        baseline="fake",
    )


def _prepared(config: Config):
    clone = config.work_dir / "clone"
    return SimpleNamespace(
        task=_task(),
        clone=clone,
        pycc=clone / ".pycircuit_out/toolchain/install/bin/pycc",
        compile_seconds=1.0,
        build_output="build ok",
        extra={},
    )


def _case_script(cpp_cycles: int, vl_cycles: int, cpp_status: str = "pass",
                 vl_status: str = "pass") -> str:
    return (
        "echo 'AUTO_PERF_RESULT "
        '{"case":"demo","backend":"cpp","status":"' + cpp_status + '",'
        '"cycles":' + str(cpp_cycles) + ',"seconds":0.1,"cycles_per_s":1000}'
        "'\n"
        "echo 'AUTO_PERF_RESULT "
        '{"case":"demo","backend":"verilator","status":"' + vl_status + '",'
        '"cycles":' + str(vl_cycles) + ',"seconds":0.01,"cycles_per_s":10000}'
        "'\n"
    )


class ProgramRunnerTests(unittest.TestCase):
    def test_parse_result_lines_keeps_last_per_backend(self) -> None:
        output = (
            'AUTO_PERF_RESULT {"backend":"cpp","status":"fail","cycles":1}\n'
            'AUTO_PERF_RESULT {"backend":"cpp","status":"pass","cycles":2}\n'
            "AUTO_PERF_RESULT not-json\n"
            'AUTO_PERF_RESULT {"backend":"other","cycles":9}\n'
            'AUTO_PERF_RESULT {"backend":"verilator","cycles":2}\n'
        )
        results = parse_result_lines(output)
        self.assertEqual(results["cpp"]["cycles"], 2)
        self.assertEqual(results["verilator"]["cycles"], 2)
        self.assertNotIn("other", results)

    def test_rows_match_on_equal_cycles(self) -> None:
        row = rows_from_results(
            "demo",
            {
                "cpp": {"backend": "cpp", "status": "pass", "cycles": 386391,
                        "seconds": 0.4, "cycles_per_s": 900000},
                "verilator": {"backend": "verilator", "status": "pass",
                              "cycles": 386391, "seconds": 0.1,
                              "cycles_per_s": 3800000},
            },
            exit_code=0,
            timed_out=False,
            output="",
        )
        self.assertTrue(row["common_metrics_match"])
        self.assertAlmostEqual(row["pycircuit_to_verilator_ratio"], 900000 / 3800000)

    def test_rows_report_cycle_mismatch_and_missing_backend(self) -> None:
        mismatch = rows_from_results(
            "demo",
            {
                "cpp": {"status": "pass", "cycles": 10, "cycles_per_s": 1},
                "verilator": {"status": "pass", "cycles": 11, "cycles_per_s": 1},
            },
            exit_code=0,
            timed_out=False,
            output="",
        )
        self.assertFalse(mismatch["common_metrics_match"])
        self.assertEqual(mismatch["mismatched_metrics"], ["cycles"])
        missing = rows_from_results(
            "demo",
            {"cpp": {"status": "pass", "cycles": 10, "cycles_per_s": 1}},
            exit_code=0,
            timed_out=False,
            output="tail",
        )
        self.assertFalse(missing["common_metrics_match"])
        self.assertIn("verilator", missing["verilator_error"])

    def test_program_task_runs_case_and_names_dir_with_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = _config(root, _case_script(100, 100))
            config = config.__class__(
                **{
                    **config.__dict__,
                    "work_dir": root / "work",
                    "log_dir": root / "logs",
                    "state_db": root / "state.sqlite3",
                }
            )
            task = _task()
            with mock.patch(
                "auto_perf.program_runner.prepare_source",
                return_value=_prepared(config),
            ):
                result = run_program_task(task, config)
            self.assertEqual(result["status"], "pass", result.get("error"))
            self.assertEqual(result["baseline"], "fake")
            self.assertEqual(result["adapter"], "pycircuit")
            row = result["rows"][0]
            self.assertTrue(row["common_metrics_match"])
            self.assertEqual(row["simulated_cycles"], 100)
            dirs = list((root / "logs").glob("task-*"))
            self.assertEqual(len(dirs), 1)
            self.assertTrue(dirs[0].name.endswith("--fake"))
            log = (dirs[0] / "execution.log").read_text(encoding="utf-8")
            self.assertIn("program-case:demo", log)
            self.assertIn("baseline=fake", log)

    def test_program_task_marks_cycle_mismatch_partial(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = _config(root, _case_script(100, 101))
            config = config.__class__(
                **{
                    **config.__dict__,
                    "work_dir": root / "work",
                    "log_dir": root / "logs",
                    "state_db": root / "state.sqlite3",
                }
            )
            with mock.patch(
                "auto_perf.program_runner.prepare_source",
                return_value=_prepared(config),
            ):
                result = run_program_task(_task(), config)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(
                result["rows"][0]["mismatched_metrics"], ["cycles"]
            )

    def test_program_task_fails_when_one_backend_missing(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            script = (
                "echo 'AUTO_PERF_RESULT "
                '{"case":"demo","backend":"cpp","status":"pass","cycles":5,'
                '"seconds":0.1,"cycles_per_s":50}'+"'\n"
            )
            config = _config(root, script)
            config = config.__class__(
                **{
                    **config.__dict__,
                    "work_dir": root / "work",
                    "log_dir": root / "logs",
                    "state_db": root / "state.sqlite3",
                }
            )
            with mock.patch(
                "auto_perf.program_runner.prepare_source",
                return_value=_prepared(config),
            ):
                result = run_program_task(_task(), config)
            self.assertEqual(result["status"], "fail")
            self.assertIn("verilator", result["rows"][0]["verilator_error"])


if __name__ == "__main__":
    unittest.main()
