# 飞书「历史」指令需求分析与实施规划

## 背景与目标

AutoPerf 现在每次测试结束后会向飞书发一张结果卡：上面是状态、分支、耗时，
下面是按 trace 展开的表。表头固定为

`trace_name | 功能 | PyCircuit cycle/s | Verilator cycle/s | P/V ratio`

第一行是本次全部有效 trace 的平均值。群里要对比最近几次提交时，只能翻旧卡，
无法一眼看到最近若干次的平均吞吐。

本次增加群指令：`@机器人 历史`。机器人立刻回复最近最多 10 次已完成测试的
汇总表，每行一次测试，列为分支/提交、测试时间，以及现有结果表的后三列平均
值（PyCircuit cycle/s、Verilator cycle/s、P/V ratio）。不启动新的编译或矩阵。

## 项目现状与执行流程定位

AutoPerf 是独立进程。飞书群 `@` 走 WebSocket 长连接，不经过 GitHub 轮询。

当前指令路径：

1. `command_bot.FeishuCommandBot` 收到群消息，取出去掉 @ 后的正文。
2. `commands.CommandProcessor.process()` 调用 `normalize_command()`：去掉
   mention，再去掉可选动词 `run/test/perf/测试/运行/执行`。
3. 剩余文本当作分支名或至少 7 位 commit 前缀，经 `resolve_target()` 解析。
4. `store.enqueue()` 写入 SQLite `tasks`，worker 编译并跑矩阵。
5. `worker` 完成后调用 `feishu.build_card()` 发互动卡片。

空指令（只 @ 机器人）会提示「请发送完整分支名或至少 7 位 commit ID」，并列出
当前远端分支。现在没有只读查询指令；`历史` 会被当成分支名去 GitHub 解析，
必然失败。

结果已经落在 SQLite `tasks`：`status` 为 `pass` / `partial` / `fail` / `timeout` 的行带
`finished_at` 和 `result_json`。`result_json` 里有 `branch`、`sha`、`rows`。
`rows` 每条含 `cycles_per_s`、`verilator_cycles_per_s`、
`pycircuit_to_verilator_ratio`，以及失败时的 `error` / `verilator_error`。
`feishu._average_table_row()` 已经按这些字段算过一次测试的三列均值。

## 相关现有实现说明

| 模块 | 路径 | 现状 |
|------|------|------|
| 指令入口 | `src/auto_perf/command_bot.py` | 群消息一律交给 `CommandProcessor`，回复一段 Markdown |
| 指令解析与入队 | `src/auto_perf/commands.py` | 只认识「跑某分支/commit」；不认识只读命令 |
| 任务存储 | `src/auto_perf/store.py` | `tasks` 保留全部终态结果；没有按时间取最近 N 条的接口 |
| 结果卡 | `src/auto_perf/feishu.py` | `build_card()` 渲染单次测试；`_average_table_row()` 算后三列均值 |
| 轮询入队 | `src/auto_perf/poller.py` / `worker.py` | 不参与「历史」查询 |
| 说明 | `README.md` | 只写了 `@机器人 分支名` / `@机器人 测试 <sha>` |

`baselines` 表只存各分支最近一次全通过结果，不能代表「最近十次测试」，不能用。

## 需求与验收标准

1. 群内 `@机器人 历史`（可带前面的 `测试/运行/perf` 等现有动词）立刻回复汇总
   表，不入队、不编译、不跑矩阵。
2. 数据来自本机 SQLite 中已完成任务（`pass` / `partial` / `fail` / `timeout`），按
   `finished_at` 从新到旧，最多 10 条；不足 10 条则有几条列几条。
3. 表格列固定为：
   - 分支 / 提交：`branch` 与短 SHA（8 位），例如 `` `lys` / `8cedd23` ``
   - 测试时间：该任务 `finished_at`，显示为东八区 `MM-DD HH:MM`（不含年份）
   - PyCircuit cycle/s：该次全部有效 trace 的 `cycles_per_s` 算术平均
   - Verilator cycle/s：该次全部有效 trace 的 `verilator_cycles_per_s` 算术平均
   - P/V ratio：该次全部有效 `pycircuit_to_verilator_ratio` 算术平均
4. 后三列的平均规则与现有结果卡第一行「平均」完全一致：有 `error` 的行不进
   PyCircuit 均值，有 `verilator_error` 的行不进 Verilator 均值；没有数值则
   显示 `-`。失败任务仍占一行。
5. 没有任何已完成任务时，回复「暂无已完成的测试记录」，不报错、不入队。
6. 空 @ 的帮助文案补上一句：也可发送 `历史` 查看最近测试平均。
7. 英文 `history` 视为同一指令，避免大小写差异。
8. 不改 runner、poller、矩阵脚本，不改既有结果卡列定义。

## 方案设计

### 模块边界、输入与输出

`历史` 是只读查询，停在 `CommandProcessor`，不进入 worker。

输入：去掉 mention 和可选动词后的正文。若规范化结果（忽略大小写）是 `历史`
或 `history`，走查询；否则仍按现有分支/commit 解析。

输出：一段 Markdown，含一行说明和一张表。说明写「最近 N 次已完成测试平均」。
表头：

```text
| 分支 / 提交 | 测试时间 | PyCircuit cycle/s | Verilator cycle/s | P/V ratio |
```

数字格式复用 `feishu._format_rate` / `_format_ratio`。

### 上下游关系与数据/控制流

```text
群 @机器人 历史
  → CommandProcessor 识别只读命令
  → Store.recent_finished(limit=10)
       SELECT ... FROM tasks
       WHERE status IN ('pass','partial','fail','timeout')
       ORDER BY finished_at DESC, id DESC
       LIMIT 10
  → 对每条 result_json.rows 调用现有平均函数
  → Markdown 表回复本群（reply_to 原消息）
```

轮询自动入队的任务和手动 `@` 入队的任务都算「测试」，只要已经 `finish()`。
`pending` / `running` 不出现。不读 `baselines`。

`finished_at` 存的是 UTC ISO 时间。展示时转 `Asia/Shanghai`，格式
`MM-DD HH:MM`（用户确认去掉年份）。缺 `finished_at` 时退回 `started_at` 或 `-`。

### 文件和接口改动清单

| 文件 | 改动 |
|------|------|
| `src/auto_perf/store.py` | 新增 `recent_finished(limit=10)`，返回分支、SHA、完成时间、`result` 字典 |
| `src/auto_perf/feishu.py` | 把现有三列均值抽成可复用函数；新增 `build_history_markdown(...)` 生成表 |
| `src/auto_perf/commands.py` | `process()` 在解析分支前识别 `历史`/`history`；更新空指令帮助 |
| `README.md` | 补 `@机器人 历史` 示例 |
| `tests/test_auto_perf.py` | 覆盖识别、空库、不足 10 条、排序、失败行显示 `-`、不入队 |

不改 `command_bot.py` 的发送方式：历史结果仍走现有 `{"markdown": reply}`。
不新增配置项，条数固定 10。

### 边界条件、错误处理与兼容性

- `result_json` 损坏或没有 `rows`：该行后三列全部 `-`，仍显示分支和时间。
- 同一 SHA 测过多次：各占一行，不合并。
- 若将来真有名为 `历史` 的远端分支：本指令优先于分支解析。要用该分支测试，
  发送其 commit 前缀。当前仓库没有此分支。
- `历史 lys` 这类带参数的写法本期不支持，按未知分支处理（列出可选分支）。
- 查询不加锁升级；只读 `SELECT`，不与 worker 的 `finish()` 抢写。
- 不回溯改写旧 `result_json`。

## 与既有文档和约束的一致性检查

| 文档 | 结论 |
|------|------|
| `docs/pycircuit-perf-monitor-2026-08-14.md` | 一致：本指令只读已有任务结果，不改轮询/编译契约 |
| `docs/feishu-cycle-table-correction-2026-08-17.md` | 一致：后三列仍是 cycle/s 与 P/V，不用 inst/s |
| `docs/feishu-cycle-verilator-output-2026-08-17.md` | 一致：不恢复 Δinst/s |
| `docs/local-task-logs-2026-08-15.md` | 正交：历史读 SQLite，不读 `logs/` |
| `README.md` | 实施时补指令说明，无冲突 |

无必须先裁决的文档冲突。

## 测试与验证计划

在 `tests/test_auto_perf.py` 增加：

1. `normalize` 后 `历史` / `HISTORY` / `测试 历史` 都进入查询，不调用
   `list_remote_branches`，`enqueue` 次数为 0。
2. 库中 0 条终态任务 → 回复「暂无已完成的测试记录」。
3. 写入 12 条已完成任务（含 pass/fail、不同 `finished_at`）→ 只返回最新 10
   条，顺序从新到旧。
4. 某次 `rows` 的 cycle/s 为 10 和 30 → 历史表 PyCircuit 列为 20；Verilator
   一侧有 `verilator_error` 的行不进均值。
5. 空 @ 帮助文案包含「历史」。

验证命令（实施后）：

```bash
cd /home/lidongzhe/DavinciBaseLine/auto_perf
PYTHONPATH=src conda run -n llvm19 python -m unittest tests.test_auto_perf -v
```

不跑真实 GitHub/飞书/编译。上线后在群里 `@机器人 历史` 对照最近卡片的「平均」
行，确认后三列数字一致。

## 实施步骤

1. `Store.recent_finished(limit=10)`。
2. 抽出三列均值，实现 `build_history_markdown`。
3. `CommandProcessor` 识别指令并回复；更新空指令帮助和 README。
4. 补单元测试并跑现有 `tests/test_auto_perf.py`。
5. 把实测结果回写本文。

## 实施结果（2026-08-28）

已按批准方案落地，测试时间按用户要求去掉年份，格式为东八区 `MM-DD HH:MM`。

```bash
cd /home/lidongzhe/DavinciBaseLine/auto_perf
PYTHONPATH=src python -m unittest tests.test_auto_perf -v
```

结果：49 passed。未访问 GitHub/飞书，未跑真实编译。群内 `@机器人 历史` 需重启正在运行的 AutoPerf 进程后才会生效。

## 待确认事项

1. 「测试时间」按任务完成时刻展示，东八区、去掉年份（`MM-DD HH:MM`）。**已确认。**
2. 失败/部分失败/超时的任务也计入最近 10 次。**已确认（方案不变）。**
3. 条数固定 10，不支持 `历史 20`。**已确认（方案不变）。**
