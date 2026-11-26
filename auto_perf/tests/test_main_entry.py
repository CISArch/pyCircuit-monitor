from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock


ROOT_MAIN = Path(__file__).resolve().parents[1] / "main.py"
SPEC = importlib.util.spec_from_file_location("auto_perf_root_main", ROOT_MAIN)
assert SPEC is not None and SPEC.loader is not None
ENTRY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ENTRY)


class PrivateEnvTests(unittest.TestCase):
    def test_comments_plain_and_quoted_values(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ".env"
            path.write_text(
                "# comment\nPLAIN=value\nSINGLE='one two'\nDOUBLE=\"three\"\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=True):
                ENTRY.load_private_env(path)
                self.assertEqual(os.environ["PLAIN"], "value")
                self.assertEqual(os.environ["SINGLE"], "one two")
                self.assertEqual(os.environ["DOUBLE"], "three")

    def test_existing_environment_has_priority(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ".env"
            path.write_text("SETTING=from-file\n", encoding="utf-8")
            with mock.patch.dict(
                os.environ, {"SETTING": "from-shell"}, clear=True
            ):
                ENTRY.load_private_env(path)
                self.assertEqual(os.environ["SETTING"], "from-shell")

    def test_invalid_lines_are_rejected_without_execution(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            for content in (
                "MISSING_EQUALS\n",
                "BAD-KEY=value\n",
                "VALUE='unterminated\n",
            ):
                path = Path(temp) / ".env"
                path.write_text(content, encoding="utf-8")
                with self.subTest(content=content):
                    with self.assertRaises(ValueError):
                        ENTRY.load_private_env(path)


if __name__ == "__main__":
    unittest.main()
