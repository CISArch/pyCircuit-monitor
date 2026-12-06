from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dataclasses import replace

from auto_perf import baselines
from auto_perf.config import Config
from auto_perf.runner import run_task
from auto_perf.store import Store, Task
from auto_perf.worker import Worker


ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "baselines.yaml"


class RegistryTests(unittest.TestCase):
    def test_registry_lists_private_and_public_baselines(self) -> None:
        registry = baselines.load_registry(REGISTRY)
        self.assertEqual(registry.default, "rocket")
        self.assertEqual(registry.auto, ("rocket",))
        self.assertTrue({"davinci", "rocket"}.issubset(set(registry.specs)))
        davinci = registry.get("davinci")
        self.assertEqual(davinci.visibility, "private")
        self.assertEqual(davinci.mode, "trace-matrix")
        self.assertTrue(davinci.root.is_dir())
        rocket = registry.get("rocket")
        self.assertEqual(rocket.adapter, "pycircuit")
        self.assertEqual(rocket.mode, "program")
        self.assertEqual([case.id for case in rocket.cases], ["dhrystone"])
        self.assertEqual(rocket.supported_pipelines, ("perf",))
        ibex = registry.get("ibex")
        self.assertEqual(ibex.visibility, "public")
        self.assertEqual(ibex.mode, "program")
        self.assertEqual(ibex.top, "ibex_small")
        public = {item["id"] for item in registry.as_public_list()}
        self.assertTrue({"davinci", "rocket"}.issubset(public))

    def test_unknown_baseline_is_rejected(self) -> None:
        registry = baselines.load_registry(REGISTRY)
        with self.assertRaises(baselines.BaselineError):
            registry.get("missing")

    def test_program_adapter_requires_cases_and_stage_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "baselines.yaml"
            path.write_text(
                "default: r\nbaselines:\n  r:\n"
                "    adapter: pycircuit\n    mode: program\n    root: .\n",
                encoding="utf-8",
            )
            with self.assertRaises(baselines.BaselineError):
                baselines.load_registry(path)

    def test_invalid_adapter_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "baselines.yaml"
            path.write_text(
                "default: x\nbaselines:\n  x:\n    adapter: nope\n    root: x\n",
                encoding="utf-8",
            )
            with self.assertRaises(baselines.BaselineError):
                baselines.load_registry(path)


class ConfigSelectionTests(unittest.TestCase):
    def _config(self, baseline: str) -> Config:
        with mock.patch.dict(
            os.environ,
            {
                "AUTO_PERF_BASELINES": str(REGISTRY),
                "AUTO_PERF_BASELINE": baseline,
                "AUTO_PERF_DRY_RUN_FEISHU": "1",
                "AUTO_PERF_LOCAL_ROOTS": str(ROOT),
                "AUTO_PERF_AREA_ENABLED": "0",
                "PATH": os.environ["PATH"],
            },
            clear=True,
        ):
            return Config.from_env()

    def test_davinci_selection_resolves_private_trace_matrix(self) -> None:
        config = self._config("davinci")
        self.assertEqual(config.baseline, "davinci")
        self.assertEqual(config.baseline_mode, "trace-matrix")
        self.assertEqual(config.baseline_top, "v5_superscalar_v5_core")
        self.assertTrue(config.davincioo_root.name)
        self.assertGreater(len(config.traces), 0)
        self.assertIsNotNone(config.baseline_align)
        self.assertTrue(config.baseline_align.is_file())

    def test_ibex_selection_switches_adapter_mode(self) -> None:
        config = self._config("ibex")
        self.assertEqual(config.baseline, "ibex")
        self.assertEqual(config.baseline_mode, "program")
        self.assertEqual(config.baseline_top, "ibex_small")
        self.assertEqual(config.traces, ())
        self.assertIsNotNone(config.baseline_entry)
        if config.baseline_entry.is_file():
            self.assertEqual(config.validate(require_secrets=False), [])

    def test_rocket_selection_resolves_program_cases(self) -> None:
        config = self._config("rocket")
        self.assertEqual(config.baseline, "rocket")
        self.assertEqual(config.baseline_adapter, "pycircuit")
        self.assertEqual(config.baseline_mode, "program")
        self.assertEqual(
            [case.id for case in config.baseline_cases], ["dhrystone"]
        )
        self.assertTrue(config.baseline_stage_paths)
        self.assertIsNotNone(config.baseline_cpp_snapshot)
        self.assertEqual(config.supported_pipelines, ("perf",))
        self.assertEqual(config.traces, ())

    def test_config_can_resolve_another_baseline_per_task(self) -> None:
        config = self._config("davinci")
        ibex = config.for_baseline("ibex")
        self.assertEqual(ibex.baseline, "ibex")
        self.assertEqual(ibex.baseline_mode, "program")
        self.assertEqual(ibex.baseline_top, "ibex_small")
        self.assertEqual(ibex.traces, ())
        self.assertIsNotNone(ibex.baseline_entry)
        with self.assertRaises(baselines.BaselineError):
            config.for_baseline("missing")

    def test_worker_uses_the_task_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = replace(
                self._config("davinci"),
                state_db=root / "state.sqlite3",
                work_dir=root / "work",
                log_dir=root / "logs",
            )
            store = Store(config.state_db)
            store.initialize()
            seen: list[Config] = []

            def runner(_task, task_config, _options=None):
                seen.append(task_config)
                return {
                    "status": "pass",
                    "branch": "b",
                    "sha": "a" * 40,
                    "baseline": task_config.baseline,
                    "rows": [],
                }

            worker = Worker(
                config,
                store,
                lambda _card: "",
                lambda: True,
                runner=runner,
            )
            store.enqueue_local(
                delivery_id="local:x",
                branch_label="b",
                sha="a" * 40,
                callback_url="http://127.0.0.1:9/done",
                params={"baseline": "ibex"},
            )
            task = store.claim()
            assert task is not None
            with mock.patch(
                "auto_perf.callback.post_callback", return_value=None
            ):
                worker._process(task)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].baseline, "ibex")
        self.assertEqual(seen[0].baseline_mode, "program")

    def test_program_baseline_fails_fast_without_trace_runner(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = replace(
                self._config("ibex"),
                work_dir=Path(temp) / "work",
                log_dir=Path(temp) / "logs",
            )
            result = run_task(
                Task(
                    id=1,
                    delivery_id="x",
                    branch="b",
                    sha="a" * 40,
                    author="",
                    commit_url="",
                    attempts=1,
                    pipeline="perf",
                ),
                config,
            )
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["stage"], "unsupported-baseline")
        self.assertEqual(result["baseline"], "ibex")


if __name__ == "__main__":
    unittest.main()
