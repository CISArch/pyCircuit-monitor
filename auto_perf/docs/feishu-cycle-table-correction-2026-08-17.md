# 飞书双后端 Cycle 表格修正需求分析与实施规划

## 背景与目标

上一版已实现 PyCircuit/Verilator 双矩阵，并把结果改为不分页的等宽代码块。用户现
明确修正要求：

1. 飞书恢复 Markdown 表格，接受客户端可能出现的分页。
2. Verilator 指标改为 cycle/s，不使用 inst/s。
3. 倍率改为 `PyCircuit cycle/s ÷ Verilator cycle/s`，保留两位小数。

behavioral 不运行 Verilator、all-modular 位于第二行、排除 davinci-top 等既有要求
保持不变。

## 项目现状与执行流程定位

runner 当前已经执行两次矩阵，并把 Verilator 的 `inst_per_s` 合并为
`verilator_inst_per_s`，按 `verilator_inst_per_s / pycircuit_cycles_per_s` 保存
倍率。飞书读取这些字段并输出 fenced code block。

DavinciOO 矩阵的每行同时提供 `cycles_per_s`，因此无需改变双矩阵执行，仅需修正合并
字段、公式和卡片展示。

## 相关现有实现说明

- `runner._merge_matrix_rows()`：合并双后端结果并计算倍率。
- `feishu.build_card()`：将合并结果渲染为等宽代码块。
- `tests/test_auto_perf.py`：当前锁定 Verilator inst/s、反向倍率及无表格分隔行。
- `docs/feishu-cycle-verilator-output-2026-08-17.md`：记录上一版需求和实施结果，
  本文作为后续用户修正，不改写历史决策。

## 需求与验收标准

1. 飞书正文恢复标准 Markdown 表格。
2. 表格列固定为 variant、PyCircuit cycle/s、Verilator cycle/s、倍率。
3. 不显示任一后端 inst/s、wall(s) 或历史 Δinst/s。
4. 倍率严格为 `pycircuit_cycles_per_s / verilator_cycles_per_s`，格式为两位小数
   `1.10x`。
5. behavioral 的 Verilator cycle/s 和倍率显示 `-`。
6. 顺序保持 behavioral、all-modular、9 个单模块。
7. 任一后端失败时失败侧显示 `FAIL`，另一侧保留可用 cycle/s，倍率显示 `-`。
8. 结果 JSON 字段使用 `verilator_cycles_per_s` 和
   `pycircuit_to_verilator_ratio`，避免名称与新语义不符。

## 方案设计

### 模块边界、输入与输出

双矩阵命令不变。runner 合并 Verilator 行时读取 `cycles_per_s`，计算
`pycircuit_cycles / verilator_cycles`，仅在两侧值都有效且 Verilator 分母非零时
写入倍率。

Feishu 将代码块替换为四列 Markdown 表格，按合并结果顺序逐行输出。

### 上下游关系与数据/控制流

DavinciOO 产生双后端 cycles/s，runner 合并、计算并持久化，飞书只格式化已计算字段。
这样本地 result.json 与群消息使用同一公式。

### 文件和接口改动清单

- `src/auto_perf/runner.py`：Verilator 字段和倍率公式修正。
- `src/auto_perf/feishu.py`：恢复四列 Markdown 表格并读取新字段。
- `tests/test_auto_perf.py`：更新双矩阵合并和卡片断言。
- `README.md`、监控设计文档：把 Verilator inst/s 改为 cycle/s，并说明倍率方向。

### 边界条件、错误处理与兼容性

- Verilator cycle/s 为 0、缺失或不可转为数字时不计算倍率，显示 `-`。
- 失败语义、错误详情、双矩阵日志和任务状态不变。
- 恢复 Markdown 表格后，飞书客户端可能重新分页；这是用户此次明确接受的表现。
- 上一版尚未真实运行，通常不存在新字段的生产结果；即使存在，旧结果缺少新字段时
  也只显示 `-`，不会崩溃。

## 与既有文档和约束的一致性检查

已检查上一版方案、runner、Feishu、测试和 README。本次仅修正展示载体、Verilator
指标和倍率方向，不改变双矩阵范围、顺序或后端失败语义。与移除 davinci-top 方案
一致。

## 测试与验证计划

1. 合并测试使用 PyCircuit cycle/s=55、Verilator cycle/s=50，确认倍率为 1.10。
2. 验证 result 行包含新字段，不再包含上一版 Verilator inst/s 字段。
3. 卡片确认包含 Markdown 表格分隔行及两个 cycle/s 列。
4. 卡片确认不含 inst/s、wall(s)、Δinst/s。
5. 验证 behavioral/all-modular 顺序、behavioral 对照列为 `-`。
6. 验证 Verilator 分母为 0 和后端失败时倍率为 `-`。
7. 运行完整单元测试、compileall 和配置检查。

## 实施步骤

1. 修正 runner 合并字段和倍率计算。
2. 恢复飞书四列表格。
3. 更新测试和文档，执行完整验证。

## 待确认事项

无。用户已明确接受恢复表格，并明确倍率方向为 PyCircuit cycle/s 除以 Verilator
cycle/s。

## 实施与验证结果

用户已批准修正。runner 现保存 `verilator_cycles_per_s`，并按
`pycircuit_cycles_per_s / verilator_cycles_per_s` 计算
`pycircuit_to_verilator_ratio`。飞书已恢复四列 Markdown 表格。

- 55 / 50 的测试结果格式化为 `1.10x`。
- Verilator cycle/s 为 0 时不生成倍率。
- 卡片不包含 inst/s、wall(s) 或 Δinst/s。
- `PYTHONPATH=src python -m unittest discover -s tests -v`：25 项全部通过。
- `python -m compileall -q main.py src tests`：通过。
- `python main.py --check-config`：通过。
