from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from auto_perf import pipelines
from auto_perf.backend_runner import (
    _parse_timing,
    _parse_utilization,
    _parse_yosys_stat,
    _patch_sync_mem,
)
from auto_perf.feishu import build_backend_card, build_mt_card
from auto_perf.http_api import _select_pipelines
from auto_perf.store import Store, Task


SHA = "a" * 40


def _store(temp: Path) -> Store:
    store = Store(temp / "state.sqlite3")
    store.initialize()
    return store


class PipelineConfigTests(unittest.TestCase):
    def test_threads_are_normalized_and_bounded(self) -> None:
        tiers, errors = pipelines.validate_threads("8, 2 4,2")
        self.assertEqual(errors, [])
        self.assertEqual(tiers, [2, 4, 8])
        _, errors = pipelines.validate_threads([65, "x"])
        self.assertTrue(errors)
        tiers, errors = pipelines.validate_threads([0, 2])
        self.assertEqual(tiers, [0, 2])
        self.assertEqual(errors, [])

    def test_patterns_reject_invalid_regex_and_count(self) -> None:
        patterns, errors = pipelines.validate_patterns(["^zzj/", "mult"])
        self.assertEqual(errors, [])
        self.assertEqual(len(patterns), 2)
        _, errors = pipelines.validate_patterns(["[unterminated"])
        self.assertTrue(errors)
        _, errors = pipelines.validate_patterns([f"p{i}" for i in range(40)])
        self.assertTrue(errors)

    def test_backend_config_validation(self) -> None:
        config, errors = pipelines.validate_backend(
            {
                "enabled": True,
                "patterns": ["^dev$"],
                "part": "xc7z020clg400-1",
                "clock_ns": 10,
                "directive": "default",
                "max_threads": 8,
            }
        )
        self.assertEqual(errors, [])
        self.assertTrue(config["enabled"])
        self.assertEqual(config["clock_ns"], 10.0)
        _, errors = pipelines.validate_backend(
            {"part": "bad part", "clock_ns": -1, "directive": "nope"}
        )
        self.assertEqual(len(errors), 3)
        disabled, errors = pipelines.validate_backend({"yosys_bin": ""})
        self.assertEqual(errors, [])
        self.assertEqual(disabled["yosys_bin"], "")

    def test_pipelines_for_branch_uses_whitelist(self) -> None:
        mt = pipelines.defaults(pipelines.MT) | {
            "patterns": ["^zzj/"],
            "threads": [1, 2],
        }
        backend = pipelines.defaults(pipelines.BACKEND) | {
            "enabled": True,
            "patterns": ["^zzj/"],
        }
        self.assertEqual(
            pipelines.pipelines_for_branch(
                branch="zzj/mult_thread", mt_config=mt, backend_config=backend
            ),
            ("perf", "mt", "backend"),
        )
        self.assertEqual(
            pipelines.pipelines_for_branch(
                branch="ldz/feat/x", mt_config=mt, backend_config=backend
            ),
            ("perf",),
        )

    def test_delivery_ids_keep_the_perf_prefix(self) -> None:
        self.assertEqual(
            pipelines.delivery_id("poll:b:sha", pipelines.PERF), "poll:b:sha"
        )
        self.assertEqual(
            pipelines.delivery_id("poll:b:sha", pipelines.MT), "poll:b:sha:mt"
        )


class StorePipelineTests(unittest.TestCase):
    def test_old_database_gains_pipeline_column(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "old.sqlite3"
            connection = sqlite3.connect(path)
            connection.execute(
                """
                CREATE TABLE tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    delivery_id TEXT NOT NULL UNIQUE,
                    branch TEXT NOT NULL,
                    sha TEXT NOT NULL,
                    author TEXT NOT NULL,
                    commit_url TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    result_json TEXT,
                    notification_error TEXT
                )
                """
            )
            connection.execute(
                "INSERT INTO tasks(delivery_id, branch, sha, author, commit_url, status, created_at) "
                "VALUES ('old', 'b', 'sha', '', '', 'pass', 'now')"
            )
            connection.commit()
            connection.close()
            store = Store(path)
            store.initialize()
            record = store.task_result("old")
            self.assertIsNotNone(record)
            self.assertEqual(record["pipeline"], "perf")
            self.assertEqual(store.counts_by_pipeline()["perf"]["pass"], 1)

    def test_snapshot_fans_out_to_whitelisted_pipelines(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = _store(Path(temp))
            store.apply_remote_snapshot({"main": SHA}, github_repo="r/x")
            result = store.apply_remote_snapshot(
                {"main": "b" * 40, "zzj/mt": "c" * 40},
                github_repo="r/x",
                pipelines_for=lambda branch, baseline: (
                    (pipelines.PERF, pipelines.MT, pipelines.BACKEND)
                    if branch.startswith("zzj/")
                    else (pipelines.PERF,)
                ),
            )
            self.assertEqual(result.queued, 4)
            self.assertEqual(
                result.queued_by_pipeline,
                {"perf": 2, "mt": 1, "backend": 1},
            )
            self.assertEqual(store.counts_by_pipeline()["mt"]["pending"], 1)

    def test_claim_is_isolated_per_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = _store(Path(temp))
            store.enqueue(
                delivery_id="a",
                branch="b",
                sha=SHA,
                github_repo="r/x",
                pipeline=pipelines.MT,
            )
            self.assertIsNone(store.claim(pipelines.PERF))
            claimed = store.claim(pipelines.MT)
            assert claimed is not None
            self.assertEqual(claimed.pipeline, "mt")

    def test_pipeline_config_revision_and_seed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = _store(Path(temp))
            seed = store.pipeline_config(pipelines.MT)
            self.assertEqual(seed["threads"], [1, 0, 2, 4, 8])
            revision = store.pipeline_revision()
            merged, new_revision = store.save_pipeline_configs(
                {
                    pipelines.MT: {
                        "enabled": True,
                        "patterns": ["^zzj/"],
                        "threads": [1, 4],
                        "timeout_s": 60,
                    }
                }
            )
            self.assertNotEqual(revision, new_revision)
            self.assertEqual(merged[pipelines.MT]["threads"], [1, 4])
            self.assertFalse(
                store.seed_pipeline_config(
                    pipelines.MT, {"threads": [9] * 9}
                )
            )


class SelectPipelinesTests(unittest.TestCase):
    def test_auto_uses_resolver(self) -> None:
        self.assertEqual(
            _select_pipelines(
                "auto", "b", "davinci",
                lambda branch, baseline: ("perf", "backend"),
            ),
            ("perf", "backend"),
        )

    def test_explicit_list_forces_and_validates(self) -> None:
        self.assertEqual(
            _select_pipelines(
                ["backend", "perf", "backend"], "b", "davinci", None
            ),
            ("backend", "perf"),
        )
        with self.assertRaises(ValueError):
            _select_pipelines(["nope"], "b", "davinci", None)


class BackendParsingTests(unittest.TestCase):
    def test_yosys_stat_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "stat.json"
            path.write_text(
                json.dumps(
                    {
                        "modules": {
                            "\\top": {
                                "num_cells": 10,
                                "num_wire_bits": 99,
                                "num_wires": 7,
                                "num_cells_by_type": {
                                    "$dff": 4,
                                    "$mem_v2": 2,
                                    "$mux": 4,
                                },
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            stat = _parse_yosys_stat(path, "top")
            self.assertEqual(stat["num_cells"], 10)
            self.assertEqual(stat["dff"], 4)
            self.assertEqual(stat["memories"], 2)

    def test_yosys_stat_prefers_design_aggregate(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "stat.json"
            path.write_text(
                json.dumps(
                    {
                        "modules": {
                            "\\top": {"num_cells": 1},
                            "\\leaf": {"num_cells": 2},
                        },
                        "design": {
                            "num_cells": 303158,
                            "num_wire_bits": 22946141,
                            "num_wires": 100,
                            "num_cells_by_type": {
                                "$mux": 123241,
                                "$dff": 18269,
                                "$mem_v2": 32,
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            stat = _parse_yosys_stat(path, "top")
            self.assertEqual(stat["num_cells"], 303158)
            self.assertEqual(stat["dff"], 18269)
            self.assertEqual(stat["memories"], 32)
            self.assertFalse(stat["hierarchical"])

    def test_vivado_utilization_and_timing(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            util = Path(temp) / "util.rpt"
            util.write_text(
                "| Slice LUTs*             |   12 |     0 |          0 |     53200 |  0.02 |\n"
                "| Slice Registers         |   16 |     0 |          0 |    106400 |  0.02 |\n"
                "| Block RAM Tile |    0 |     0 |          0 |       140 |  0.00 |\n"
                "| DSPs      |    0 |     0 |          0 |       220 |  0.00 |\n",
                encoding="utf-8",
            )
            utilization = _parse_utilization(util)
            self.assertEqual(utilization["lut"], 12)
            self.assertEqual(utilization["ff"], 16)
            timing = Path(temp) / "timing.rpt"
            timing.write_text(
                "  WNS(ns)      TNS(ns)  TNS Failing Endpoints  "
                "TNS Total Endpoints      WHS(ns)      THS(ns)  "
                "THS Failing Endpoints  THS Total Endpoints\n"
                "    -1.500      -10.000                    5"
                "                  100        0.200      -0.300"
                "                      0                    100\n",
                encoding="utf-8",
            )
            parsed = _parse_timing(timing)
            self.assertEqual(parsed["wns_ns"], -1.5)
            self.assertEqual(parsed["tns_ns"], -10.0)
            self.assertEqual(parsed["whs_ns"], 0.2)
            self.assertEqual(parsed["ths_ns"], -0.3)

    def test_sync_mem_patch_accepts_1r1w_and_rejects_other(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            includes = root / "includes"
            includes.mkdir()
            verilog = root / "top.v"
            verilog.write_text(
                "pyc_sync_mem_nm #(.ADDR_WIDTH(4), .DATA_WIDTH(8), "
                ".DEPTH(16), .R_PORTS(1), .W_PORTS(1), .READ_MODE(1)) u (\n"
                "  .clk(clk)\n);\n",
                encoding="utf-8",
            )
            ok, message = _patch_sync_mem(verilog, includes)
            self.assertTrue(ok, message)
            self.assertTrue((includes / "pyc_sync_mem_nm.v").is_file())
            verilog.write_text(
                "pyc_sync_mem_nm #(.R_PORTS(1), .W_PORTS(2)) u (\n);\n",
                encoding="utf-8",
            )
            ok, message = _patch_sync_mem(verilog, includes)
            self.assertFalse(ok)
            self.assertIn("1R1W", message)


class CardTests(unittest.TestCase):
    def test_mt_card_contains_per_thread_rates(self) -> None:
        result = {
            "status": "pass",
            "branch": "zzj/mt",
            "sha": SHA,
            "author": "a",
            "commit_url": "",
            "total_seconds": 10,
            "compile_seconds": 1,
            "matrix_seconds": 2,
            "threads": [1, 2],
            "rows": [
                {
                    "trace_name": "t1",
                    "threads": 1,
                    "cycles_per_s": 100.0,
                    "speedup": 1.0,
                    "common_metrics_match": True,
                }
            ],
            "mt": {
                "threads": [1, 2],
                "baseline_threads": 1,
                "best_threads": 2,
                "best_speedup": 1.5,
                "runs": [
                    {
                        "threads": 2,
                        "rows": [
                            {
                                "trace_name": "t1",
                                "threads": 2,
                                "cycles_per_s": 150.0,
                                "speedup": 1.5,
                                "common_metrics_match": True,
                            }
                        ],
                    }
                ],
            },
        }
        body = build_mt_card(result)["card"]["body"]["elements"][0]["content"]
        self.assertIn("150", body)
        self.assertIn("1.50x", body)

    def test_backend_card_reports_both_tools(self) -> None:
        result = {
            "status": "pass",
            "branch": "b",
            "sha": SHA,
            "author": "a",
            "commit_url": "",
            "total_seconds": 10,
            "backend": {
                "part": "xc7z020clg400-1",
                "clock_ns": 10.0,
                "tool_versions": {"yosys": "0.52", "vivado": "2026.2"},
                "yosys": {
                    "status": "pass",
                    "seconds": 1,
                    "stat": {
                        "num_cells": 10,
                        "dff": 2,
                        "memories": 1,
                        "num_wire_bits": 20,
                        "cells_by_type": {"$dff": 2},
                    },
                    "area": None,
                },
                "vivado": {
                    "status": "pass",
                    "seconds": 2,
                    "utilization": {"lut": 12, "lut_pct": 0.02},
                    "timing": {"wns_ns": 1.5, "tns_ns": 0.0},
                },
            },
        }
        body = build_backend_card(result)["card"]["body"]["elements"][0]["content"]
        self.assertIn("Yosys", body)
        self.assertIn("Vivado", body)
        self.assertIn("xc7z020clg400-1", body)


if __name__ == "__main__":
    unittest.main()
