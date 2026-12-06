"""Feishu interactive-card rendering and delivery."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import threading
import time
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request
from zoneinfo import ZoneInfo

from ..engine.security import redact


_TOKEN_LOCK = threading.Lock()
_TOKEN_CACHE: dict[str, tuple[str, float]] = {}


def build_text_message(text: str) -> dict[str, Any]:
    """Build a plain message for queue and polling notifications."""

    return {"msg_type": "text", "content": {"text": redact(text)}}


def _number(value: object) -> float | None:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _format_rate(value: object) -> str:
    number = _number(value)
    if number is None:
        return "-"
    if abs(number) >= 100_000:
        return f"{number:,.0f}"
    if abs(number) >= 1_000:
        return f"{number:,.1f}"
    return f"{number:.3f}".rstrip("0").rstrip(".")


def _format_ratio(value: object) -> str:
    number = _number(value)
    if number is None:
        return "-"
    if 0 < abs(number) < 0.01:
        return f"{number:.4f}x"
    if abs(number) < 1:
        return f"{number:.3f}x"
    return f"{number:.2f}x"


def _alignment(item: dict[str, Any]) -> str:
    error = str(item.get("error") or "")
    if "timed out" in error:
        return "TIMEOUT"
    if item.get("error") or item.get("verilator_error"):
        return "ERROR"
    if item.get("common_metrics_match") is True:
        return "MATCH"
    if item.get("common_metrics_match") is False:
        return "DIFF"
    return "-"


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def _trace_rows(rows: object) -> list[dict[str, Any]]:
    if not isinstance(rows, list):
        return []
    return [item for item in rows if isinstance(item, dict)]


def _column_mean(
    rows: list[dict[str, Any]], key: str, *, skip_if: str | None = None
) -> float | None:
    values: list[float] = []
    for item in rows:
        if skip_if and item.get(skip_if):
            continue
        number = _number(item.get(key))
        if number is not None:
            values.append(number)
    return _mean(values)


def _average_metrics(rows: list[dict[str, Any]]) -> tuple[float | None, float | None, float | None]:
    """Mean of the three numeric columns used by result and history tables."""

    return (
        _column_mean(rows, "cycles_per_s", skip_if="error"),
        _column_mean(rows, "verilator_cycles_per_s", skip_if="verilator_error"),
        _column_mean(rows, "pycircuit_to_verilator_ratio"),
    )


def _average_table_row(rows: list[dict[str, Any]]) -> str:
    """First table body row: mean of later traces' numeric columns."""

    pycircuit, verilator, ratio = _average_metrics(rows)
    return (
        f"| 平均 | - | "
        f"{_format_rate(pycircuit)} | "
        f"{_format_rate(verilator)} | "
        f"{_format_ratio(ratio)} |"
    )


def _format_history_time(value: object) -> str:
    """Render a stored UTC timestamp as Asia/Shanghai month-day time."""

    text = str(value or "").strip()
    if not text:
        return "-"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return "-"
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    local = moment.astimezone(ZoneInfo("Asia/Shanghai"))
    return local.strftime("%m-%d %H:%M")


_HISTORY_PAGE_SIZE = 10


def _paginate_history(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    """Keep the newest page of records and describe the rest.

    The Feishu Card 2.0 markdown table has no interactive pagination, so the
    newest page is rendered as a table and older records are summarized in a
    trailing note (users can query an individual run by commit prefix).
    """

    if len(records) <= _HISTORY_PAGE_SIZE:
        return records, ""
    overflow = len(records) - _HISTORY_PAGE_SIZE
    older = records[_HISTORY_PAGE_SIZE:]
    oldest = _format_history_time(
        older[-1].get("finished_at") or older[-1].get("started_at")
    )
    note = (
        f"（表中展示最新 {len(records[:_HISTORY_PAGE_SIZE])} 条；另有 {overflow} 条更早记录，"
        f"最早到 {oldest}。可发送 7 位以上 commit 前缀单独查询某次结果。）"
    )
    return records[:_HISTORY_PAGE_SIZE], note


def build_history_markdown(
    records: list[dict[str, Any]], baseline: str = ""
) -> str:
    """Summarize recent finished tasks as one average row per run."""

    if not records:
        return "暂无已完成的测试记录。"
    page, note = _paginate_history(records)
    scope = f"baseline：{baseline}；" if baseline else ""
    lines = [
        f"最近 {len(records)} 次已完成测试平均（{scope}本页 {len(page)} 条，每页最多 {_HISTORY_PAGE_SIZE} 条）：",
        "",
        (
            "| 分支 / 提交 | 测试时间 | PyCircuit cycle/s | "
            "Verilator cycle/s | P/V ratio |"
        ),
        "| --- | --- | ---: | ---: | ---: |",
    ]
    for record in page:
        branch = str(record.get("branch") or "unknown")
        sha = str(record.get("sha") or "")
        stamp = _format_history_time(
            record.get("finished_at") or record.get("started_at")
        )
        result = record.get("result")
        rows = _trace_rows(result.get("rows") if isinstance(result, dict) else None)
        pycircuit, verilator, ratio = _average_metrics(rows)
        short = sha[:8] if sha else "-"
        lines.append(
            f"| `{branch}` / `{short}` | {stamp} | "
            f"{_format_rate(pycircuit)} | "
            f"{_format_rate(verilator)} | "
            f"{_format_ratio(ratio)} |"
        )
    if note:
        lines.extend(["", note])
    return "\n".join(lines)


def build_branch_best_markdown(
    entries: list[dict[str, Any]], baseline: str = ""
) -> str:
    """Render per-branch best results sorted by P/V ratio, highest first.

    ``entries`` items carry ``branch``, ``sha``, ``finished_at``, ``status``
    and the averaged numeric columns; branches without any finished task are
    listed with ``-`` columns at the bottom, sorted by branch name.
    """

    if not entries:
        return "暂无远端分支，无法汇总各分支最佳性能。"
    tested = [item for item in entries if item.get("tested")]
    untested = [item for item in entries if not item.get("tested")]
    tested.sort(
        key=lambda item: (
            -(item["ratio"] if item["ratio"] is not None else float("-inf")),
            str(item.get("branch")),
        )
    )
    untested.sort(key=lambda item: str(item.get("branch")))
    lines = [
        f"各分支最佳性能（baseline：{baseline or '-'}；共 {len(entries)} 个远端分支，"
        "按 P/V ratio 从大到小；数字取该分支当前 head commit 最新一次已完成测试）：",
        "",
        (
            "| 分支 / 提交 | 状态 | 测试时间 | PyCircuit cycle/s | "
            "Verilator cycle/s | P/V ratio |"
        ),
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for item in tested:
        lines.append(_branch_best_row(item))
    for item in untested:
        lines.append(_branch_best_row(item))
    return "\n".join(lines)


def _branch_best_row(item: dict[str, Any]) -> str:
    branch = str(item.get("branch") or "unknown")
    sha = str(item.get("sha") or "")
    short = sha[:8] if sha else "-"
    status_labels = {
        "pass": "PASS",
        "partial": "部分失败",
        "fail": "FAIL",
        "timeout": "超时",
    }
    if item.get("tested"):
        status = status_labels.get(str(item.get("status")), str(item.get("status")))
        stamp = _format_history_time(
            item.get("finished_at") or item.get("started_at")
        )
        pycircuit = _format_rate(item.get("pycircuit"))
        verilator = _format_rate(item.get("verilator"))
        ratio = _format_ratio(item.get("ratio"))
    else:
        status = "未测试"
        stamp = "-"
        pycircuit = "-"
        verilator = "-"
        ratio = "-"
    return (
        f"| `{branch}` / `{short}` | {status} | {stamp} | "
        f"{pycircuit} | {verilator} | {ratio} |"
    )


_SOURCE_LABELS = (
    ("feishu:", "飞书指令"),
    ("poll:", "GitHub 轮询"),
    ("local:", "本地 API"),
)


def _task_source(delivery_id: object) -> str:
    """Map a task delivery id prefix to its human-readable origin."""

    text = str(delivery_id or "")
    for prefix, label in _SOURCE_LABELS:
        if text.startswith(prefix):
            return label
    return "未知"


def build_status_markdown(
    tasks: list[dict[str, Any]], counts: dict[str, int]
) -> str:
    """Render the running task and pending queue grouped by origin."""

    running = [item for item in tasks if item.get("status") == "running"]
    pending = [item for item in tasks if item.get("status") != "running"]
    source_counts = {label: 0 for _, label in _SOURCE_LABELS}
    for item in tasks:
        source_counts[_task_source(item.get("delivery_id"))] = (
            source_counts.get(_task_source(item.get("delivery_id")), 0) + 1
        )
    origin_summary = " · ".join(
        f"{label} {source_counts.get(label, 0)}" for _, label in _SOURCE_LABELS
    )
    if not tasks:
        lines = ["当前没有排队或进行中的测试。"]
    else:
        lines = [
            (
                f"当前测试队列：进行中 {len(running)} · 排队 {len(pending)}"
                f"（{origin_summary}）"
            ),
            "",
            "| 位置 | 流水线 | Baseline | 分支 / 提交 | 来源 | 时间 |",
            "| --- | --- | --- | --- | --- | ---: |",
        ]
        for item in running:
            stamp = _format_history_time(
                item.get("started_at") or item.get("created_at")
            )
            lines.append(_status_row("进行中", item, stamp))
        for position, item in enumerate(pending, start=1):
            stamp = _format_history_time(item.get("created_at"))
            lines.append(_status_row(f"#{position}", item, stamp))
    totals = counts or {}
    finished_summary = " · ".join(
        f"{name} {totals.get(name, 0)}"
        for name in ("pass", "partial", "fail", "timeout")
    )
    lines.extend(["", f"历史累计（已完成）：{finished_summary}"])
    return "\n".join(lines)


def _status_row(
    position: str, item: dict[str, Any], stamp: str
) -> str:
    branch = str(item.get("branch") or "unknown")
    sha = str(item.get("sha") or "")
    short = sha[:8] if sha else "-"
    source = _task_source(item.get("delivery_id"))
    pipeline = str(item.get("pipeline") or "perf")
    baseline = str(item.get("baseline") or "davinci")
    return (
        f"| {position} | {pipeline} | {baseline} | `{branch}` / `{short}` | "
        f"{source} | {stamp} |"
    )


def build_help_markdown(default_baseline: str = "") -> str:
    """Render the supported-command list for the `help` command."""

    lines = [
        "auto_perf 机器人支持的功能：",
        "",
        (
            f"- 默认 baseline：`{default_baseline or '-'}`；"
            "`历史`/`最佳` 默认统计该 baseline，可在后面加 baseline 名查看其他"
            " baseline（如 `历史 davinci`）"
        ),
        "",
        "**手动指令**（群内 @机器人 后发送）：",
        (
            "- 完整分支名，或至少 7 位 commit ID 前缀：入队该提交的 "
            "PyCircuit C++ / Verilator 双后端吞吐矩阵测试"
        ),
        (
            "  - 可选指令动词前缀：`run` / `test` / `perf` / "
            "`测试` / `运行` / `执行`"
        ),
        (
            "- **手动指定参数**：在分支/commit 后面空格分隔写参数——"
            "`--xxx[=值]` 追加到 pycc 生成 C++ 的命令行；"
            "`NAME=值`（如 `PYC_THREADS=4`）作为构建/仿真运行时环境变量，"
            "不设白名单"
        ),
        "  - 示例：`@机器人 test ldz/exp/para-instances-pr --cpp-parallel-instances=4`",
        (
            "  - 带参数的测试会以 `分支 [参数]` 为独立标签记录，"
            "不覆盖该分支默认测试的基线"
        ),
        (
            "- `历史`（或 `history`）：最近最多 100 次已完成测试的平均 "
            "cycle/s 与 P/V（表格每页 10 条，更早记录在表尾注明），不入队"
        ),
        (
            "- `最佳`（或 `best`）：从 GitHub 拉取全部分支，按各分支当前 "
            "head 最新一次已完成测试的 P/V 从大到小列表，未测过的分支排在"
            "表尾，不入队"
        ),
        (
            "- `状态`（或 `status`）：当前测试排队情况——进行中与排队的"
            "每个任务，来源分飞书指令 / GitHub 轮询 / 本地 API 三类，不入队"
        ),
        "- `help`（或 `帮助`）：显示本帮助",
        "",
        "**三条流水线**：",
        (
            "- 性能主线（所有分支，双后端吞吐矩阵）；"
            "多线程（不同 --cpp-parallel-instances 池宽档位）；"
            "后端综合（Yosys 资源统计 + 可选 Nangate45 面积 + Vivado PPA）"
        ),
        (
            "- 多线程与后端综合由前端「流水线」页的正则白名单控制；"
            "自动轮询与手动指令都按白名单，未命中不跑"
        ),
        (
            "- 多线程与后端综合只对 trace-matrix baseline（davinci）生效；"
            "program baseline（rocket）只跑性能主线"
        ),
        (
            "- Local API 的 `pipelines` 字段可显式选择/强制流水线"
            "（`auto` 或 `[\"perf\",\"mt\",\"backend\"]` 子集）"
        ),
        "",
        "**自动行为**：",
        (
            "- 每 30 秒轮询 `CISArch/pycircuit` 全部远端分支，发现新增"
            "分支或 SHA 变化自动入队测试（分支删除不触发）"
        ),
        (
            "- 命中白名单的分支会并行执行多线程/后端综合，"
            "各自单独发送结果卡片"
        ),
        "",
        (
            "测试结果以卡片发送到本群；失败或超时同样有卡片，"
            "完整日志见卡片中的本地路径。"
        ),
    ]
    return "\n".join(lines)


def build_card(
    result: dict[str, Any], baseline: dict[str, Any] | None
) -> dict[str, Any]:
    """Render a compact, non-paginated backend comparison card."""

    del baseline  # Retained in the interface for stored-result compatibility.
    status = str(result.get("status") or "fail")
    template = {
        "pass": "green",
        "partial": "orange",
        "timeout": "orange",
        "fail": "red",
    }.get(status, "grey")
    labels = {
        "pass": "通过",
        "partial": "部分失败",
        "timeout": "超时",
        "fail": "失败",
    }
    branch = str(result.get("branch") or "unknown")
    sha = str(result.get("sha") or "")
    link = str(result.get("commit_url") or "")
    commit = f"[`{sha[:8]}`]({link})" if link else f"`{sha[:8]}`"
    rows = _trace_rows(result.get("rows"))
    passed = sum(1 for item in rows if _alignment(item) == "MATCH")
    timed_out = sum(1 for item in rows if _alignment(item) == "TIMEOUT")
    failed = len(rows) - passed - timed_out
    lines = [
        f"**状态：** {labels.get(status, status)}",
        f"**Baseline：** {result.get('baseline') or '-'}",
        f"**分支 / 提交：** `{branch}` / {commit}",
        f"**作者：** {result.get('author') or 'unknown'}",
        (
            f"**耗时：** 编译 {result.get('compile_seconds') or '-'}s，"
            f"矩阵 {result.get('matrix_seconds') or '-'}s，"
            f"总计 {result.get('total_seconds') or '-'}s"
        ),
        f"**结果：** pass {passed}，fail {failed}，timeout {timed_out}",
    ]
    error = str(result.get("error") or "")
    if error:
        lines.append(f"**错误：** {redact(error)}")
    if result.get("local_log_dir"):
        lines.append(
            f"**本地日志：** `{redact(str(result['local_log_dir']))}`"
        )
    if result.get("logging_error"):
        lines.append(f"**日志保存异常：** {redact(str(result['logging_error']))}")
    if rows:
        table_lines = [
            (
                "| 用例 / trace | 功能 | PyCircuit cycle/s | "
                "Verilator cycle/s | P/V ratio |"
            ),
            "| --- | --- | ---: | ---: | ---: |",
            _average_table_row(rows),
        ]
        for item in rows:
            trace_name = str(item.get("trace_name") or "-")
            alignment = _alignment(item)
            if alignment == "TIMEOUT":
                pycircuit_rate = "-"
                verilator_rate = "-"
            else:
                pycircuit_rate = (
                    "FAIL"
                    if item.get("error")
                    else _format_rate(item.get("cycles_per_s"))
                )
                if item.get("verilator_error"):
                    verilator_rate = "FAIL"
                else:
                    verilator_rate = _format_rate(
                        item.get("verilator_cycles_per_s")
                    )
            ratio = _format_ratio(item.get("pycircuit_to_verilator_ratio"))
            table_lines.append(
                f"| {trace_name} | {alignment} | {pycircuit_rate} | "
                f"{verilator_rate} | {ratio} |"
            )
        lines.extend(["", *table_lines])
        if result.get("adapter") == "pycircuit":
            lines.extend(
                ["", "MATCH = 双后端 cycles 一致（program baseline）。"]
            )

        failed_details: list[tuple[str, str]] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            variant = str(item.get("variant") or "unknown")
            if item.get("error"):
                failed_details.append(
                    (
                        f"{variant} (PyCircuit)",
                        str(item.get("error_detail") or item["error"]),
                    )
                )
            if item.get("verilator_error"):
                failed_details.append(
                    (
                        f"{variant} (Verilator)",
                        str(
                            item.get("verilator_error_detail")
                            or item["verilator_error"]
                        ),
                    )
                )
        if failed_details:
            lines.extend(["", "**失败详情**"])
            per_error_limit = max(300, 9000 // len(failed_details))
            for label, detail in failed_details:
                detail = redact(detail).replace("```", "'''")
                if len(detail) > per_error_limit:
                    detail = detail[:per_error_limit] + "\n...[truncated]"
                lines.extend([f"**{label}**", f"```\n{detail}\n```"])
    if not rows and result.get("log_tail"):
        detail = redact(str(result["log_tail"])).replace("```", "'''")
        lines.extend(["", "**错误日志**", f"```\n{detail[:3000]}\n```"])
    return {
        "msg_type": "interactive",
        "card": {
            "schema": "2.0",
            "config": {"update_multi": True},
            "header": {
                "template": template,
                "title": {
                    "tag": "plain_text",
                    "content": f"pycircuit 性能测试：{branch} {sha[:8]}",
                },
                "padding": "12px 12px 12px 12px",
            },
            "body": {
                "direction": "vertical",
                "padding": "12px 12px 12px 12px",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "\n".join(lines),
                        "text_align": "left",
                        "margin": "0px 0px 0px 0px",
                    }
                ],
            },
        },
    }


def _pipeline_card_shell(
    title: str, template: str, lines: list[str]
) -> dict[str, Any]:
    return {
        "msg_type": "interactive",
        "card": {
            "schema": "2.0",
            "config": {"update_multi": True},
            "header": {
                "template": template,
                "title": {"tag": "plain_text", "content": title},
                "padding": "12px 12px 12px 12px",
            },
            "body": {
                "direction": "vertical",
                "padding": "12px 12px 12px 12px",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "\n".join(lines),
                        "text_align": "left",
                        "margin": "0px 0px 0px 0px",
                    }
                ],
            },
        },
    }


def _pipeline_style(status: str) -> tuple[str, str]:
    template = {
        "pass": "green",
        "partial": "orange",
        "timeout": "orange",
        "fail": "red",
    }.get(status, "grey")
    label = {
        "pass": "通过",
        "partial": "部分失败",
        "timeout": "超时",
        "fail": "失败",
    }.get(status, status)
    return template, label


def build_mt_card(result: dict[str, Any]) -> dict[str, Any]:
    """Render the multi-thread throughput card (one row per trace)."""

    status = str(result.get("status") or "fail")
    template, label = _pipeline_style(status)
    branch = str(result.get("branch") or "unknown")
    sha = str(result.get("sha") or "")
    link = str(result.get("commit_url") or "")
    commit = f"[`{sha[:8]}`]({link})" if link else f"`{sha[:8]}`"
    mt = result.get("mt") if isinstance(result.get("mt"), dict) else {}
    threads = [
        int(value) for value in (mt.get("threads") or result.get("threads") or [])
    ]
    runs = mt.get("runs") if isinstance(mt.get("runs"), list) else []
    by_tier: dict[int, dict[str, dict[str, Any]]] = {}
    for run in runs:
        if not isinstance(run, dict):
            continue
        tier = int(run.get("threads") or 0)
        by_tier[tier] = {
            str(row.get("trace_name")): row
            for row in _trace_rows(run.get("rows"))
        }
    lines = [
        f"**状态：** {label}",
        f"**分支 / 提交：** `{branch}` / {commit}",
        f"**作者：** {result.get('author') or 'unknown'}",
        (
            f"**耗时：** 编译 {result.get('compile_seconds') or '-'}s，"
            f"矩阵 {result.get('matrix_seconds') or '-'}s，"
            f"总计 {result.get('total_seconds') or '-'}s"
        ),
    ]
    if mt.get("best_threads") is not None:
        speedup = _format_ratio(mt.get("best_speedup"))
        best = mt.get("best_threads")
        best_label = "auto（每核一 worker）" if best == 0 else f"{best}"
        lines.append(
            f"**最佳档位：** 池宽 {best_label}，"
            f"几何平均加速 {speedup}（相对池宽 "
            f"{mt.get('baseline_threads', 1)} 基线）"
        )
    error = str(result.get("error") or "")
    if error:
        lines.append(f"**错误：** {redact(error)}")
    if result.get("local_log_dir"):
        lines.append(f"**本地日志：** `{redact(str(result['local_log_dir']))}`")
    baseline_rows = _trace_rows(result.get("rows"))
    if threads:
        header = ["trace"] + [
            ("auto" if tier == 0 else str(tier)) for tier in threads
        ]
        header.append("最佳加速")
        table = [
            "| " + " | ".join(header) + " |",
            "| --- | " + " | ".join("---:" for _ in threads) + " | ---: |",
        ]
        for base in baseline_rows:
            name = str(base.get("trace_name") or "-")
            cells: list[str] = []
            best_speed: float | None = None
            for tier in threads:
                row = by_tier.get(tier, {}).get(
                    name, base if tier == threads[0] else {}
                )
                rate = row.get("cycles_per_s")
                if row.get("error"):
                    cells.append("FAIL")
                elif rate:
                    cells.append(_format_rate(rate))
                else:
                    cells.append("-")
                speed = _number(row.get("speedup"))
                if speed is not None and (
                    best_speed is None or speed > best_speed
                ):
                    best_speed = speed
            table.append(
                f"| {name} | " + " | ".join(cells) + " | "
                f"{_format_ratio(best_speed)} |"
            )
        lines.extend(["", *table])
    details: list[tuple[str, str]] = []
    for run in runs:
        for row in _trace_rows(run.get("rows")):
            if row.get("error"):
                details.append(
                    (
                        (
                            f"{row.get('trace_name')} @ "
                            + (
                                "auto"
                                if run.get("threads") == 0
                                else f"{run.get('threads')}"
                            )
                        ),
                        str(row.get("error_detail") or row["error"]),
                    )
                )
    if details:
        lines.extend(["", "**失败详情**"])
        limit = max(300, 6000 // len(details))
        for name, detail in details:
            text = redact(detail).replace("```", "'''")
            lines.extend([f"**{name}**", f"```\n{text[:limit]}\n```"])
    return _pipeline_card_shell(
        f"pycircuit 多线程性能：{branch} {sha[:8]}", template, lines
    )


def build_backend_card(result: dict[str, Any]) -> dict[str, Any]:
    """Render the Yosys + Vivado synthesis card."""

    status = str(result.get("status") or "fail")
    template, label = _pipeline_style(status)
    branch = str(result.get("branch") or "unknown")
    sha = str(result.get("sha") or "")
    link = str(result.get("commit_url") or "")
    commit = f"[`{sha[:8]}`]({link})" if link else f"`{sha[:8]}`"
    backend = result.get("backend") if isinstance(result.get("backend"), dict) else {}
    yosys = backend.get("yosys") if isinstance(backend.get("yosys"), dict) else {}
    vivado = backend.get("vivado") if isinstance(backend.get("vivado"), dict) else {}
    versions = (
        backend.get("tool_versions")
        if isinstance(backend.get("tool_versions"), dict)
        else {}
    )
    lines = [
        f"**状态：** {label}",
        f"**分支 / 提交：** `{branch}` / {commit}",
        f"**作者：** {result.get('author') or 'unknown'}",
        (
            f"**器件 / 时钟：** `{backend.get('part') or '-'}` / "
            f"{backend.get('clock_ns') or '-'} ns"
        ),
        "**口径：** Yosys 通用资源统计（Vivado 暂不启用）",
        (
            f"**工具：** Yosys `{versions.get('yosys') or '-'}`"
            + (
                f"，Vivado `{versions.get('vivado')}`"
                if versions.get("vivado")
                else ""
            )
        ),
        (
            f"**耗时：** 编译 {result.get('compile_seconds') or '-'}s，"
            f"综合 {result.get('matrix_seconds') or '-'}s，"
            f"总计 {result.get('total_seconds') or '-'}s"
        ),
    ]
    stage = str(result.get("stage") or "")
    error = str(result.get("error") or "")
    if stage == "tool-unavailable":
        lines.append("**工具不可用：** Vivado license 未就绪或版本不匹配")
    if error:
        lines.append(f"**错误：** {redact(error)}")
    stat = yosys.get("stat") if isinstance(yosys.get("stat"), dict) else {}
    if yosys.get("status") == "disabled":
        lines.extend(["", "**Yosys：** 已关闭（未做资源统计）"])
    elif yosys:
        lines.extend(
            [
                "",
                (
                    f"**Yosys（{yosys.get('status') or '-'}，"
                    f"{yosys.get('seconds') or '-'}s）**"
                ),
                (
                    f"cells {_format_count(stat.get('num_cells'))} · "
                    f"DFF {_format_count(stat.get('dff'))} · "
                    f"memories {_format_count(stat.get('memories'))} · "
                    f"wire bits {_format_count(stat.get('num_wire_bits'))}"
                ),
            ]
        )
        area = yosys.get("area") if isinstance(yosys.get("area"), dict) else None
        if area and area.get("status") not in (None, "disabled"):
            lines.append(
                f"Nangate45 面积 {_format_rate(area.get('chip_area'))} um² · "
                f"cells {_format_count(area.get('cells'))} "
                f"（{area.get('status')}）"
            )
        cells_by_type = (
            stat.get("cells_by_type")
            if isinstance(stat.get("cells_by_type"), dict)
            else {}
        )
        if cells_by_type:
            top = list(cells_by_type.items())[:6]
            lines.append(
                "Top cells: "
                + " · ".join(f"`{name}` {count}" for name, count in top)
            )
        if yosys.get("error"):
            lines.append(f"Yosys 错误：{redact(str(yosys.get('error')))}")
    if vivado:
        utilization = (
            vivado.get("utilization")
            if isinstance(vivado.get("utilization"), dict)
            else {}
        )
        timing = (
            vivado.get("timing")
            if isinstance(vivado.get("timing"), dict)
            else {}
        )
        lines.extend(
            [
                "",
                (
                    f"**Vivado（{vivado.get('status') or '-'}，"
                    f"{vivado.get('seconds') or '-'}s）**"
                ),
                (
                    f"LUT {_format_count(utilization.get('lut'))}"
                    f"{_percent(utilization.get('lut_pct'))} · "
                    f"FF {_format_count(utilization.get('ff'))}"
                    f"{_percent(utilization.get('ff_pct'))} · "
                    f"BRAM {_format_count(utilization.get('bram'))} · "
                    f"DSP {_format_count(utilization.get('dsp'))}"
                ),
                (
                    f"WNS {_format_ns(timing.get('wns_ns'))} · "
                    f"TNS {_format_ns(timing.get('tns_ns'))} · "
                    f"WHS {_format_ns(timing.get('whs_ns'))}"
                ),
            ]
        )
        if vivado.get("error"):
            lines.append(f"Vivado 错误：{redact(str(vivado.get('error')))}")
    if result.get("local_log_dir"):
        lines.append(f"**本地日志：** `{redact(str(result['local_log_dir']))}`")
    return _pipeline_card_shell(
        f"pycircuit 后端综合：{branch} {sha[:8]}", template, lines
    )


def _format_count(value: object) -> str:
    number = _number(value)
    return f"{int(number):,}" if number is not None else "-"


def _percent(value: object) -> str:
    number = _number(value)
    return f" ({number:.2f}%)" if number is not None else ""


def _format_ns(value: object) -> str:
    number = _number(value)
    return f"{number:.3f} ns" if number is not None else "-"


def build_area_card(result: dict[str, Any]) -> dict[str, Any]:
    """Render a standalone area-synthesis result card.

    Sent separately, after the performance card, once Yosys finishes.
    """

    status = str(result.get("status") or "fail")
    template = {"pass": "green", "timeout": "orange", "fail": "red"}.get(
        status, "grey"
    )
    labels = {"pass": "通过", "timeout": "超时", "fail": "失败"}
    branch = str(result.get("branch") or "unknown")
    sha = str(result.get("sha") or "")
    link = str(result.get("commit_url") or "")
    commit = f"[`{sha[:8]}`]({link})" if link else f"`{sha[:8]}`"
    lines = [
        f"**状态：** {labels.get(status, status)}",
        f"**分支 / 提交：** `{branch}` / {commit}",
        f"**作者：** {result.get('author') or 'unknown'}",
        "**综合：** Yosys/ABC → Nangate45（研究用，不可流片）",
        f"**top：** `{result.get('top') or '-'}`",
    ]
    if status == "pass":
        lines.append(
            f"**芯片面积：** {_format_rate(result.get('chip_area'))} um²"
        )
        lines.append(f"**单元数量：** {result.get('cells') or '-'}")
    else:
        lines.append("**芯片面积：** -")
    lines.append(f"**耗时：** {result.get('total_seconds') or '-'}s")
    error = str(result.get("error") or "")
    if error:
        lines.append(f"**错误：** {redact(error)}")
    if result.get("log_dir"):
        lines.append(f"**本地日志：** `{redact(str(result['log_dir']))}`")
    return {
        "msg_type": "interactive",
        "card": {
            "schema": "2.0",
            "config": {"update_multi": True},
            "header": {
                "template": template,
                "title": {
                    "tag": "plain_text",
                    "content": f"pycircuit 面积测试：{branch} {sha[:8]}",
                },
                "padding": "12px 12px 12px 12px",
            },
            "body": {
                "direction": "vertical",
                "padding": "12px 12px 12px 12px",
                "elements": [
                    {
                        "tag": "markdown",
                        "content": "\n".join(lines),
                        "text_align": "left",
                        "margin": "0px 0px 0px 0px",
                    }
                ],
            },
        },
    }


def _post_json(
    url: str,
    payload: dict[str, Any],
    *,
    timeout_s: int,
    token: str = "",
) -> dict[str, Any]:
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib_request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib_request.urlopen(request, timeout=timeout_s) as response:
        body = response.read().decode("utf-8", errors="replace")
    parsed = json.loads(body)
    return parsed if isinstance(parsed, dict) else {}


def _tenant_token(app_id: str, app_secret: str, timeout_s: int) -> str:
    with _TOKEN_LOCK:
        cached = _TOKEN_CACHE.get(app_id)
        if cached is not None and cached[1] > time.monotonic() + 60:
            return cached[0]
        response = _post_json(
            "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
            {"app_id": app_id, "app_secret": app_secret},
            timeout_s=timeout_s,
        )
        if response.get("code") not in {0, "0", None}:
            raise RuntimeError(f"Feishu token API code {response.get('code')}")
        token = str(response.get("tenant_access_token") or "")
        if not token:
            raise RuntimeError("Feishu token response is missing tenant_access_token")
        expires = max(120, int(response.get("expire") or 7200))
        _TOKEN_CACHE[app_id] = (token, time.monotonic() + expires)
        return token


def send_card_message(
    app_id: str,
    app_secret: str,
    chat_id: str,
    message: dict[str, Any],
    *,
    reply_to: str = "",
    attempts: int = 3,
    timeout_s: int = 15,
) -> tuple[str, str]:
    """Send one message, or reply into a message thread/topic.

    When reply_to carries a message id, the message is posted via the
    reply API so it lands inside that thread. Returns (error,
    message_id); message_id is empty on failure.
    """

    msg_type = str(message.get("msg_type") or "")
    content_value = message.get("card") if msg_type == "interactive" else message.get("content")
    if not msg_type or not isinstance(content_value, dict):
        return "invalid Feishu message payload", ""
    payload = {
        "msg_type": msg_type,
        "content": json.dumps(content_value, ensure_ascii=False),
    }
    if reply_to:
        url = (
            "https://open.feishu.cn/open-apis/im/v1/messages/"
            f"{reply_to}/reply"
        )
    else:
        url = (
            "https://open.feishu.cn/open-apis/im/v1/messages"
            "?receive_id_type=chat_id"
        )
        payload["receive_id"] = chat_id
    last_error = ""
    message_id = ""
    for attempt in range(attempts):
        try:
            token = _tenant_token(app_id, app_secret, timeout_s)
            response = _post_json(
                url,
                payload,
                timeout_s=timeout_s,
                token=token,
            )
            code = response.get("code", 0)
            if code in {0, "0", None}:
                data = response.get("data")
                if isinstance(data, dict):
                    message_id = str(data.get("message_id") or "")
                return "", message_id
            last_error = f"Feishu API code {code}"
        except (OSError, ValueError, RuntimeError, urllib_error.URLError) as exc:
            last_error = f"Feishu request failed: {type(exc).__name__}"
        if attempt + 1 < attempts:
            time.sleep(2**attempt)
    return redact(last_error), message_id


def send_app_message(
    app_id: str,
    app_secret: str,
    chat_id: str,
    message: dict[str, Any],
    *,
    attempts: int = 3,
    timeout_s: int = 15,
) -> str:
    """Send one message to a chat as the enterprise application bot."""

    error, _ = send_card_message(
        app_id,
        app_secret,
        chat_id,
        message,
        attempts=attempts,
        timeout_s=timeout_s,
    )
    return error
