from __future__ import annotations

from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
import urllib.error
import urllib.request
from unittest import mock

from auto_perf import pipelines
from auto_perf.area import (
    parse_area_report,
    render_yosys_script,
    run_area_synthesis,
)
from auto_perf.area_worker import AreaWorker
from auto_perf.callback import post_callback
from auto_perf.commands import (
    CommandProcessor,
    ResolutionError,
    normalize_command,
    resolve_target,
)
from auto_perf.command_bot import message_command_text
from auto_perf.config import Config, normalize_cpp_params
from auto_perf.feishu import (
    _format_ratio,
    build_area_card,
    build_branch_best_markdown,
    build_card,
    build_history_markdown,
    build_text_message,
    send_app_message,
)
from auto_perf.http_api import LocalTaskApi
from auto_perf.instance_lock import InstanceLock
from auto_perf.poller import (
    PollError,
    Poller,
    list_remote_branches,
    parse_ls_remote,
)
from auto_perf.runner import (
    ALIGN_TIMEOUT_ERROR,
    NOT_RUN_TIMEOUT_ERROR,
    _collect_pass_ir,
    _TaskArtifacts,
    _attach_failure_details,
    _rates_from_elapsed,
    _row_from_comparison,
    run_task,
)
from auto_perf.store import Store, Task
from auto_perf.worker import Worker


SHA_A = "a" * 40
SHA_B = "b" * 40


def fixture_config(root: Path) -> Config:
    script = root / "model/rtl/run_pycircuit_trace_align.sh"
    trace = root / "trace.pto"
    profile = root / "profile.toml"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("# fixture\n")
    trace.write_text("fixture\n")
    profile.write_text("fixture\n")
    return Config(
        github_repo="CISArch/pyCircuit",
        feishu_app_id="",
        feishu_app_secret="",
        feishu_chat_id="",
        davincioo_root=root,
        state_db=root / "state.sqlite3",
        commit_cache=root / "pycircuit.git",
        work_dir=root / "work",
        log_dir=root / "logs",
        log_retention_days=30,
        poll_interval_s=30,
        poll_timeout_s=10,
        build_timeout_s=60,
        matrix_timeout_s=60,
        drain_cycles=128,
        treg_bits=7,
        cxx="clang++-test",
        matrix_build_jobs=40,
        pycircuit_build_command=("build-pycircuit",),
        traces=(trace,),
        model_config=profile,
        dry_run_feishu=True,
        cpp_pch=True,
    )


def _finish_task(
    store: Store,
    *,
    delivery_id: str,
    branch: str,
    sha: str,
    status: str,
    result: dict[str, object],
    finished_at: str | None = None,
) -> None:
    store.enqueue(
        delivery_id=delivery_id,
        branch=branch,
        sha=sha,
        github_repo="CISArch/pyCircuit",
    )
    task = store.claim()
    assert task is not None
    store.finish(task.id, status=status, result=result)
    if finished_at:
        with store._connection() as connection:
            connection.execute(
                "UPDATE tasks SET finished_at=? WHERE id=?",
                (finished_at, task.id),
            )


class ConfigTests(unittest.TestCase):
    def test_cpp_params_normalize_defaults_and_reject_bad_values(self) -> None:
        params, errors = normalize_cpp_params(None)
        self.assertEqual(errors, [])
        self.assertEqual(params["hierarchy"], "flatten")
        self.assertEqual(params["shard_threshold_bytes"], 4 * 1024 * 1024)
        params, errors = normalize_cpp_params({"pch": False, "logic_depth": 1024})
        self.assertEqual(errors, [])
        self.assertFalse(params["pch"])
        self.assertEqual(params["logic_depth"], 1024)
        _, errors = normalize_cpp_params(
            {"logic_depth": -1, "pch": "yes", "split": "chunk"}
        )
        self.assertEqual(len(errors), 3)

    def test_current_davinci_top_requires_seven_bit_tile_registers(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            errors = replace(config, treg_bits=5).validate(
                require_secrets=False
            )

        self.assertIn(
            "AUTO_PERF_TREG_BITS must be 7 for the current DavinciTop",
            errors,
        )

    def test_environment_values_reach_davinci_top_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fixture = fixture_config(root)
            with mock.patch.dict(
                os.environ,
                {
                    "DAVINCIOO_ROOT": str(root),
                    "AUTO_PERF_BASELINE": "davinci",
                    "AUTO_PERF_TRACE": str(fixture.trace),
                    "AUTO_PERF_MODEL_CONFIG": str(fixture.model_config),
                    "AUTO_PERF_TREG_BITS": "7",
                    "AUTO_PERF_MATRIX_BUILD_JOBS": "6",
                    "AUTO_PERF_DRY_RUN_FEISHU": "1",
                    "AUTO_PERF_LOCAL_ROOTS": str(root),
                    "PATH": os.environ["PATH"],
                },
                clear=True,
            ):
                config = Config.from_env()

            self.assertEqual(config.treg_bits, 7)
            self.assertEqual(config.matrix_build_jobs, 6)
            self.assertEqual(config.cxx, "clang++")
            self.assertTrue(config.cpp_pch)
            self.assertEqual(config.traces, (fixture.trace.resolve(),))
            self.assertEqual(config.validate(require_secrets=False), [])

    def test_cpp_pch_defaults_on_and_can_be_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fixture = fixture_config(root)
            with mock.patch.dict(
                os.environ,
                {
                    "DAVINCIOO_ROOT": str(root),
                    "AUTO_PERF_BASELINE": "davinci",
                    "AUTO_PERF_TRACE": str(fixture.trace),
                    "AUTO_PERF_MODEL_CONFIG": str(fixture.model_config),
                    "AUTO_PERF_TREG_BITS": "7",
                    "AUTO_PERF_DRY_RUN_FEISHU": "1",
                    "PATH": os.environ["PATH"],
                },
                clear=True,
            ):
                self.assertTrue(Config.from_env().cpp_pch)
            with mock.patch.dict(
                os.environ,
                {
                    "DAVINCIOO_ROOT": str(root),
                    "AUTO_PERF_BASELINE": "davinci",
                    "AUTO_PERF_TRACE": str(fixture.trace),
                    "AUTO_PERF_MODEL_CONFIG": str(fixture.model_config),
                    "AUTO_PERF_TREG_BITS": "7",
                    "AUTO_PERF_CPP_PCH": "0",
                    "AUTO_PERF_DRY_RUN_FEISHU": "1",
                    "PATH": os.environ["PATH"],
                },
                clear=True,
            ):
                self.assertFalse(Config.from_env().cpp_pch)

    def test_discovers_all_fixture_traces_when_override_is_unset(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fixture = fixture_config(root)
            traces_dir = root / "model/tests/fixtures/traces"
            traces_dir.mkdir(parents=True, exist_ok=True)
            first = traces_dir / "a.pto.trace"
            second = traces_dir / "b.pto.trace"
            first.write_text("a\n")
            second.write_text("b\n")
            with mock.patch.dict(
                os.environ,
                {
                    "DAVINCIOO_ROOT": str(root),
                    "AUTO_PERF_BASELINE": "davinci",
                    "AUTO_PERF_MODEL_CONFIG": str(fixture.model_config),
                    "AUTO_PERF_DRY_RUN_FEISHU": "1",
                    "PATH": os.environ["PATH"],
                },
                clear=True,
            ):
                config = Config.from_env()

            self.assertEqual(
                config.traces,
                (first.resolve(), second.resolve()),
            )

    def test_trace_override_directory_lists_all_pto_traces(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fixture = fixture_config(root)
            traces_dir = root / "extra-traces"
            traces_dir.mkdir()
            first = traces_dir / "z.pto.trace"
            second = traces_dir / "m.pto.trace"
            first.write_text("z\n")
            second.write_text("m\n")
            with mock.patch.dict(
                os.environ,
                {
                    "DAVINCIOO_ROOT": str(root),
                    "AUTO_PERF_BASELINE": "davinci",
                    "AUTO_PERF_TRACE": str(traces_dir),
                    "AUTO_PERF_MODEL_CONFIG": str(fixture.model_config),
                    "AUTO_PERF_DRY_RUN_FEISHU": "1",
                    "PATH": os.environ["PATH"],
                },
                clear=True,
            ):
                config = Config.from_env()

            self.assertEqual(
                config.traces,
                (second.resolve(), first.resolve()),
            )


class CommandTests(unittest.TestCase):
    def test_mentions_and_optional_command_verbs_are_removed(self) -> None:
        self.assertEqual(normalize_command("@_user_1 test feature/x"), "feature/x")
        self.assertEqual(normalize_command("@测试机器人 dev"), "dev")
        self.assertEqual(
            normalize_command('<at user_id="ou_x">bot</at> 测试 abcdef1'),
            "abcdef1",
        )

    def test_sdk_body_text_is_preferred_over_visible_mention_text(self) -> None:
        message = SimpleNamespace(
            content_text="@测试机器人 dev",
            body_text="dev",
        )
        self.assertEqual(message_command_text(message), "dev")

    def test_exact_branch_has_priority_over_commit_syntax(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            target = resolve_target("deadbee", {"deadbee": SHA_A}, config)
        self.assertEqual(target.label, "deadbee")
        self.assertEqual(target.sha, SHA_A)
        self.assertEqual(target.source, "branch")

    def test_unknown_target_lists_all_branch_heads(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            with self.assertRaises(ResolutionError) as raised:
                resolve_target("missing", {"main": SHA_A, "perf/x": SHA_B}, config)
        message = str(raised.exception)
        self.assertIn("未找到分支", message)
        self.assertIn("`main` (`aaaaaaaa`)", message)
        self.assertIn("`perf/x` (`bbbbbbbb`)", message)

    def test_commit_prefix_resolves_to_full_sha(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            with mock.patch(
                "auto_perf.commands._resolve_commit_prefix", return_value=SHA_B
            ):
                target = resolve_target("bbbbbbb", {"main": SHA_A}, config)
        self.assertEqual(target.label, "commit/bbbbbbbb")
        self.assertEqual(target.sha, SHA_B)
        self.assertEqual(target.source, "commit")

    def test_command_processor_queues_once_and_wakes_worker(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = fixture_config(root)
            store = Store(config.state_db)
            store.initialize()
            wakes: list[bool] = []
            processor = CommandProcessor(config, store, lambda: wakes.append(True))
            with mock.patch(
                "auto_perf.commands.list_remote_branches",
                return_value={"feature/x": SHA_A},
            ):
                first = processor.process("测试 feature/x", "om_123")
                duplicate = processor.process("feature/x", "om_123")
        self.assertIn("正在执行", first)
        self.assertIn("已经接收过", duplicate)
        self.assertEqual(wakes, [True])

    def test_empty_help_mentions_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            store = Store(config.state_db)
            store.initialize()
            processor = CommandProcessor(config, store, lambda: None)
            help_text = processor.process("", "om_help")
        self.assertIn("历史", help_text)

    def test_worker_dispatches_backend_runner_and_card(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = replace(fixture_config(Path(temp)), dry_run_feishu=False)
            store = Store(config.state_db)
            store.initialize()
            calls: list[dict] = []
            cards: list[dict] = []

            def runner(task, _config, options):
                calls.append(options)
                return {
                    "status": "pass",
                    "branch": "b",
                    "sha": SHA_A,
                    "backend": {
                        "part": "xc7z020clg400-1",
                        "clock_ns": 10.0,
                        "yosys": {"status": "pass", "stat": {"num_cells": 3}},
                        "vivado": {"status": "pass"},
                    },
                    "rows": [],
                }

            def send(card):
                cards.append(card)
                return "", ""

            worker = Worker(
                config,
                store,
                lambda _card: "",
                lambda: True,
                pipeline=pipelines.BACKEND,
                runner=runner,
                pipeline_options=lambda: {"part": "xc7z020clg400-1"},
                send_card_fn=send,
            )
            store.enqueue(
                delivery_id="poll:backend:sha",
                branch="b",
                sha=SHA_A,
                github_repo=config.github_repo,
                pipeline=pipelines.BACKEND,
            )
            task = store.claim(pipelines.BACKEND)
            assert task is not None
            worker._process(task)
            self.assertEqual(calls, [{"part": "xc7z020clg400-1"}])
            self.assertEqual(
                cards[0]["card"]["header"]["title"]["content"],
                f"pycircuit 后端综合：b {SHA_A[:8]}",
            )

    def test_manual_command_fans_out_whitelisted_pipelines(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            store = Store(config.state_db)
            store.initialize()
            processor = CommandProcessor(
                config,
                store,
                lambda: None,
                pipelines_for=lambda branch, baseline: (
                    ("perf", "mt") if branch == "zzj/mt" else ("perf",)
                ),
            )
            with mock.patch(
                "auto_perf.commands.list_remote_branches",
                return_value={"zzj/mt": SHA_A},
            ):
                reply = processor.process("zzj/mt", "om_pipe")
            self.assertIn("perf、mt", reply)
            tasks = store.active_tasks()
            self.assertEqual(
                sorted(task["pipeline"] for task in tasks), ["mt", "perf"]
            )

    def test_help_command_lists_features_without_enqueueing(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            store = Store(config.state_db)
            store.initialize()
            wakes: list[bool] = []
            processor = CommandProcessor(config, store, lambda: wakes.append(True))
            with mock.patch(
                "auto_perf.commands.list_remote_branches"
            ) as listing:
                lower = processor.process("help", "om_help2")
                upper = processor.process("HELP", "om_help3")
                chinese = processor.process("测试 帮助", "om_help4")
            listing.assert_not_called()
            self.assertIn("支持的功能", lower)
            self.assertIn("历史", lower)
            self.assertIn("分支", lower)
            self.assertIn("commit", lower)
            self.assertIn("面积", lower)
            self.assertIn("支持的功能", upper)
            self.assertEqual(lower, chinese)
            self.assertEqual(store.counts()["pending"], 0)
            self.assertEqual(wakes, [])

    def test_manual_params_are_parsed_and_queued_with_task(self) -> None:
        from auto_perf.commands import ParamError, parse_params

        self.assertEqual(
            parse_params(["--cpp-parallel-instances=4", "PYC_THREADS=4"]),
            {"pycc_args": ["--cpp-parallel-instances=4"], "env": {"PYC_THREADS": "4"}},
        )
        self.assertEqual(
            parse_params(["--cpp-tick-chunk=64", "FOO=1"]),
            {"pycc_args": ["--cpp-tick-chunk=64"], "env": {"FOO": "1"}},
        )
        for bad in (["x"], ["1A=2"], ["=3"]):
            with self.assertRaises(ParamError):
                parse_params(bad)
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            store = Store(config.state_db)
            store.initialize()
            processor = CommandProcessor(config, store, lambda: None)
            with mock.patch(
                "auto_perf.commands.list_remote_branches",
                return_value={"zzj/mt": SHA_A},
            ):
                reply = processor.process(
                    "@bot test zzj/mt --cpp-parallel-instances=4 PYC_THREADS=4", "om_p"
                )
                bad = processor.process("zzj/mt oops", "om_p2")
            self.assertIn("PYC_THREADS=4", reply)
            self.assertIn("无法识别参数", bad)
            task = store.claim()
            self.assertEqual(task.branch, "zzj/mt [--cpp-parallel-instances=4 PYC_THREADS=4]")
            self.assertEqual(task.params["env"], {"PYC_THREADS": "4"})
            self.assertEqual(task.params["pycc_args"], ["--cpp-parallel-instances=4"])
            self.assertIsNone(store.claim())

    def test_request_params_normalizer_accepts_feishu_syntax(self) -> None:
        from auto_perf.http_api import ParamError, _request_params

        self.assertIsNone(_request_params(None))
        self.assertIsNone(_request_params(""))
        self.assertIsNone(_request_params({"pycc_args": [], "env": {}}))
        self.assertEqual(
            _request_params("--cpp-parallel-instances=4 PYC_THREADS=4"),
            {
                "pycc_args": ["--cpp-parallel-instances=4"],
                "env": {"PYC_THREADS": "4"},
            },
        )
        self.assertEqual(
            _request_params({"pycc_args": ["--cpp-tick-chunk=64"], "env": {"FOO": "1"}}),
            {"pycc_args": ["--cpp-tick-chunk=64"], "env": {"FOO": "1"}},
        )
        for bad in ("oops", {"pycc_args": "--x"}, 42):
            with self.assertRaises(ParamError):
                _request_params(bad)

    def test_history_command_does_not_enqueue_or_resolve_branches(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            store = Store(config.state_db)
            store.initialize()
            wakes: list[bool] = []
            processor = CommandProcessor(config, store, lambda: wakes.append(True))
            with mock.patch(
                "auto_perf.commands.list_remote_branches"
            ) as listing:
                empty = processor.process("测试 历史", "om_hist")
                upper = processor.process("HISTORY", "om_hist2")
            listing.assert_not_called()
            self.assertEqual(empty, "暂无已完成的测试记录。")
            self.assertEqual(upper, "暂无已完成的测试记录。")
            self.assertEqual(store.counts()["pending"], 0)
            self.assertEqual(wakes, [])

    def test_history_command_renders_store_averages(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            store = Store(config.state_db)
            store.initialize()
            _finish_task(
                store,
                delivery_id="hist:lys",
                branch="lys",
                sha=SHA_A,
                status="pass",
                result={
                    "rows": [
                        {
                            "cycles_per_s": 10,
                            "verilator_cycles_per_s": 40,
                            "pycircuit_to_verilator_ratio": 0.25,
                        },
                        {
                            "cycles_per_s": 30,
                            "verilator_cycles_per_s": 40,
                            "pycircuit_to_verilator_ratio": 0.75,
                        },
                    ]
                },
                finished_at="2026-08-28T01:47:00+00:00",
            )
            processor = CommandProcessor(config, store, lambda: None)
            reply = processor.process("历史", "om_hist3")
        self.assertIn("| `lys` / `aaaaaaaa` | 08-28 09:47 | 20 | 40 | 0.500x |", reply)
        self.assertNotIn("2026", reply)

    def test_history_command_limits_to_100_with_page_note(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            store = Store(config.state_db)
            store.initialize()
            for index in range(105):
                _finish_task(
                    store,
                    delivery_id=f"hist:{index}",
                    branch=f"b{index}",
                    sha=SHA_A,
                    status="pass",
                    result={"rows": []},
                    finished_at=f"2026-08-28T{index // 24:02d}:{index % 24:02d}:00+00:00",
                )
            processor = CommandProcessor(config, store, lambda: None)
            reply = processor.process("历史", "om_hist4")
        self.assertIn("最近 100 次已完成测试平均", reply)
        self.assertIn("每页最多 10 条", reply)
        self.assertIn("另有 90 条更早记录", reply)

    def test_best_command_sorts_by_ratio_and_lists_untested(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            store = Store(config.state_db)
            store.initialize()
            rows = [
                {
                    "cycles_per_s": 3000,
                    "verilator_cycles_per_s": 7500,
                    "pycircuit_to_verilator_ratio": 0.40,
                }
            ]
            # alpha tested at an older SHA only -> must show as untested.
            _finish_task(
                store,
                delivery_id="best:alpha-old",
                branch="alpha",
                sha=SHA_B,
                status="pass",
                result={"rows": rows},
                finished_at="2026-08-28T01:00:00+00:00",
            )
            _finish_task(
                store,
                delivery_id="best:zeta",
                branch="zeta",
                sha=SHA_B,
                status="pass",
                result={"rows": rows},
                finished_at="2026-08-28T02:00:00+00:00",
            )
            processor = CommandProcessor(config, store, lambda: None)
            with mock.patch(
                "auto_perf.commands.list_remote_branches",
                return_value={
                    "zeta": SHA_B,
                    "alpha": SHA_A,
                    "newbr": SHA_A,
                },
            ):
                reply = processor.process("最佳", "om_best")
        lines = [
            line
            for line in reply.splitlines()
            if line.startswith("| `")
        ]
        self.assertEqual(len(lines), 3)
        self.assertIn("`zeta`", lines[0])
        self.assertIn("0.400x", lines[0])
        self.assertEqual(lines[1].count(" - "), 4)
        self.assertIn("`alpha`", lines[1])
        self.assertIn("`newbr`", lines[2])

    def test_best_command_reports_poll_failure_without_enqueueing(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            store = Store(config.state_db)
            store.initialize()
            processor = CommandProcessor(config, store, lambda: None)
            with mock.patch(
                "auto_perf.commands.list_remote_branches",
                side_effect=PollError("ls-remote failed"),
            ):
                reply = processor.process("best", "om_best2")
                self.assertIn("获取远端分支失败", reply)
                self.assertEqual(store.counts()["pending"], 0)

    def test_status_command_shows_queue_with_sources(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            store = Store(config.state_db)
            store.initialize()
            store.enqueue(
                delivery_id="feishu:om_s1",
                branch="alpha",
                sha=SHA_A,
                github_repo="CISArch/pyCircuit",
            )
            store.enqueue(
                delivery_id="poll:beta:1234",
                branch="beta",
                sha=SHA_B,
                github_repo="CISArch/pyCircuit",
            )
            store.enqueue_local(
                delivery_id="local:abc",
                branch_label="gamma",
                sha=SHA_A,
                callback_url="http://127.0.0.1:9/done",
            )
            running = store.claim()
            self.assertIsNotNone(running)
            processor = CommandProcessor(config, store, lambda: None)
            reply = processor.process("状态", "om_status")
            self.assertIn("进行中 1 · 排队 2", reply)
            self.assertIn("飞书指令 1 · GitHub 轮询 1 · 本地 API 1", reply)
            self.assertIn(
                "| 进行中 | perf | davinci | `alpha` / `aaaaaaaa` | 飞书指令 |",
                reply,
            )
            self.assertIn(
                "| #1 | perf | davinci | `beta` / `bbbbbbbb` | GitHub 轮询 |",
                reply,
            )
            self.assertIn(
                "| #2 | perf | davinci | `gamma` / `aaaaaaaa` | 本地 API |",
                reply,
            )
            self.assertIn("历史累计", reply)
            self.assertNotIn("正在执行", reply)
            self.assertEqual(store.counts()["running"], 1)
            self.assertEqual(store.counts()["pending"], 2)

    def test_status_command_empty_queue_is_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            store = Store(config.state_db)
            store.initialize()
            wakes: list[bool] = []
            processor = CommandProcessor(config, store, lambda: wakes.append(True))
            with mock.patch(
                "auto_perf.commands.list_remote_branches"
            ) as listing:
                reply = processor.process("status", "om_status2")
                listing.assert_not_called()
                self.assertIn("当前没有排队或进行中的测试", reply)
                self.assertEqual(wakes, [])


class BranchBestMarkdownTests(unittest.TestCase):
    def test_rows_render_status_and_ordering(self) -> None:
        markdown = build_branch_best_markdown(
            [
                {
                    "branch": "slow",
                    "sha": SHA_A,
                    "tested": True,
                    "status": "partial",
                    "finished_at": "2026-08-28T01:00:00+00:00",
                    "started_at": "",
                    "pycircuit": 1000.0,
                    "verilator": 4000.0,
                    "ratio": 0.25,
                },
                {
                    "branch": "fast",
                    "sha": SHA_B,
                    "tested": True,
                    "status": "pass",
                    "finished_at": "2026-08-28T02:00:00+00:00",
                    "started_at": "",
                    "pycircuit": 3000.0,
                    "verilator": 5000.0,
                    "ratio": 0.6,
                },
                {
                    "branch": "fresh",
                    "sha": SHA_A,
                    "tested": False,
                    "status": "",
                    "finished_at": "",
                    "started_at": "",
                    "pycircuit": None,
                    "verilator": None,
                    "ratio": None,
                },
            ]
        )
        self.assertIn("按 P/V ratio 从大到小", markdown)
        self.assertIn("| `fast` / `bbbbbbbb` | PASS |", markdown)
        self.assertIn("| `slow` / `aaaaaaaa` | 部分失败 |", markdown)
        self.assertIn("| `fresh` / `aaaaaaaa` | 未测试 | - | - | - | - |", markdown)
        self.assertLess(markdown.index("`fast`"), markdown.index("`slow`"))
        self.assertLess(markdown.index("`slow`"), markdown.index("`fresh`"))


class LatestFinishedTests(unittest.TestCase):
    def test_latest_finished_matches_branch_and_sha(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp) / "state.sqlite3")
            store.initialize()
            self.assertIsNone(store.latest_finished("perf", SHA_A))
            _finish_task(
                store,
                delivery_id="latest:old",
                branch="perf",
                sha=SHA_A,
                status="pass",
                result={"rows": [{"cycles_per_s": 1}]},
                finished_at="2026-08-28T01:00:00+00:00",
            )
            _finish_task(
                store,
                delivery_id="latest:new",
                branch="perf",
                sha=SHA_A,
                status="partial",
                result={"rows": []},
                finished_at="2026-08-28T02:00:00+00:00",
            )
            _finish_task(
                store,
                delivery_id="latest:other-sha",
                branch="perf",
                sha=SHA_B,
                status="pass",
                result={"rows": []},
                finished_at="2026-08-28T03:00:00+00:00",
            )
            record = store.latest_finished("perf", SHA_A)
            self.assertEqual(record["status"], "partial")
            self.assertEqual(record["finished_at"], "2026-08-28T02:00:00+00:00")
            self.assertIsNone(store.latest_finished("perf", "c" * 40))


class PollParsingTests(unittest.TestCase):
    def test_all_branch_heads_are_parsed(self) -> None:
        output = (
            f"{SHA_A}\trefs/heads/main\n"
            f"{SHA_B}\trefs/heads/feature/nested\n"
        )
        self.assertEqual(
            parse_ls_remote(output),
            {"main": SHA_A, "feature/nested": SHA_B},
        )

    def test_empty_malformed_and_duplicate_output_is_rejected(self) -> None:
        bad_outputs = (
            "",
            "not-a-sha\trefs/heads/main\n",
            f"{SHA_A}\trefs/tags/v1\n",
            f"{SHA_A}\trefs/heads/main\n{SHA_B}\trefs/heads/main\n",
        )
        for output in bad_outputs:
            with self.subTest(output=output):
                with self.assertRaises(PollError):
                    parse_ls_remote(output)


class StoreSnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "state.sqlite3"
        self.store = Store(self.path)
        self.store.initialize()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_first_snapshot_only_seeds(self) -> None:
        result = self.store.apply_remote_snapshot(
            {"main": SHA_A, "perf": SHA_B},
            github_repo="CISArch/pyCircuit",
        )
        self.assertTrue(result.seeded)
        self.assertEqual(result.queued, 0)
        self.assertEqual(self.store.counts()["pending"], 0)
        self.assertEqual(self.store.remote_refs(), {"main": SHA_A, "perf": SHA_B})

    def test_changed_and_new_branches_queue_once(self) -> None:
        self.store.apply_remote_snapshot(
            {"main": SHA_A}, github_repo="CISArch/pyCircuit"
        )
        changed = self.store.apply_remote_snapshot(
            {"main": SHA_B, "feature/x": SHA_A},
            github_repo="CISArch/pyCircuit",
        )
        self.assertEqual(changed.changed, ("feature/x", "main"))
        self.assertEqual(changed.queued, 2)
        unchanged = self.store.apply_remote_snapshot(
            {"main": SHA_B, "feature/x": SHA_A},
            github_repo="CISArch/pyCircuit",
        )
        self.assertEqual(unchanged.changed, ())
        self.assertEqual(unchanged.queued, 0)
        self.assertEqual(self.store.counts()["pending"], 2)

    def test_deleted_branch_is_removed_without_task(self) -> None:
        self.store.apply_remote_snapshot(
            {"main": SHA_A, "old": SHA_B},
            github_repo="CISArch/pyCircuit",
        )
        result = self.store.apply_remote_snapshot(
            {"main": SHA_A}, github_repo="CISArch/pyCircuit"
        )
        self.assertEqual(result.deleted, ("old",))
        self.assertEqual(result.queued, 0)
        self.assertEqual(self.store.remote_refs(), {"main": SHA_A})

    def test_empty_snapshot_never_erases_state(self) -> None:
        self.store.apply_remote_snapshot(
            {"main": SHA_A}, github_repo="CISArch/pyCircuit"
        )
        with self.assertRaises(ValueError):
            self.store.apply_remote_snapshot(
                {}, github_repo="CISArch/pyCircuit"
            )
        self.assertEqual(self.store.remote_refs(), {"main": SHA_A})

    def test_running_task_recovers_after_initialize(self) -> None:
        self.store.apply_remote_snapshot(
            {"perf": SHA_A}, github_repo="CISArch/pyCircuit"
        )
        self.store.apply_remote_snapshot(
            {"perf": SHA_B}, github_repo="CISArch/pyCircuit"
        )
        first = self.store.claim()
        self.assertIsNotNone(first)
        Store(self.path).initialize()
        second = self.store.claim()
        self.assertIsNotNone(second)
        assert second is not None
        self.assertEqual(second.attempts, 2)

    def test_branch_baselines_are_independent(self) -> None:
        result = {"rows": [{"variant": "rob", "inst_per_s": 10}]}
        self.store.save_baseline("perf", SHA_A, result)
        self.assertEqual(self.store.baseline("perf"), result)
        self.assertIsNone(self.store.baseline("main"))

    def test_runtime_setting_is_persisted(self) -> None:
        self.assertEqual(self.store.setting("feishu_chat_id"), "")
        self.store.save_setting("feishu_chat_id", "oc_test")
        self.assertEqual(self.store.setting("feishu_chat_id"), "oc_test")

    def test_recent_finished_returns_newest_completed_first(self) -> None:
        self.assertEqual(self.store.recent_finished(), [])
        for index in range(12):
            _finish_task(
                self.store,
                delivery_id=f"hist:{index}",
                branch=f"b{index}",
                sha=SHA_A if index % 2 == 0 else SHA_B,
                status="fail" if index == 0 else "pass",
                result={"rows": []},
                finished_at=f"2026-08-28T{index:02d}:00:00+00:00",
            )
        records = self.store.recent_finished(limit=10)
        self.assertEqual(len(records), 10)
        self.assertEqual([row["branch"] for row in records], [f"b{i}" for i in range(11, 1, -1)])
        self.assertEqual(records[0]["sha"], SHA_B)

    def test_old_tasks_check_migrates_to_allow_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "legacy.sqlite3"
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
                    status TEXT NOT NULL
                        CHECK (status IN ('pending','running','pass','partial','fail')),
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
                """
                INSERT INTO tasks(
                    delivery_id, branch, sha, author, commit_url,
                    status, created_at, result_json
                ) VALUES (?, ?, ?, '', '', 'pass', ?, ?)
                """,
                ("legacy:pass", "main", SHA_A, "2026-09-20T00:00:00+00:00", "{}"),
            )
            connection.commit()
            connection.close()
            store = Store(path)
            store.initialize()
            _finish_task(
                store,
                delivery_id="new:timeout",
                branch="perf",
                sha=SHA_B,
                status="timeout",
                result={"status": "timeout", "rows": []},
            )
            self.assertEqual(store.counts()["timeout"], 1)
            self.assertEqual(store.counts()["pass"], 1)
            recent = store.recent_finished()
            self.assertEqual([row["branch"] for row in recent], ["perf", "main"])


class InstanceLockTests(unittest.TestCase):
    def test_second_instance_is_rejected_until_first_closes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "auto-perf.lock"
            first = InstanceLock(path)
            with self.assertRaisesRegex(RuntimeError, "already running"):
                InstanceLock(path)
            first.close()
            second = InstanceLock(path)
            second.close()


class PollerTests(unittest.TestCase):
    def test_remote_query_recovers_after_failures(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            with (
                mock.patch(
                    "auto_perf.poller._list_remote_branches_once",
                    side_effect=[
                        PollError("http2 failure"),
                        PollError("tls failure"),
                        {"main": SHA_A},
                    ],
                ) as query,
                mock.patch("auto_perf.poller.time.sleep") as sleep,
            ):
                refs = list_remote_branches(config)
            self.assertEqual(refs, {"main": SHA_A})
            self.assertEqual(query.call_count, 3)
            self.assertEqual(
                sleep.call_args_list, [mock.call(5), mock.call(5)]
            )

    def test_remote_query_exhausts_ten_retries(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            with (
                mock.patch(
                    "auto_perf.poller._list_remote_branches_once",
                    side_effect=PollError("still offline"),
                ) as query,
                mock.patch("auto_perf.poller.time.sleep") as sleep,
            ):
                with self.assertRaisesRegex(PollError, "still offline"):
                    list_remote_branches(config)
            self.assertEqual(query.call_count, 11)
            self.assertEqual(sleep.call_count, 10)

    def test_remote_query_retries_timeout_and_invalid_output(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            valid = mock.Mock(
                returncode=0,
                stdout=f"{SHA_A}\trefs/heads/main\n",
            )
            with (
                mock.patch(
                    "auto_perf.poller.subprocess.run",
                    side_effect=[
                        subprocess.TimeoutExpired(
                            "git", config.poll_timeout_s
                        ),
                        mock.Mock(returncode=0, stdout="invalid output\n"),
                        valid,
                    ],
                ) as run,
                mock.patch("auto_perf.poller.time.sleep") as sleep,
            ):
                refs = list_remote_branches(config)
            self.assertEqual(refs, {"main": SHA_A})
            self.assertEqual(run.call_count, 3)
            self.assertEqual(sleep.call_count, 2)

    def test_poll_once_wakes_only_for_changes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = fixture_config(root)
            store = Store(config.state_db)
            store.initialize()
            wakes: list[bool] = []
            poller = Poller(config, store, lambda: wakes.append(True))
            with mock.patch(
                "auto_perf.poller.list_remote_branches",
                side_effect=[{"main": SHA_A}, {"main": SHA_B}],
            ):
                seeded = poller.poll_once()
                changed = poller.poll_once()
            self.assertTrue(seeded.seeded)
            self.assertEqual(changed.queued, 1)
            self.assertEqual(wakes, [True])

    def test_change_notification_is_sent_before_worker_wakes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = fixture_config(root)
            store = Store(config.state_db)
            store.initialize()
            store.apply_remote_snapshot(
                {"main": SHA_A}, github_repo=config.github_repo
            )
            events: list[str] = []
            poller = Poller(
                config,
                store,
                lambda: events.append("wake"),
                lambda text: events.append(text),
            )
            with mock.patch(
                "auto_perf.poller.list_remote_branches",
                return_value={"main": SHA_B, "new": SHA_A},
            ):
                result = poller.poll_once()
        self.assertEqual(result.queued, 2)
        self.assertIn("`main`：`aaaaaaaa` -> `bbbbbbbb`", events[0])
        self.assertIn("新分支 `new`：`aaaaaaaa`", events[0])
        self.assertEqual(events[1], "wake")

    def test_poll_failure_does_not_change_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = fixture_config(root)
            store = Store(config.state_db)
            store.initialize()
            store.apply_remote_snapshot(
                {"main": SHA_A}, github_repo=config.github_repo
            )
            poller = Poller(config, store, lambda: None)
            with mock.patch(
                "auto_perf.poller.list_remote_branches",
                side_effect=PollError("offline"),
            ):
                with self.assertRaises(PollError):
                    poller.poll_once()
            self.assertEqual(store.remote_refs(), {"main": SHA_A})


class CardTests(unittest.TestCase):
    def test_ratio_keeps_small_pycircuit_to_verilator_values_visible(self) -> None:
        self.assertEqual(_format_ratio(0.0025), "0.0025x")
        self.assertEqual(_format_ratio(1.1), "1.10x")

    def test_card_renders_differences_and_verilator_failure_details(self) -> None:
        different = build_card(
            {
                "status": "partial",
                "branch": "perf",
                "sha": SHA_A,
                "error": "deterministic metrics diverged: cycles",
                "rows": [
                    {
                        "variant": "davinci_top",
                        "trace_name": "mismatch.pto.trace",
                        "simulated_cycles": 10,
                        "verilator_simulated_cycles": 11,
                        "common_metrics_match": False,
                        "mismatched_metrics": ["cycles"],
                    }
                ],
            },
            None,
        )
        different_markdown = different["card"]["body"]["elements"][0][
            "content"
        ]
        self.assertEqual(different["card"]["header"]["template"], "orange")
        self.assertIn("DIFF", different_markdown)
        self.assertNotIn("**不一致指标：**", different_markdown)

        failed = build_card(
            {
                "status": "fail",
                "branch": "perf",
                "sha": SHA_A,
                "error": "both backends failed",
                "rows": [
                    {
                        "variant": "davinci_top",
                        "trace_name": "failed.pto.trace",
                        "error": "cpp failed",
                        "error_detail": "cpp compiler error",
                        "verilator_error": "rtl failed",
                        "verilator_error_detail": "verilator compiler error",
                    }
                ],
            },
            None,
        )
        failed_markdown = failed["card"]["body"]["elements"][0]["content"]
        self.assertEqual(failed["card"]["header"]["template"], "red")
        self.assertIn("ERROR", failed_markdown)
        self.assertIn("cpp compiler error", failed_markdown)
        self.assertIn("verilator compiler error", failed_markdown)

    def test_plain_notification_payload_is_redacted(self) -> None:
        payload = build_text_message(
            "hook https://open.feishu.cn/open-apis/bot/v2/hook/"
            "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        )
        self.assertEqual(payload["msg_type"], "text")
        self.assertIn("[redacted]", payload["content"]["text"])

    def test_application_bot_message_uses_chat_receive_id(self) -> None:
        responses = [
            {"code": 0, "tenant_access_token": "token", "expire": 7200},
            {"code": 0},
        ]
        with mock.patch(
            "auto_perf.feishu._post_json", side_effect=responses
        ) as post:
            error = send_app_message(
                "cli_test",
                "secret",
                "oc_test",
                build_text_message("hello"),
                attempts=1,
            )
        self.assertEqual(error, "")
        message_payload = post.call_args_list[1].args[1]
        self.assertEqual(message_payload["receive_id"], "oc_test")
        self.assertEqual(message_payload["msg_type"], "text")
        self.assertEqual(json.loads(message_payload["content"]), {"text": "hello"})

    def test_failure_details_are_partitioned_redacted_and_rendered(self) -> None:
        rows = [
            {"variant": "rename", "error": "rename command failed"},
            {"variant": "all-modular", "error": "all command failed"},
        ]
        output = "\n".join(
            [
                "=== rename ===",
                "configuring rename",
                "error: pass pipeline failed",
                "Traceback: rename stack",
                (
                    "https://open.feishu.cn/open-apis/bot/v2/hook/"
                    "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
                ),
                "=== all-modular ===",
                "building all",
                "fatal: generated source failed",
                "all-only context",
            ]
        )
        _attach_failure_details(rows, output)
        self.assertIn("pass pipeline failed", rows[0]["error_detail"])
        self.assertNotIn("all-only", rows[0]["error_detail"])
        self.assertIn("[redacted]", rows[0]["error_detail"])
        self.assertIn("generated source failed", rows[1]["error_detail"])

        card = build_card(
            {
                "status": "partial",
                "branch": "cycle-combine",
                "sha": SHA_A,
                "rows": rows,
            },
            None,
        )
        markdown = card["card"]["body"]["elements"][0]["content"]
        self.assertIn("**失败详情**", markdown)
        self.assertIn("**rename (PyCircuit)**", markdown)
        self.assertIn("pass pipeline failed", markdown)
        self.assertNotIn("open.feishu.cn", markdown)

    def test_global_failure_log_is_rendered_without_rows(self) -> None:
        card = build_card(
            {
                "status": "fail",
                "branch": "main",
                "sha": SHA_A,
                "error": "pycc build failed",
                "rows": [],
                "log_tail": "fatal: compiler unavailable",
            },
            None,
        )
        markdown = card["card"]["body"]["elements"][0]["content"]
        self.assertIn("**结果：** pass 0，fail 0，timeout 0", markdown)
        self.assertIn("**错误日志**", markdown)
        self.assertIn("fatal: compiler unavailable", markdown)

    def test_card_contains_compact_trace_comparison_table(self) -> None:
        result = {
            "status": "pass",
            "branch": "perf",
            "sha": SHA_A,
            "author": "tester",
            "commit_url": "https://example.test/commit",
            "compile_seconds": 1,
            "matrix_seconds": 2,
            "total_seconds": 3,
            "local_log_dir": "/tmp/logs/task-example",
            "rows": [
                {
                    "variant": "davinci_top",
                    "trace_name": "example.pto.trace",
                    "simulated_cycles": 1000,
                    "verilator_simulated_cycles": 1000,
                    "common_metrics_match": True,
                    "cycles_per_s": 55,
                    "sim_wall_time_s": 2.5,
                    "verilator_cycles_per_s": 50,
                    "verilator_sim_wall_time_s": 1.5,
                    "pycircuit_to_verilator_ratio": 1.1,
                }
            ],
            "error": "",
        }
        baseline = {"rows": [{"variant": "rob", "inst_per_s": 100}]}
        card = build_card(result, baseline)
        markdown = card["card"]["body"]["elements"][0]
        encoded = json.dumps(card, ensure_ascii=False)
        self.assertEqual(card["msg_type"], "interactive")
        self.assertEqual(card["card"]["schema"], "2.0")
        self.assertEqual(markdown["tag"], "markdown")
        self.assertNotIn("elements", card["card"])
        self.assertNotIn("lark_md", encoded)
        self.assertIn("| ---", encoded)
        self.assertIn("用例 / trace", encoded)
        self.assertIn("example.pto.trace", encoded)
        self.assertNotIn("| variant |", encoded)
        self.assertNotIn("davinci_top", encoded)
        self.assertNotIn("PyCircuit wall(s)", encoded)
        self.assertNotIn("Verilator wall(s)", encoded)
        self.assertNotIn("Δ inst/s", encoded)
        self.assertNotIn("inst/s", encoded)
        self.assertIn("PyCircuit cycle/s", encoded)
        self.assertIn("Verilator cycle/s", encoded)
        self.assertNotIn("cycles (P/V)", encoded)
        self.assertNotIn("1000/1000", encoded)
        self.assertIn("MATCH", encoded)
        self.assertIn("1.10x", encoded)
        self.assertIn("**结果：** pass 1，fail 0，timeout 0", encoded)
        self.assertIn("| 平均 | - | 55 | 50 | 1.10x |", encoded)
        self.assertIn("/tmp/logs/task-example", encoded)
        self.assertNotIn("open.feishu.cn", encoded)

    def test_card_has_one_result_row_per_trace(self) -> None:
        card = build_card(
            {
                "status": "partial",
                "branch": "perf",
                "sha": SHA_A,
                "rows": [
                    {
                        "trace_name": "first.pto.trace",
                        "common_metrics_match": True,
                        "cycles_per_s": 100,
                        "verilator_cycles_per_s": 50,
                        "pycircuit_to_verilator_ratio": 2.0,
                    },
                    {
                        "trace_name": "second.pto.trace",
                        "common_metrics_match": False,
                        "cycles_per_s": 200,
                        "verilator_cycles_per_s": 100,
                        "pycircuit_to_verilator_ratio": 2.0,
                    },
                ],
            },
            None,
        )
        markdown = card["card"]["body"]["elements"][0]["content"]
        self.assertIn("**结果：** pass 1，fail 1，timeout 0", markdown)
        self.assertIn("| 平均 | - | 150 | 75 | 2.00x |", markdown)
        self.assertLess(markdown.find("| 平均 |"), markdown.find("first.pto.trace"))
        self.assertIn("first.pto.trace", markdown)
        self.assertIn("second.pto.trace", markdown)
        self.assertIn("MATCH", markdown)
        self.assertIn("DIFF", markdown)
        self.assertIn("PyCircuit cycle/s", markdown)

    def test_timeout_card_uses_timeout_label_and_counts(self) -> None:
        card = build_card(
            {
                "status": "timeout",
                "branch": "perf",
                "sha": SHA_A,
                "error": "davinci_top align timed out after 7200s",
                "rows": [
                    {
                        "trace_name": "done.pto.trace",
                        "common_metrics_match": True,
                        "cycles_per_s": 70,
                        "verilator_cycles_per_s": 4000,
                        "pycircuit_to_verilator_ratio": 0.017,
                    },
                    {
                        "trace_name": "killed.pto.trace",
                        "error": ALIGN_TIMEOUT_ERROR,
                    },
                    {
                        "trace_name": "skipped.pto.trace",
                        "error": NOT_RUN_TIMEOUT_ERROR,
                    },
                ],
            },
            None,
        )
        markdown = card["card"]["body"]["elements"][0]["content"]
        self.assertEqual(card["card"]["header"]["template"], "orange")
        self.assertIn("**状态：** 超时", markdown)
        self.assertIn("**结果：** pass 1，fail 0，timeout 2", markdown)
        self.assertIn("TIMEOUT", markdown)
        self.assertNotIn("align exited with code -15", markdown)
        self.assertIn("davinci_top align timed out after 7200s", markdown)
        self.assertIn("Verilator cycle/s", markdown)
        self.assertIn("P/V ratio", markdown)

    def test_history_markdown_uses_average_columns_and_omits_year(self) -> None:
        self.assertEqual(build_history_markdown([]), "暂无已完成的测试记录。")
        markdown = build_history_markdown(
            [
                {
                    "branch": "lys",
                    "sha": SHA_A,
                    "finished_at": "2026-08-28T01:47:00+00:00",
                    "result": {
                        "rows": [
                            {
                                "cycles_per_s": 10,
                                "verilator_cycles_per_s": 40,
                                "pycircuit_to_verilator_ratio": 0.25,
                            },
                            {
                                "cycles_per_s": 30,
                                "verilator_error": "rtl failed",
                                "verilator_cycles_per_s": 999,
                                "pycircuit_to_verilator_ratio": 0.75,
                            },
                        ]
                    },
                },
                {
                    "branch": "dev",
                    "sha": SHA_B,
                    "finished_at": "2026-08-27T16:00:00+00:00",
                    "result": {"rows": [{"error": "cpp failed"}]},
                },
            ]
        )
        self.assertIn("最近 2 次已完成测试平均（本页 2 条，每页最多 10 条）：", markdown)
        self.assertIn("| 分支 / 提交 | 测试时间 | PyCircuit cycle/s |", markdown)
        self.assertIn("| `lys` / `aaaaaaaa` | 08-28 09:47 | 20 | 40 | 0.500x |", markdown)
        self.assertIn("| `dev` / `bbbbbbbb` | 08-28 00:00 | - | - | - |", markdown)
        self.assertNotIn("2026", markdown)


class RunnerTests(unittest.TestCase):
    def _run_with_comparison(
        self,
        root: Path,
        comparison: dict[str, object],
        *,
        align_code: int,
    ) -> dict[str, object]:
        config = fixture_config(root)
        script = (
            config.davincioo_root
            / "model/rtl/run_pycircuit_trace_align.sh"
        )
        task = Task(1, "poll:perf:sha", "perf", SHA_A, "", "url", 1)

        def fake_run(command, *, cwd, env, timeout_s):
            del env, timeout_s
            if command[:2] == ["git", "clone"]:
                Path(command[-1]).mkdir(parents=True)
            elif command[:3] == ["git", "show", "-s"]:
                return 0, "Commit Author\n", False
            elif command[0] == "build-pycircuit":
                pycc = cwd / ".pycircuit_out/toolchain/install/bin/pycc"
                pycc.parent.mkdir(parents=True)
                pycc.write_text("fixture")
            elif command[:2] == ["bash", str(script)]:
                output = Path(command[4])
                output.mkdir(parents=True)
                (output / "comparison.json").write_text(
                    json.dumps(comparison)
                )
                return align_code, "alignment output", False
            return 0, "ok", False

        with mock.patch("auto_perf.prepare._run", side_effect=fake_run):
            return run_task(task, config)

    def test_deterministic_mismatch_is_reported_as_partial(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            result = self._run_with_comparison(
                Path(temp),
                {
                    "cpp": {"cycles": 10, "cycles_per_s": 100},
                    "rtl": {"cycles": 11, "cycles_per_s": 200},
                    "backends": {
                        "cpp": {"status": "pass", "error": ""},
                        "rtl": {"status": "pass", "error": ""},
                    },
                    "common_metrics_match": False,
                    "metrics": [
                        {
                            "metric": "cycles",
                            "cpp": 10,
                            "rtl": 11,
                            "match": False,
                        }
                    ],
                },
                align_code=1,
            )

        self.assertEqual(result["status"], "partial")
        self.assertIn("cycles", str(result["error"]))
        self.assertEqual(
            result["rows"][0]["mismatched_metrics"], ["cycles"]
        )

    def test_elapsed_ms_fills_missing_cycles_per_s(self) -> None:
        filled = _rates_from_elapsed(
            {"cycles": 1522, "instructions": 384, "elapsed_ms": 4011}
        )
        self.assertAlmostEqual(filled["cycles_per_s"], 1522 / 4.011)
        with tempfile.TemporaryDirectory() as temp:
            comparison = Path(temp) / "comparison.json"
            comparison.write_text(
                json.dumps(
                    {
                        "cpp": {
                            "cycles": 1522,
                            "instructions": 384,
                            "elapsed_ms": 4011,
                        },
                        "rtl": {
                            "cycles": 1522,
                            "instructions": 384,
                            "elapsed_ms": 507,
                        },
                        "backends": {
                            "cpp": {"status": "pass", "error": ""},
                            "rtl": {"status": "pass", "error": ""},
                        },
                        "common_metrics_match": True,
                        "metrics": [],
                    }
                )
            )
            row = _row_from_comparison("hello.pto.trace", comparison)
        assert row is not None
        self.assertAlmostEqual(row["cycles_per_s"], 1522 / 4.011)
        self.assertAlmostEqual(row["verilator_cycles_per_s"], 1522 / 0.507)
        self.assertAlmostEqual(
            row["pycircuit_to_verilator_ratio"],
            (1522 / 4.011) / (1522 / 0.507),
        )

    def test_one_backend_failure_preserves_the_other_result(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            result = self._run_with_comparison(
                Path(temp),
                {
                    "cpp": {},
                    "rtl": {
                        "cycles": 11,
                        "cycles_per_s": 200,
                        "sim_wall_time_s": 1,
                    },
                    "backends": {
                        "cpp": {
                            "status": "fail",
                            "error": "cpp-replay failed with exit code 1",
                            "error_detail": "compiler error",
                        },
                        "rtl": {"status": "pass", "error": ""},
                    },
                    "common_metrics_match": None,
                    "metrics": [],
                },
                align_code=1,
            )

        row = result["rows"][0]
        # 只有 Verilator 跑通：整体按失败计（不算「部分通过」），但保留其数值
        self.assertEqual(result["status"], "fail")
        self.assertIn("PyCircuit", str(result["error"]))
        self.assertEqual(row["error_detail"], "compiler error")
        self.assertEqual(row["verilator_cycles_per_s"], 200)

    def test_verilator_failure_preserves_pycircuit_result(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            result = self._run_with_comparison(
                Path(temp),
                {
                    "cpp": {
                        "cycles": 10,
                        "cycles_per_s": 100,
                        "sim_wall_time_s": 2,
                    },
                    "rtl": {},
                    "backends": {
                        "cpp": {"status": "pass", "error": ""},
                        "rtl": {
                            "status": "fail",
                            "error": "verilator-build failed with exit code 1",
                            "error_detail": "verilator error",
                        },
                    },
                    "common_metrics_match": None,
                    "metrics": [],
                },
                align_code=1,
            )

        row = result["rows"][0]
        # 只有 PyCircuit 跑通：同样按失败计
        self.assertEqual(result["status"], "fail")
        self.assertIn("Verilator", str(result["error"]))
        self.assertEqual(row["cycles_per_s"], 100)
        self.assertEqual(
            row["verilator_error_detail"], "verilator error"
        )

    def test_both_backend_failures_are_a_total_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            result = self._run_with_comparison(
                Path(temp),
                {
                    "cpp": {},
                    "rtl": {},
                    "backends": {
                        "cpp": {
                            "status": "fail",
                            "error": "cpp-generate failed with exit code 1",
                        },
                        "rtl": {
                            "status": "fail",
                            "error": "verilator-build failed with exit code 1",
                        },
                    },
                    "common_metrics_match": None,
                    "metrics": [],
                },
                align_code=1,
            )

        self.assertEqual(result["status"], "fail")
        self.assertIn("PyCircuit", str(result["error"]))
        self.assertIn("Verilator", str(result["error"]))

    def test_runner_parses_matrix_and_reads_commit_author(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = fixture_config(root / "DavinciOO_unify")
            script = (
                config.davincioo_root
                / "model/rtl/run_pycircuit_trace_align.sh"
            )
            task = Task(1, "poll:perf:sha", "perf", SHA_A, "", "url", 1)
            clone_attempts = 0
            fetch_attempts = 0
            matrix_commands: list[list[str]] = []
            clone_paths: list[Path] = []

            def fake_run(command, *, cwd, env, timeout_s):
                nonlocal clone_attempts, fetch_attempts, matrix_commands
                del env, timeout_s
                if command[0] == "git" and command[1] == "clone":
                    clone_attempts += 1
                    clone_paths.append(Path(command[-1]))
                    Path(command[-1]).mkdir(parents=True)
                    if clone_attempts == 1:
                        return 128, "temporary clone network failure", False
                elif command[0] == "git" and command[1] == "fetch":
                    fetch_attempts += 1
                    if fetch_attempts == 1:
                        return -15, "temporary fetch timeout", True
                elif command[:3] == ["git", "show", "-s"]:
                    return 0, "Commit Author\n", False
                elif command[0] == "build-pycircuit":
                    pycc = cwd / ".pycircuit_out/toolchain/install/bin/pycc"
                    pycc.parent.mkdir(parents=True)
                    pycc.write_text("fixture")
                    return (
                        0,
                        (
                            "build ok "
                            "https://open.feishu.cn/open-apis/bot/v2/hook/"
                            "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
                        ),
                        False,
                    )
                elif command[:2] == ["bash", str(script)]:
                    matrix_commands.append(list(command))
                    out_dir = Path(command[4])
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "comparison.json").write_text(
                        json.dumps(
                            {
                                "cpp": {
                                    "instructions": 384,
                                    "cycles": 24883,
                                    "sim_wall_time_s": 15.0,
                                    "inst_per_s": 25.6,
                                    "cycles_per_s": 1658.9,
                                },
                                "rtl": {
                                    "cycles": 24883,
                                    "sim_wall_time_s": 1.0,
                                    "cycles_per_s": 24883.0,
                                },
                                "backends": {
                                    "cpp": {
                                        "status": "pass",
                                        "error": "",
                                    },
                                    "rtl": {
                                        "status": "pass",
                                        "error": "",
                                    },
                                },
                                "common_metrics_match": True,
                                "metrics": [],
                            }
                        )
                    )
                return 0, "ok", False

            with (
                mock.patch("auto_perf.prepare._run", side_effect=fake_run),
                mock.patch("auto_perf.prepare.time.sleep") as sleep,
            ):
                result = run_task(task, config)
            self.assertEqual(result["status"], "pass")
            self.assertEqual(result["author"], "Commit Author")
            self.assertEqual(len(result["rows"]), 1)
            top = result["rows"][0]
            self.assertEqual(top["variant"], "davinci_top")
            self.assertEqual(top["trace_name"], config.trace.name)
            self.assertEqual(top["simulated_cycles"], 24883)
            self.assertEqual(top["verilator_cycles_per_s"], 24883.0)
            self.assertAlmostEqual(
                top["pycircuit_to_verilator_ratio"],
                1658.9 / 24883.0,
                places=3,
            )
            self.assertTrue(top["common_metrics_match"])
            self.assertEqual(clone_attempts, 2)
            self.assertEqual(
                clone_paths, [config.work_dir / "perf" / "pycircuit"] * 2
            )
            self.assertFalse((config.work_dir / "perf").exists())
            self.assertEqual(fetch_attempts, 2)
            self.assertEqual(sleep.call_args_list, [mock.call(5), mock.call(5)])
            self.assertEqual(len(matrix_commands), 1)
            align_command = matrix_commands[0]
            self.assertEqual(align_command[1], str(script))
            self.assertEqual(Path(align_command[2]), config.work_dir / "perf" / "pycircuit")
            self.assertEqual(Path(align_command[3]), config.trace)
            self.assertEqual(align_command[4], str(config.work_dir / "perf" / "align-davinci-top" / "align"))
            self.assertEqual(align_command[5], "128")
            self.assertEqual(align_command[6], "7")
            self.assertEqual(align_command[7], "40")
            self.assertEqual(align_command[8], "clang++-test")
            log_dir = Path(result["local_log_dir"])
            execution = (log_dir / "execution.log").read_text()
            persisted = json.loads((log_dir / "result.json").read_text())
            self.assertIn("===== clone attempt 1/11 =====", execution)
            self.assertIn("===== clone attempt 2/11 =====", execution)
            self.assertIn("===== fetch attempt 1/11 =====", execution)
            self.assertIn("===== fetch attempt 2/11 =====", execution)
            self.assertIn("===== pycc-build =====", execution)
            self.assertIn(
                "===== davinci-top-align:trace.pto =====", execution
            )
            self.assertIn("[redacted]", execution)
            self.assertNotIn("open.feishu.cn", execution)
            self.assertEqual(persisted["status"], "pass")

    def test_runner_aligns_every_configured_trace(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = fixture_config(root)
            first = root / "one.pto.trace"
            second = root / "two.pto.trace"
            first.write_text("one\n")
            second.write_text("two\n")
            config = replace(config, traces=(first, second))
            script = (
                config.davincioo_root
                / "model/rtl/run_pycircuit_trace_align.sh"
            )
            task = Task(1, "poll:perf:sha", "perf", SHA_A, "", "url", 1)
            align_envs: list[dict[str, str]] = []
            align_traces: list[str] = []

            def fake_run(command, *, cwd, env, timeout_s):
                del timeout_s
                if command[:2] == ["git", "clone"]:
                    Path(command[-1]).mkdir(parents=True)
                elif command[:3] == ["git", "show", "-s"]:
                    return 0, "Commit Author\n", False
                elif command[0] == "build-pycircuit":
                    pycc = cwd / ".pycircuit_out/toolchain/install/bin/pycc"
                    pycc.parent.mkdir(parents=True)
                    pycc.write_text("fixture")
                elif command[:2] == ["bash", str(script)]:
                    align_envs.append(dict(env or {}))
                    align_traces.append(command[3])
                    out_dir = Path(command[4])
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "comparison.json").write_text(
                        json.dumps(
                            {
                                "cpp": {"cycles": 1, "cycles_per_s": 1},
                                "rtl": {"cycles": 1, "cycles_per_s": 1},
                                "backends": {
                                    "cpp": {"status": "pass", "error": ""},
                                    "rtl": {"status": "pass", "error": ""},
                                },
                                "common_metrics_match": True,
                                "metrics": [],
                            }
                        )
                    )
                return 0, "ok", False

            with mock.patch("auto_perf.prepare._run", side_effect=fake_run):
                result = run_task(task, config)

            self.assertEqual(result["status"], "pass")
            self.assertEqual(
                [row["trace_name"] for row in result["rows"]],
                ["one.pto.trace", "two.pto.trace"],
            )
            self.assertEqual(align_traces, [str(first), str(second)])
            self.assertNotIn("SKIP_MODEL_GENERATE", align_envs[0])
            self.assertEqual(align_envs[1].get("SKIP_MODEL_GENERATE"), "1")
            self.assertEqual(align_envs[0].get("PYC_REPLAY_PCH"), "1")
            self.assertEqual(align_envs[1].get("PYC_REPLAY_PCH"), "1")
            self.assertTrue(
                all(row["common_metrics_match"] for row in result["rows"])
            )

    def test_matrix_timeout_discards_stale_comparison_and_lists_unrun(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / "one.pto.trace"
            second = root / "two.pto.trace"
            third = root / "three.pto.trace"
            for path in (first, second, third):
                path.write_text("trace\n")
            config = replace(
                fixture_config(root), traces=(first, second, third)
            )
            script = (
                config.davincioo_root
                / "model/rtl/run_pycircuit_trace_align.sh"
            )
            task = Task(1, "poll:perf:sha", "perf", SHA_A, "", "url", 1)
            align_traces: list[str] = []

            def fake_run(command, *, cwd, env, timeout_s):
                del env, timeout_s
                if command[:2] == ["git", "clone"]:
                    Path(command[-1]).mkdir(parents=True)
                elif command[:3] == ["git", "show", "-s"]:
                    return 0, "Commit Author\n", False
                elif command[0] == "build-pycircuit":
                    pycc = cwd / ".pycircuit_out/toolchain/install/bin/pycc"
                    pycc.parent.mkdir(parents=True)
                    pycc.write_text("fixture")
                elif command[:2] == ["bash", str(script)]:
                    align_traces.append(command[3])
                    out_dir = Path(command[4])
                    out_dir.mkdir(parents=True, exist_ok=True)
                    if command[3] == str(first):
                        (out_dir / "comparison.json").write_text(
                            json.dumps(
                                {
                                    "cpp": {
                                        "cycles": 10,
                                        "cycles_per_s": 100,
                                        "sim_wall_time_s": 0.1,
                                    },
                                    "rtl": {
                                        "cycles": 10,
                                        "cycles_per_s": 200,
                                        "sim_wall_time_s": 0.05,
                                    },
                                    "backends": {
                                        "cpp": {"status": "pass", "error": ""},
                                        "rtl": {"status": "pass", "error": ""},
                                    },
                                    "common_metrics_match": True,
                                    "metrics": [],
                                }
                            )
                        )
                        return 0, "first align ok", False
                    return -15, "killed during cpp-replay", True
                return 0, "ok", False

            with mock.patch("auto_perf.prepare._run", side_effect=fake_run):
                result = run_task(task, config)

            self.assertEqual(result["status"], "timeout")
            self.assertEqual(
                result["error"],
                "davinci_top align timed out after 60s",
            )
            self.assertNotIn("align exited with code", str(result["error"]))
            self.assertEqual(align_traces, [str(first), str(second)])
            names = [row["trace_name"] for row in result["rows"]]
            self.assertEqual(
                names, ["one.pto.trace", "two.pto.trace", "three.pto.trace"]
            )
            self.assertTrue(result["rows"][0]["common_metrics_match"])
            self.assertEqual(result["rows"][0]["cycles_per_s"], 100)
            self.assertEqual(result["rows"][1]["error"], ALIGN_TIMEOUT_ERROR)
            self.assertNotIn("cycles_per_s", result["rows"][1])
            self.assertEqual(result["rows"][2]["error"], NOT_RUN_TIMEOUT_ERROR)
            card = build_card(result, None)
            markdown = card["card"]["body"]["elements"][0]["content"]
            self.assertIn("**状态：** 超时", markdown)
            self.assertIn("**结果：** pass 1，fail 0，timeout 2", markdown)

    def test_clone_timeout_is_reported_as_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            task = Task(1, "poll:perf:sha", "perf", SHA_A, "", "url", 1)
            with (
                mock.patch(
                    "auto_perf.prepare._run",
                    return_value=(-15, "clone timed out", True),
                ),
                mock.patch("auto_perf.prepare.time.sleep"),
            ):
                result = run_task(task, config)
            self.assertEqual(result["status"], "timeout")
            self.assertEqual(result["stage"], "clone")
            self.assertIn("timed out", str(result["error"]))

    def test_fetch_timeout_is_reported_as_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            task = Task(1, "poll:perf:sha", "perf", SHA_A, "", "url", 1)

            def fake_run(command, *, cwd, env, timeout_s):
                del env, timeout_s
                if command[:2] == ["git", "clone"]:
                    Path(command[-1]).mkdir(parents=True)
                    return 0, "clone ok", False
                if command[:2] == ["git", "fetch"]:
                    return -15, "fetch timed out", True
                raise AssertionError(f"unexpected command after fetch: {command}")

            with (
                mock.patch("auto_perf.prepare._run", side_effect=fake_run),
                mock.patch("auto_perf.prepare.time.sleep"),
            ):
                result = run_task(task, config)
            self.assertEqual(result["status"], "timeout")
            self.assertEqual(result["stage"], "fetch")
            self.assertIn("timed out", str(result["error"]))

    def test_compile_timeout_is_reported_as_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            task = Task(1, "poll:perf:sha", "perf", SHA_A, "", "url", 1)

            def fake_run(command, *, cwd, env, timeout_s):
                del env, timeout_s
                if command[:2] == ["git", "clone"]:
                    Path(command[-1]).mkdir(parents=True)
                elif command[:3] == ["git", "show", "-s"]:
                    return 0, "Commit Author\n", False
                elif command[0] == "build-pycircuit":
                    return -15, "pycc build killed", True
                return 0, "ok", False

            with mock.patch("auto_perf.prepare._run", side_effect=fake_run):
                result = run_task(task, config)
            self.assertEqual(result["status"], "timeout")
            self.assertEqual(result["stage"], "compile")
            self.assertEqual(result["error"], "pycc build timed out")

    def test_clone_failure_still_persists_result(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            task = Task(1, "poll:perf:sha", "perf", SHA_A, "", "url", 1)
            with (
                mock.patch(
                    "auto_perf.prepare._run",
                    return_value=(1, "fatal: clone failed", False),
                ) as run,
                mock.patch("auto_perf.prepare.time.sleep") as sleep,
            ):
                result = run_task(task, config)
            persisted = json.loads(
                (Path(result["local_log_dir"]) / "result.json").read_text()
            )
            execution = (
                Path(result["local_log_dir"]) / "execution.log"
            ).read_text()
            self.assertEqual(run.call_count, 11)
            self.assertEqual(sleep.call_count, 10)
            self.assertEqual(result["stage"], "clone")
            self.assertEqual(persisted["status"], "fail")
            self.assertIn("fatal: clone failed", persisted["log_tail"])
            self.assertIn("===== clone attempt 11/11 =====", execution)
            self.assertFalse((config.work_dir / "perf").exists())

    def test_compile_failure_is_not_retried(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            task = Task(1, "poll:perf:sha", "perf", SHA_A, "", "url", 1)
            build_attempts = 0

            def fake_run(command, *, cwd, env, timeout_s):
                nonlocal build_attempts
                del env, timeout_s
                if command[:2] == ["git", "clone"]:
                    Path(command[-1]).mkdir(parents=True)
                elif command[:3] == ["git", "show", "-s"]:
                    return 0, "Commit Author\n", False
                elif command[0] == "build-pycircuit":
                    build_attempts += 1
                    return 1, "compile error", False
                return 0, "ok", False

            with (
                mock.patch("auto_perf.prepare._run", side_effect=fake_run),
                mock.patch("auto_perf.prepare.time.sleep") as sleep,
            ):
                result = run_task(task, config)
            self.assertEqual(result["stage"], "compile")
            self.assertEqual(build_attempts, 1)
            sleep.assert_not_called()

    def test_fetch_failure_is_reported_after_ten_retries(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            task = Task(1, "poll:perf:sha", "perf", SHA_A, "", "url", 1)
            fetch_attempts = 0

            def fake_run(command, *, cwd, env, timeout_s):
                nonlocal fetch_attempts
                del env, timeout_s
                if command[:2] == ["git", "clone"]:
                    Path(command[-1]).mkdir(parents=True)
                    return 0, "clone ok", False
                if command[:2] == ["git", "fetch"]:
                    fetch_attempts += 1
                    return 128, "fetch network failure", False
                raise AssertionError(f"unexpected command after fetch: {command}")

            with (
                mock.patch("auto_perf.prepare._run", side_effect=fake_run),
                mock.patch("auto_perf.prepare.time.sleep") as sleep,
            ):
                result = run_task(task, config)
            self.assertEqual(result["stage"], "fetch")
            self.assertEqual(fetch_attempts, 11)
            self.assertEqual(sleep.call_count, 10)

    def test_expired_task_logs_are_removed_only_by_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = fixture_config(root)
            old = config.log_dir / "task-old"
            recent = config.log_dir / "task-recent"
            unrelated = config.log_dir / "keep-me"
            for directory in (old, recent, unrelated):
                directory.mkdir(parents=True, exist_ok=True)
            expired = time.time() - 31 * 86400
            os.utime(old, (expired, expired))
            task = Task(1, "poll:perf:sha", "perf", SHA_A, "", "url", 1)
            artifacts = _TaskArtifacts(config, task)
            self.assertFalse(old.exists())
            self.assertTrue(recent.exists())
            self.assertTrue(unrelated.exists())
            self.assertIsNotNone(artifacts.directory)


class WorkerTests(unittest.TestCase):
    def test_timeout_status_is_persisted_without_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = replace(fixture_config(Path(temp)), dry_run_feishu=True)
            store = Store(config.state_db)
            store.initialize()
            store.enqueue(
                delivery_id="poll:perf:sha",
                branch="perf",
                sha=SHA_A,
                github_repo=config.github_repo,
            )
            task = store.claim()
            assert task is not None
            worker = Worker(config, store, lambda _card: "", lambda: True)
            with mock.patch(
                "auto_perf.worker.run_task",
                return_value={
                    "status": "timeout",
                    "stage": "complete",
                    "error": "davinci_top align timed out after 60s",
                    "branch": "perf",
                    "sha": SHA_A,
                    "rows": [],
                },
            ):
                worker._process(task)
            self.assertEqual(store.counts()["timeout"], 1)
            self.assertIsNone(store.baseline("perf"))
            persisted = store.task_result("poll:perf:sha")
            assert persisted is not None
            self.assertEqual(persisted["status"], "timeout")


if __name__ == "__main__":
    unittest.main()


class AreaTests(unittest.TestCase):
    """Nangate45 area synthesis: parsing, flow, and decoupled scheduling."""

    def test_parse_area_report_extracts_area_and_cells(self) -> None:
        report = (
            "   Number of wires:                 12\n"
            "   Number of cells:                345\n"
            "   Chip area for module:  1234.567890\n"
        )
        parsed = parse_area_report(report)
        self.assertEqual(parsed["chip_area"], 1234.56789)
        self.assertEqual(parsed["cells"], 345)

    def test_parse_area_report_handles_missing_values(self) -> None:
        parsed = parse_area_report("nothing useful")
        self.assertIsNone(parsed["chip_area"])
        self.assertIsNone(parsed["cells"])

    def test_render_yosys_script_rejects_bad_top(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaises(ValueError):
                render_yosys_script(
                    top="bad top; rm -rf /",
                    verilog_path=root / "a.v",
                    liberty=root / "nangate45.lib",
                    report_path=root / "stat.rpt",
                    mapped_path=root / "a.mapped.v",
                )

    def test_render_yosys_script_quotes_paths(self) -> None:
        script = render_yosys_script(
            top="counter",
            verilog_path=Path("/tmp/dir with space/a.v"),
            liberty=Path("/tmp/lib/nangate45.lib"),
            report_path=Path("/tmp/out/stat.rpt"),
            mapped_path=Path("/tmp/out/counter.mapped.v"),
        )
        self.assertIn("hierarchy -check -top counter", script)
        self.assertIn("abc -liberty", script)
        self.assertIn("dfflibmap -liberty", script)
        self.assertIn("stat -liberty", script)

    @unittest.skipIf(shutil.which("yosys") is None, "yosys not installed")
    def test_run_area_synthesis_smoke_with_yosys(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            verilog = root / "counter.v"
            verilog.write_text(
                "module counter(input clk, output reg [7:0] count);\n"
                "always @(posedge clk) count <= count + 1;\n"
                "endmodule\n"
            )
            liberty = root / "nangate45.lib"
            # A stub liberty exercises the structured failure path: the
            # full flow is covered by the pinned vendor library locally.
            liberty.write_text("library (stub) { }\n")
            result = run_area_synthesis(
                verilog,
                "counter",
                root / "work",
                yosys="yosys",
                liberty=liberty,
                timeout_s=120,
            )
            self.assertIn(result["status"], {"pass", "fail"})
            if result["status"] == "fail":
                self.assertTrue(result["error"])
            self.assertIsNotNone(result["total_seconds"])

    def test_run_area_synthesis_missing_input_is_structured_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            result = run_area_synthesis(
                root / "missing.v",
                "counter",
                root / "work",
                yosys="yosys",
                liberty=root / "lib.lib",
                timeout_s=10,
            )
        self.assertEqual(result["status"], "fail")
        self.assertIn("missing", result["error"])

    def test_area_card_renders_pass_and_failure(self) -> None:
        passed = build_area_card(
            {
                "status": "pass",
                "branch": "perf",
                "sha": SHA_A,
                "commit_url": "https://example/commit/" + SHA_A,
                "author": "tester",
                "top": "v5_superscalar_v5_core",
                "chip_area": 123456.789,
                "cells": 4321,
                "total_seconds": 12.5,
                "error": "",
                "log_dir": "/tmp/area",
            }
        )
        body = passed["card"]["body"]["elements"][0]["content"]
        self.assertIn("面积测试", passed["card"]["header"]["title"]["content"])
        self.assertIn("123,457", body)
        self.assertIn("4321", body)
        failed = build_area_card(
            {
                "status": "fail",
                "branch": "perf",
                "sha": SHA_A,
                "commit_url": "",
                "author": "tester",
                "top": "v5_superscalar_v5_core",
                "chip_area": None,
                "cells": None,
                "total_seconds": 1.0,
                "error": "yosys exited with code 1",
                "log_dir": "",
            }
        )
        failed_body = failed["card"]["body"]["elements"][0]["content"]
        self.assertIn("yosys exited with code 1", failed_body)
        self.assertEqual(failed["card"]["header"]["template"], "red")

    def test_worker_submits_area_only_on_pass(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = replace(fixture_config(Path(temp)), dry_run_feishu=True)
            store = Store(config.state_db)
            store.initialize()
            submitted: list = []
            worker = Worker(
                config,
                store,
                lambda _card: "",
                lambda: True,
                area_submitter=lambda result, task=None: submitted.append(result),
            )
            store.enqueue(
                delivery_id="poll:area-pass:sha",
                branch="perf",
                sha=SHA_A,
                github_repo=config.github_repo,
            )
            task = store.claim()
            assert task is not None
            with mock.patch(
                "auto_perf.worker.run_task",
                return_value={"status": "pass", "branch": "perf", "sha": SHA_A, "rows": []},
            ):
                worker._process(task)
            self.assertEqual(len(submitted), 1)

            submitted.clear()
            store.enqueue(
                delivery_id="poll:area-fail:sha",
                branch="perf",
                sha=SHA_B,
                github_repo=config.github_repo,
            )
            task = store.claim()
            assert task is not None
            with mock.patch(
                "auto_perf.worker.run_task",
                return_value={"status": "fail", "branch": "perf", "sha": SHA_B, "rows": []},
            ):
                worker._process(task)
            self.assertEqual(submitted, [])

    def test_area_worker_runs_queued_job_with_bounded_pool(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = replace(
                fixture_config(root),
                dry_run_feishu=True,
                area_enabled=True,
                area_max_concurrent=2,
            )
            log_dir = root / "task-logs"
            area_dir = log_dir / "area"
            area_dir.mkdir(parents=True)
            (area_dir / "input.v").write_text("module input(); endmodule\n")
            cards: list = []
            worker = AreaWorker(config, cards.append)
            worker.start()
            try:
                self.assertTrue(
                    worker.submit(
                        {
                            "status": "pass",
                            "branch": "perf",
                            "sha": SHA_A,
                            "commit_url": "",
                            "author": "tester",
                            "local_log_dir": str(log_dir),
                        }
                    )
                )
                deadline = time.monotonic() + 30
                result_path = area_dir / "area_result.json"
                while time.monotonic() < deadline:
                    if result_path.is_file():
                        break
                    time.sleep(0.1)
                self.assertTrue(result_path.is_file())
                saved = json.loads(result_path.read_text(encoding="utf-8"))
                self.assertEqual(saved["branch"], "perf")
            finally:
                worker.stop()

    def test_area_worker_disabled_config_rejects_submission(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = replace(
                fixture_config(Path(temp)), area_enabled=False
            )
            worker = AreaWorker(config, lambda _card: "")
            self.assertFalse(worker.submit({"status": "pass"}))


class LocalRequestTests(unittest.TestCase):
    """Local HTTP-submitted test requests: store, runner, callback, API."""

    def _local_config(self, root: Path) -> Config:
        config = fixture_config(root)
        return replace(
            config,
            http_enabled=True,
            http_port=0,
            http_bind="127.0.0.1",
            http_token="",
            local_roots=(root / "requests",),
        )

    def _make_pycircuit_tree(self, root: Path) -> Path:
        source = root / "requests" / "my-pyc"
        (source / "compiler" / "frontend").mkdir(parents=True)
        return source

    def test_store_local_enqueue_claim_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp) / "state.sqlite3")
            store.initialize()
            delivery_id = "local:test-1"
            queued = store.enqueue_local(
                delivery_id=delivery_id,
                local_path="/tmp/my-pyc",
                branch_label="local:my-pyc",
                sha="c" * 40,
                callback_url="http://127.0.0.1:9/done",
            )
            self.assertTrue(queued)
            self.assertFalse(
                store.enqueue_local(
                    delivery_id=delivery_id,
                    local_path="/tmp/my-pyc",
                    branch_label="local:my-pyc",
                    sha="c" * 40,
                    callback_url="http://127.0.0.1:9/done",
                )
            )
            task = store.claim()
            assert task is not None
            self.assertEqual(task.local_path, "/tmp/my-pyc")
            self.assertEqual(
                task.callback_url, "http://127.0.0.1:9/done"
            )
            self.assertEqual(task.author, "local")

    def test_claim_remote_task_has_no_local_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp) / "state.sqlite3")
            store.initialize()
            store.enqueue(
                delivery_id="poll:x:1",
                branch="b",
                sha=SHA_A,
                github_repo="CISArch/pyCircuit",
            )
            task = store.claim()
            assert task is not None
            self.assertIsNone(task.local_path)
            self.assertIsNone(task.callback_url)

    def test_post_callback_retries_then_succeeds(self) -> None:
        calls: list[dict] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                calls.append(json.loads(self.rfile.read(length)))
                if len(calls) < 3:
                    self.send_response(500)
                else:
                    self.send_response(200)
                self.end_headers()

            def log_message(self, fmt, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/done"
            with mock.patch("auto_perf.callback.time.sleep"):
                error = post_callback(url, {"status": "pass"})
            self.assertEqual(error, "")
            self.assertEqual(len(calls), 3)
            self.assertEqual(calls[-1]["status"], "pass")
        finally:
            server.shutdown()
            server.server_close()

    def test_http_api_submit_and_status_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = self._local_config(root)
            source = self._make_pycircuit_tree(root)
            store = Store(root / "state.sqlite3")
            store.initialize()
            api = LocalTaskApi(config, store, lambda: None)
            api.start()
            try:
                port = api._server.server_port
                body = json.dumps(
                    {
                        "pycircuit_path": str(source),
                        "callback_url": "http://127.0.0.1:9/done",
                    }
                ).encode()
                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/tasks",
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(request, timeout=10) as response:
                    payload = json.loads(response.read())
                self.assertTrue(payload["queued"])
                task_id = payload["task_id"]
                self.assertTrue(task_id.startswith("local:"))
                status_url = f"http://127.0.0.1:{port}/api/tasks/{task_id}"
                with urllib.request.urlopen(status_url, timeout=10) as response:
                    record = json.loads(response.read())
                self.assertEqual(record.get("status"), "pending")
            finally:
                api.stop()

    def test_http_api_rejects_outside_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = self._local_config(root)
            outside = root / "outside"
            (outside / "compiler" / "frontend").mkdir(parents=True)
            store = Store(root / "state.sqlite3")
            store.initialize()
            api = LocalTaskApi(config, store, lambda: None)
            api.start()
            try:
                port = api._server.server_port
                body = json.dumps(
                    {
                        "pycircuit_path": str(outside),
                        "callback_url": "http://127.0.0.1:9/done",
                    }
                ).encode()
                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/tasks",
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(request, timeout=10)
                self.assertEqual(caught.exception.code, 400)
            finally:
                api.stop()

    def test_http_api_settings_get_and_put(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = self._local_config(root)
            store = Store(root / "state.sqlite3")
            store.initialize()
            api = LocalTaskApi(config, store, lambda: None)
            api.start()
            try:
                port = api._server.server_port
                settings_url = f"http://127.0.0.1:{port}/api/settings"
                with urllib.request.urlopen(settings_url, timeout=10) as response:
                    payload = json.loads(response.read())
                self.assertEqual(payload["cpp_params"]["hierarchy"], "flatten")
                self.assertEqual(payload["cpp_params"]["split"], "module")
                self.assertEqual(payload["cpp_params_source"], "default")
                body = json.dumps(
                    {
                        "cpp_params": {
                            "hierarchy": "hierarchical",
                            "shard_max_ast_nodes": 2000,
                        }
                    }
                ).encode()
                request = urllib.request.Request(
                    settings_url,
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="PUT",
                )
                with urllib.request.urlopen(request, timeout=10) as response:
                    saved = json.loads(response.read())
                self.assertTrue(saved["ok"])
                self.assertEqual(saved["cpp_params"]["hierarchy"], "hierarchical")
                self.assertEqual(saved["cpp_params"]["shard_max_ast_nodes"], 2000)
                self.assertEqual(saved["cpp_params"]["logic_depth"], 65535)
                self.assertEqual(saved["cpp_params_source"], "ui")
                self.assertEqual(
                    saved["cpp_params_explicit"],
                    {"hierarchy": "hierarchical", "shard_max_ast_nodes": 2000},
                )
                stored = json.loads(store.setting("cpp:params"))
                self.assertEqual(
                    stored,
                    {"hierarchy": "hierarchical", "shard_max_ast_nodes": 2000},
                )
                bad = json.dumps({"cpp_params": {"split": "chunk"}}).encode()
                request = urllib.request.Request(
                    settings_url,
                    data=bad,
                    headers={"Content-Type": "application/json"},
                    method="PUT",
                )
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(request, timeout=10)
                self.assertEqual(caught.exception.code, 400)
                clear = json.dumps({"cpp_params": {}}).encode()
                request = urllib.request.Request(
                    settings_url,
                    data=clear,
                    headers={"Content-Type": "application/json"},
                    method="PUT",
                )
                with urllib.request.urlopen(request, timeout=10) as response:
                    cleared = json.loads(response.read())
                self.assertEqual(cleared["cpp_params_source"], "default")
                self.assertEqual(cleared["cpp_params_explicit"], {})
                self.assertEqual(store.setting("cpp:params"), "")
            finally:
                api.stop()

    def test_worker_applies_stored_cpp_params(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = fixture_config(Path(temp))
            store = Store(config.state_db)
            store.initialize()
            seen: list[tuple[str, int]] = []

            def runner(_task, task_config):
                seen.append(
                    (
                        str(task_config.cpp_params["hierarchy"]),
                        int(task_config.cpp_params["shard_max_ast_nodes"]),
                    )
                )
                return {
                    "status": "pass",
                    "branch": "b",
                    "sha": SHA_A,
                    "rows": [],
                    "pipeline": "perf",
                }

            worker = Worker(
                config, store, lambda _card: "", lambda: True, runner=runner
            )
            for index in range(2):
                if index == 1:
                    store.save_setting(
                        "cpp:params",
                        json.dumps(
                            {"hierarchy": "hierarchical", "shard_max_ast_nodes": 2000}
                        ),
                    )
                store.enqueue(
                    delivery_id=f"poll:{index}:{SHA_A}",
                    branch="b",
                    sha=SHA_A,
                    github_repo=config.github_repo,
                )
                task = store.claim()
                assert task is not None
                worker._process(task)
            self.assertEqual(seen, [("flatten", 5000), ("hierarchical", 2000)])

    def test_worker_delivers_callback_for_local_task(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = replace(fixture_config(Path(temp)), dry_run_feishu=True)
            store = Store(config.state_db)
            store.initialize()
            delivery_id = "local:cb-1"
            store.enqueue_local(
                delivery_id=delivery_id,
                local_path="/tmp/does-not-matter",
                branch_label="local:x",
                sha=SHA_A,
                callback_url="http://127.0.0.1:9/done",
            )
            task = store.claim()
            assert task is not None
            worker = Worker(
                config,
                store,
                lambda _card: "",
                lambda: True,
            )
            with mock.patch(
                "auto_perf.worker.run_task",
                return_value={"status": "fail", "branch": "local:x", "sha": SHA_A, "rows": []},
            ), mock.patch(
                "auto_perf.callback.post_callback",
                return_value="",
            ) as poster:
                worker._process(task)
            self.assertEqual(poster.call_count, 1)
            payload = poster.call_args[0][1]
            self.assertEqual(payload["kind"], "perf")
            self.assertEqual(payload["status"], "fail")

    def test_worker_skips_feishu_card_for_local_task(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = replace(fixture_config(Path(temp)), dry_run_feishu=True)
            store = Store(config.state_db)
            store.initialize()
            store.enqueue_local(
                delivery_id="local:nocard-1",
                local_path="/tmp/x",
                branch_label="local:x",
                sha=SHA_B,
                callback_url="http://127.0.0.1:9/done",
            )
            task = store.claim()
            assert task is not None
            sent: list = []
            worker = Worker(
                config,
                store,
                lambda card: (sent.append(card) or ""),
                lambda: True,
            )
            with mock.patch(
                "auto_perf.worker.run_task",
                return_value={"status": "fail", "branch": "local:x", "sha": SHA_B, "rows": []},
            ), mock.patch(
                "auto_perf.callback.post_callback",
                return_value="",
            ):
                worker._process(task)
            self.assertEqual(sent, [])

    def test_area_worker_recovers_interrupted_job_on_start(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = replace(
                fixture_config(root),
                dry_run_feishu=True,
                area_enabled=True,
            )
            log_dir = root / "logs" / "task-x"
            area_dir = log_dir / "area"
            area_dir.mkdir(parents=True)
            (area_dir / "input.v").write_text("module input(); endmodule\n")
            # Interrupted: input.v saved but no area_result.json.
            (log_dir / "result.json").write_text(
                json.dumps(
                    {
                        "status": "pass",
                        "branch": "perf",
                        "sha": SHA_A,
                        "commit_url": "",
                        "author": "tester",
                        "local_log_dir": str(log_dir),
                        "area_top": "input",
                    }
                )
            )
            done: list = []
            worker = AreaWorker(config, done.append)
            worker.start()
            try:
                deadline = time.monotonic() + 30
                result_path = area_dir / "area_result.json"
                while time.monotonic() < deadline:
                    if result_path.is_file():
                        break
                    time.sleep(0.1)
                self.assertTrue(result_path.is_file())
            finally:
                worker.stop()

    def test_area_worker_skips_completed_area_on_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = replace(
                fixture_config(root),
                dry_run_feishu=True,
                area_enabled=True,
            )
            log_dir = root / "logs" / "task-done"
            area_dir = log_dir / "area"
            area_dir.mkdir(parents=True)
            (area_dir / "input.v").write_text("module input(); endmodule\n")
            (area_dir / "area_result.json").write_text("{}")
            worker = AreaWorker(config, lambda _card: "")
            self.assertEqual(worker._recover_interrupted(), 0)

    def test_area_card_replies_into_perf_card_thread(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = replace(
                fixture_config(root),
                dry_run_feishu=False,
                area_enabled=True,
            )
            log_dir = root / "task-logs"
            area_dir = log_dir / "area"
            area_dir.mkdir(parents=True)
            (area_dir / "input.v").write_text("module input(); endmodule\n")
            sent: list = []

            def fake_card(message, reply_to=""):
                sent.append(reply_to)
                return "", "om_area_card"

            worker = AreaWorker(config, lambda _card: "", send_card_fn=fake_card)
            worker.start()
            try:
                worker.submit(
                    {
                        "status": "pass",
                        "branch": "perf",
                        "sha": SHA_A,
                        "commit_url": "",
                        "author": "tester",
                        "local_log_dir": str(log_dir),
                        "card_message_id": "om_perf_root",
                    },
                )
                deadline = time.monotonic() + 30
                result_path = area_dir / "area_result.json"
                while time.monotonic() < deadline:
                    if result_path.is_file():
                        break
                    time.sleep(0.1)
                self.assertTrue(result_path.is_file())
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and not sent:
                    time.sleep(0.1)
                self.assertEqual(sent, ["om_perf_root"])
            finally:
                worker.stop()

    def test_redact_rewrites_container_paths_for_display(self) -> None:
        from auto_perf.security import redact as security_redact

        with mock.patch.dict(
            os.environ,
            {
                "AUTO_PERF_PATH_DISPLAY_MAP": (
                    "/app/auto_perf/logs=/host/logs"
                ),
            },
        ):
            text = security_redact(
                "see /app/auto_perf/logs/task-1/area/synthesis and /app/auto_perf/logs",
            )
        self.assertIn("/host/logs/task-1/area/synthesis", text)
        self.assertIn("/host/logs", text)
        self.assertNotIn("/app/auto_perf/logs", text)

    def test_http_api_commit_request_queues_remote_task(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = self._local_config(root)
            store = Store(root / "state.sqlite3")
            store.initialize()
            api = LocalTaskApi(config, store, lambda: None)
            api.start()
            try:
                port = api._server.server_port
                body = json.dumps(
                    {
                        "commit": "zxy/feat/cycle-combine",
                        "callback_url": "http://127.0.0.1:9/done",
                    }
                ).encode()
                with mock.patch(
                    "auto_perf.http_api.list_remote_branches",
                    return_value={"zxy/feat/cycle-combine": SHA_A},
                ), mock.patch(
                    "auto_perf.http_api.resolve_target",
                    return_value=SimpleNamespace(
                        label="zxy/feat/cycle-combine",
                        sha=SHA_A,
                        source="branch",
                    ),
                ):
                    request = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/tasks",
                        data=body,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(request, timeout=10) as response:
                        payload = json.loads(response.read())
                self.assertTrue(payload["queued"])
                self.assertEqual(payload["sha"], SHA_A)
                record = store.task_result(payload["task_id"])
                assert record is not None
                self.assertEqual(record["status"], "pending")
                request_row = store.local_request(payload["task_id"])
                assert request_row is not None
                self.assertIsNone(request_row["local_path"])
            finally:
                api.stop()

    def test_http_api_commit_resolution_error_returns_400(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = self._local_config(root)
            store = Store(root / "state.sqlite3")
            store.initialize()
            api = LocalTaskApi(config, store, lambda: None)
            api.start()
            try:
                port = api._server.server_port
                body = json.dumps(
                    {
                        "commit": "no-such-branch",
                        "callback_url": "http://127.0.0.1:9/done",
                    }
                ).encode()
                with mock.patch(
                    "auto_perf.http_api.list_remote_branches",
                    return_value={"main": SHA_A},
                ):
                    request = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/tasks",
                        data=body,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        urllib.request.urlopen(request, timeout=10)
                self.assertEqual(caught.exception.code, 400)
            finally:
                api.stop()

    def test_store_commit_request_has_null_local_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp) / "state.sqlite3")
            store.initialize()
            self.assertTrue(
                store.enqueue_local(
                    delivery_id="local:remote-1",
                    branch_label="commit/abc1234",
                    sha=SHA_A,
                    callback_url="http://127.0.0.1:9/done",
                    local_path=None,
                )
            )
            task = store.claim()
            assert task is not None
            self.assertIsNone(task.local_path)
            self.assertIsNotNone(task.callback_url)

    def test_collect_pass_ir_copies_dumps_into_log_dir(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = fixture_config(root)
            task = Task(
                id=1,
                delivery_id="local:ir",
                branch="b",
                sha=SHA_A,
                author="a",
                commit_url="",
                attempts=1,
            )
            artifacts = _TaskArtifacts(config, task)
            assert artifacts.directory is not None
            dumps = root / "pass-ir" / "cpp"
            dumps.mkdir(parents=True)
            (dumps / "01-canonicalize-after.mlir").write_text("ir\n")
            (root / "pass-ir" / "verilator").mkdir()
            (root / "pass-ir" / "verilator" / "02-opt-after.mlir").write_text(
                "ir2\n"
            )
            _collect_pass_ir(artifacts, root)
            target = artifacts.directory / "pass_ir"
            self.assertTrue((target / "cpp" / "01-canonicalize-after.mlir").is_file())
            self.assertTrue(
                (target / "verilator" / "02-opt-after.mlir").is_file()
            )

    def test_collect_pass_ir_without_dumps_is_noop(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = fixture_config(root)
            task = Task(
                id=2,
                delivery_id="local:ir2",
                branch="b",
                sha=SHA_A,
                author="a",
                commit_url="",
                attempts=1,
            )
            artifacts = _TaskArtifacts(config, task)
            _collect_pass_ir(artifacts, root)
            assert artifacts.directory is not None
            self.assertFalse((artifacts.directory / "pass_ir").exists())

    def test_dump_pass_ir_zero_max_lines_is_allowed(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "AUTO_PERF_DUMP_PASS_IR_MAX_LINES": "0",
                "AUTO_PERF_DUMP_PASS_IR_PHASE": "both",
            },
        ):
            config = Config.from_env()
        self.assertEqual(config.dump_pass_ir_max_lines, 0)
        self.assertEqual(config.dump_pass_ir_phase, "both")
