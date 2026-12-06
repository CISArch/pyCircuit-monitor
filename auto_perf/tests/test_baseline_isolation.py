from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from auto_perf.feishu import (
    build_branch_best_markdown,
    build_card,
    build_history_markdown,
    build_status_markdown,
)
from auto_perf.store import Store


SHA_A = "a" * 40
SHA_B = "b" * 40


def _store(root: Path) -> Store:
    store = Store(root / "state.sqlite3")
    store.initialize()
    return store


class StoreBaselineTests(unittest.TestCase):
    def test_baselines_are_scoped_by_id(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = _store(Path(temp))
            davinci = {"rows": [{"cycles_per_s": 10}]}
            rocket = {"rows": [{"cycles_per_s": 20}]}
            store.save_baseline("b", SHA_A, davinci, "davinci")
            store.save_baseline("b", SHA_B, rocket, "rocket")
            self.assertEqual(store.baseline("b", "rocket"), rocket)
            self.assertEqual(store.baseline("b", "davinci"), davinci)
            self.assertEqual(store.baseline("b"), davinci)

    def test_enqueued_tasks_keep_their_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = _store(Path(temp))
            store.enqueue(
                delivery_id="poll:b:sha:davinci",
                branch="b",
                sha=SHA_A,
                github_repo="r/x",
                baseline="davinci",
            )
            store.enqueue(
                delivery_id="poll:b:sha:rocket",
                branch="b",
                sha=SHA_A,
                github_repo="r/x",
                baseline="rocket",
            )
            first = store.claim()
            second = store.claim()
            assert first is not None and second is not None
            self.assertEqual({first.baseline, second.baseline},
                             {"davinci", "rocket"})
            self.assertEqual(
                {task["baseline"] for task in store.active_tasks()},
                {"davinci", "rocket"},
            )

    def test_snapshot_queues_each_baseline_once(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = _store(Path(temp))
            store.apply_remote_snapshot({"main": SHA_A}, github_repo="r/x")
            result = store.apply_remote_snapshot(
                {"main": SHA_B},
                github_repo="r/x",
                baselines=("davinci", "rocket"),
            )
            self.assertEqual(result.queued, 2)
            self.assertEqual(result.queued_by_pipeline, {"perf": 2})
            again = store.apply_remote_snapshot(
                {"main": SHA_B},
                github_repo="r/x",
                baselines=("davinci", "rocket"),
            )
            self.assertEqual(again.queued, 0)

    def test_finished_queries_filter_by_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = _store(Path(temp))
            for baseline in ("davinci", "rocket"):
                store.enqueue(
                    delivery_id=f"local:{baseline}",
                    branch="b",
                    sha=SHA_A,
                    github_repo="r/x",
                    baseline=baseline,
                )
                task = store.claim()
                assert task is not None
                store.finish(
                    task.id,
                    status="pass",
                    result={"baseline": baseline, "rows": []},
                )
            davinci = store.latest_finished("b", SHA_A, baseline="davinci")
            rocket = store.latest_finished("b", SHA_A, baseline="rocket")
            assert davinci is not None and rocket is not None
            self.assertEqual(davinci["baseline"], "davinci")
            self.assertEqual(rocket["baseline"], "rocket")
            recent = store.recent_finished(baseline="rocket")
            self.assertEqual([row["baseline"] for row in recent], ["rocket"])

    def test_old_database_gains_baseline_and_scoped_baselines_table(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = _store(root)
            with store._connection() as connection:
                connection.execute("DROP TABLE baselines")
                connection.execute(
                    """
                    CREATE TABLE baselines (
                        branch TEXT PRIMARY KEY,
                        sha TEXT NOT NULL,
                        result_json TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    "INSERT INTO baselines VALUES (?, ?, ?, ?)",
                    ("b", SHA_A, json.dumps({"rows": []}), "now"),
                )
            Store(root / "state.sqlite3").initialize()
            self.assertEqual(store.baseline("b"), {"rows": []})
            self.assertEqual(store.task_result("missing"), None)


class BaselineOutputTests(unittest.TestCase):
    def test_history_and_best_headings_name_the_baseline(self) -> None:
        record = {
            "branch": "b",
            "sha": SHA_A,
            "status": "pass",
            "started_at": "2026-08-28T01:00:00+00:00",
            "finished_at": "2026-08-28T01:01:00+00:00",
            "baseline": "rocket",
            "result": {"rows": []},
        }
        history = build_history_markdown([record], "rocket")
        self.assertIn("baseline：rocket", history)
        best = build_branch_best_markdown(
            [
                {
                    "branch": "b",
                    "sha": SHA_A,
                    "tested": True,
                    "status": "pass",
                    "finished_at": record["finished_at"],
                    "pycircuit": 1.0,
                    "verilator": 2.0,
                    "ratio": 0.5,
                }
            ],
            "rocket",
        )
        self.assertIn("baseline：rocket", best)

    def test_status_rows_show_baseline(self) -> None:
        markdown = build_status_markdown(
            [
                {
                    "delivery_id": "poll:b:sha:rocket",
                    "branch": "b",
                    "sha": SHA_A,
                    "status": "running",
                    "pipeline": "perf",
                    "baseline": "rocket",
                    "started_at": "2026-08-28T01:00:00+00:00",
                }
            ],
            {"pass": 0},
        )
        self.assertIn("| 位置 | 流水线 | Baseline |", markdown)
        self.assertIn("| rocket |", markdown)

    def test_card_shows_baseline_and_case_table(self) -> None:
        card = build_card(
            {
                "status": "pass",
                "baseline": "rocket",
                "adapter": "pycircuit",
                "branch": "b",
                "sha": SHA_A,
                "author": "",
                "commit_url": "",
                "rows": [
                    {
                        "variant": "dhrystone",
                        "trace_name": "dhrystone",
                        "common_metrics_match": True,
                        "cycles_per_s": 1000,
                        "verilator_cycles_per_s": 4000,
                        "pycircuit_to_verilator_ratio": 0.25,
                    }
                ],
            },
            None,
        )
        encoded = json.dumps(card, ensure_ascii=False)
        self.assertIn("**Baseline：** rocket", encoded)
        self.assertIn("用例 / trace", encoded)
        self.assertIn("program baseline", encoded)


if __name__ == "__main__":
    unittest.main()
