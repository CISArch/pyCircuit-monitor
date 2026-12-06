from __future__ import annotations

import os
from pathlib import Path
import shutil
from types import SimpleNamespace
import tempfile
import time
import unittest
from unittest import mock

from auto_perf import logspace

GIB = 1024**3


def _task_dir(root: Path, stamp: str, branch: str = "br", sha: str = "12345678") -> Path:
    directory = root / ("task-" + stamp + "Z-" + branch + "-" + sha)
    directory.mkdir(parents=True)
    (directory / "execution.log").write_text("branch=" + branch + "\n", encoding="utf-8")
    (directory / "result.json").write_text("{}\n", encoding="utf-8")
    return directory


def _pass_ir(directory: Path, size: int, sub: str = "cpp") -> Path:
    snapshot = directory / "pass_ir" / sub
    snapshot.mkdir(parents=True)
    # Sparse file: st_size is what the budget counts, real blocks stay tiny.
    with (snapshot / "01.pass.mlir").open("wb") as handle:
        handle.seek(size - 1)
        handle.write(b"\0")
    return directory / "pass_ir"


def _config(root: Path, *, max_gb: int = 100, retention_days: int = 30):
    return SimpleNamespace(
        log_dir=root, log_max_gb=max_gb, log_retention_days=retention_days
    )


class LogBudgetTests(unittest.TestCase):
    def test_under_budget_keeps_every_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = _task_dir(root, "20260101T000000000001")
            _pass_ir(directory, GIB)

            summary = logspace.enforce_budget(_config(root, max_gb=2))

            self.assertEqual(summary["pruned"], 0)
            self.assertTrue((directory / "pass_ir").is_dir())

    def test_budget_prunes_oldest_pass_ir_first_and_keeps_newest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            oldest = _task_dir(root, "20260101T000000000001")
            middle = _task_dir(root, "20260102T000000000002")
            newest = _task_dir(root, "20260103T000000000003")
            for directory in (oldest, middle, newest):
                _pass_ir(directory, GIB)

            summary = logspace.enforce_budget(_config(root, max_gb=2))

            self.assertEqual(summary["pruned"], 2)
            self.assertFalse((oldest / "pass_ir").exists())
            self.assertFalse((middle / "pass_ir").exists())
            self.assertTrue((newest / "pass_ir").is_dir())
            self.assertEqual(summary["errors"], [])

    def test_budget_only_removes_pass_ir_and_nothing_else(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            old = _task_dir(root, "20260101T000000000001")
            _pass_ir(old, GIB)
            (old / "area").mkdir()
            (old / "area" / "area_result.json").write_text("{}", encoding="utf-8")
            _task_dir(root, "20260102T000000000002")
            (root / "auto_perf.db").write_text("state", encoding="utf-8")

            logspace.enforce_budget(_config(root, max_gb=0))
            self.assertTrue((old / "pass_ir").is_dir())

            logspace.enforce_budget(_config(root, max_gb=1))
            self.assertFalse((old / "pass_ir").exists())
            self.assertTrue((old / "execution.log").is_file())
            self.assertTrue((old / "result.json").is_file())
            self.assertTrue((old / "area" / "area_result.json").is_file())
            self.assertTrue((root / "auto_perf.db").is_file())

    def test_pruned_task_log_records_the_budget_note(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            old = _task_dir(root, "20260101T000000000001")
            _pass_ir(old, GIB)
            _task_dir(root, "20260102T000000000002")

            logspace.enforce_budget(_config(root, max_gb=1))

            text = (old / "execution.log").read_text(encoding="utf-8")
            self.assertIn(logspace.BUDGET_NOTE, text)
            self.assertIn("pass_ir", text)

    def test_disabled_budget_is_a_no_op(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            old = _task_dir(root, "20260101T000000000001")
            _pass_ir(old, GIB)

            summary = logspace.enforce_budget(_config(root, max_gb=0))

            self.assertEqual(summary["pruned"], 0)
            self.assertTrue((old / "pass_ir").is_dir())


class ExpiryTests(unittest.TestCase):
    def test_expiry_uses_task_timestamp_not_directory_mtime(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            old_name = _task_dir(root, "20200101T000000000001")
            fresh = _task_dir(root, "20990101T000000000001")
            # Old task name but freshly touched directory: must still expire.
            os.utime(old_name, None)
            # Fresh task name but ancient mtime: must survive.
            stale = time.time() - 400 * 86400
            os.utime(fresh, (stale, stale))

            removed, errors = logspace.cleanup_expired(_config(root, retention_days=30))

            self.assertEqual(removed, 1)
            self.assertFalse(old_name.exists())
            self.assertTrue(fresh.exists())
            self.assertEqual(errors, [])

    def test_expiry_leaves_foreign_entries_alone(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            keeper = root / "not-a-task-dir"
            keeper.mkdir()
            (keeper / "keep.txt").write_text("keep", encoding="utf-8")
            stale = time.time() - 400 * 86400
            os.utime(keeper, (stale, stale))
            database = root / "auto_perf.db"
            database.write_text("state", encoding="utf-8")
            os.utime(database, (stale, stale))

            removed, _ = logspace.cleanup_expired(_config(root, retention_days=30))

            self.assertEqual(removed, 0)
            self.assertTrue(keeper.is_dir())
            self.assertTrue(database.is_file())


class ExpiryRaceTests(unittest.TestCase):
    def test_tree_deleted_by_a_parallel_sweep_is_not_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            gone = _task_dir(root, "20200101T000000000001")
            stuck = _task_dir(root, "20200102T000000000002")
            real_rmtree = shutil.rmtree

            def rmtree(path):
                # gone: another sweep wins the race and deletes it first.
                if Path(path) == gone:
                    real_rmtree(path)
                    raise FileNotFoundError(path)
                raise PermissionError(path)

            with mock.patch.object(logspace.shutil, "rmtree", rmtree):
                removed, errors = logspace.cleanup_expired(
                    _config(root, retention_days=30)
                )

            self.assertEqual(removed, 1)
            self.assertFalse(gone.exists())
            self.assertTrue(stuck.exists())
            self.assertEqual(len(errors), 1)
            self.assertIn(stuck.name, errors[0])


if __name__ == "__main__":
    unittest.main()
