from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from auto_perf.runner import _save_generated_cpp


def _artifacts(directory: Path):
    return SimpleNamespace(directory=directory, errors=[])


class CppSnapshotTests(unittest.TestCase):
    def test_saves_sources_with_index_and_digests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "align" / "dev-cpp" / "cpp"
            (source / "nested").mkdir(parents=True)
            (source / "a.cpp").write_text("int main() {}\n", encoding="utf-8")
            (source / "b.hpp").write_text("#pragma once\n", encoding="utf-8")
            (source / "nested" / "c.inc").write_text("x\n", encoding="utf-8")
            (source / "manifest.json").write_text("{}", encoding="utf-8")
            task_dir = root / "task-20260101T000000000000Z-br-12345678"
            task_dir.mkdir()
            artifacts = _artifacts(task_dir)

            _save_generated_cpp(artifacts, root / "align", "top_mod")

            self.assertEqual(artifacts.errors, [])
            index = json.loads((task_dir / "cpp" / "index.json").read_text(encoding="utf-8"))
            self.assertEqual(index["module"], "top_mod")
            paths = [entry["path"] for entry in index["files"]]
            self.assertEqual(paths, ["a.cpp", "b.hpp", "nested/c.inc"])
            self.assertEqual(index["total_bytes"], sum(entry["size"] for entry in index["files"]))
            for entry in index["files"]:
                original = (source / entry["path"]).read_bytes()
                stored = (task_dir / "cpp" / entry["stored"]).read_bytes()
                self.assertEqual(gzip.decompress(stored), original)
                self.assertEqual(entry["size"], len(original))
                self.assertEqual(entry["sha1"], hashlib.sha1(original).hexdigest())

    def test_missing_source_is_only_a_note(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task_dir = root / "task-20260101T000000000000Z-br-12345678"
            task_dir.mkdir()
            artifacts = _artifacts(task_dir)

            _save_generated_cpp(artifacts, root / "align", "top_mod")

            self.assertFalse((task_dir / "cpp" / "index.json").exists())
            self.assertEqual(len(artifacts.errors), 1)
            self.assertIn("not found", artifacts.errors[0])


if __name__ == "__main__":
    unittest.main()
