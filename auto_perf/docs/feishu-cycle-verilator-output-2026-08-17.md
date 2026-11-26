# 飞书 Cycle/Verilator 对比输出需求分析与实施规划

## 背景与目标

当前飞书 Card 2.0 使用 Markdown 表格展示 11 个 variant、6 列数据。飞书客户端会把
较大的 Markdown 表格转换为可翻页表格，当前需要手动切换两页。用户要求取消这种
分页体验，删掉 PyCircuit 的 inst/s、wall(s) 和历史 Δinst/s，只保留 PyCircuit
cycle/s；同时为 behavioral 以外每项增加 Verilator inst/s，以及
`Verilator inst/s ÷ PyCircuit cycle/s` 的倍数，显示为两位小数的 `1.10x`。

all-modular 需要从末行移动到第二行，紧跟 behavioral。

## 项目现状与执行流程定位

runner 当前只执行一次 `throughput_backend_matrix.py`，默认后端为 pycircuit，取得
11 行结果后直接交给飞书。DavinciOO 矩阵脚本已有 `--backend verilator` 和
`--variants` 参数，因此无需修改 DavinciOO：auto_perf 可以再执行一次 Verilator
矩阵，并按 variant 合并结果。

飞书当前正文只有一个 Card 2.0 markdown 元素，其中的标准 Markdown 表格会被客户端
识别为表格组件并分页。该行为不是 auto_perf 主动设置的 page size，无法在现有
markdown 表格语法上可靠关闭。

## 相关现有实现说明

- `runner._MATRIX_VARIANTS`：定义 auto_perf 选择的 11 项，但 DavinciOO 脚本按自身
  内建顺序输出，all-modular 仍位于末尾。
- `runner.run_task()`：执行一次矩阵、读取 `throughput_results.json`、解析失败详情。
- `throughput_backend_matrix.py`：同一个命令可通过 `--backend pycircuit/verilator`
  切换后端，并为每个结果提供 inst/s 和 cycles/s。
- `feishu.build_card()`：输出 variant、status、inst/s、cycles/s、wall(s) 和
  Δinst/s 的 Markdown 表格。
- Store 的 baseline 仅为旧 Δinst/s 服务；继续保留历史数据不会影响新格式。

## 需求与验收标准

1. 飞书结果不使用会分页的 Markdown 表格组件，11 项在同一段内容中连续显示。
2. 每行只显示 variant、PyCircuit cycle/s、Verilator inst/s 和倍率。
3. 删除 PyCircuit inst/s、wall(s) 和 Δinst/s。
4. 顺序固定为 behavioral、all-modular、9 个单模块。
5. behavioral 不运行 Verilator，对应 Verilator 和倍率显示 `-`。
6. 其余 10 项执行 Verilator；倍率严格为
   `verilator_inst_per_s / pycircuit_cycles_per_s`，使用 `f"{ratio:.2f}x"`。
7. PyCircuit 或 Verilator 某项失败时保留另一侧可用指标，失败侧显示 `FAIL`，倍率
   显示 `-`，任务状态为 partial，并附对应后端的错误详情。
8. 两次矩阵的完整输出分别写入本地 `execution.log`，`result.json` 保存合并指标。
9. 继续排除 davinci-top。

## 方案设计

### 模块边界、输入与输出

runner 使用同一 PyCircuit clone 和同一 trace 依次执行：

1. PyCircuit 矩阵：11 项，包含 behavioral。
2. Verilator 矩阵：10 项，排除 behavioral，使用独立构建目录和
   `--backend verilator`。

新增私有合并函数，以 variant 为键组合两侧结果，并按固定展示顺序返回。合并行保留
现有 PyCircuit 字段，新增 `verilator_inst_per_s`、`verilator_error`、
`verilator_error_detail` 和 `verilator_to_pycircuit_ratio`。

### 上下游关系与数据/控制流

runner 先取得 PyCircuit rows，再取得 Verilator rows，分别提取错误详情后合并。
worker、SQLite 和飞书仍接收一个 result。飞书直接读取合并字段，不自行计算或重排，
避免显示逻辑与持久结果不一致。

### 文件和接口改动清单

- `src/auto_perf/runner.py`：双矩阵命令、独立目录/日志、结果合并、固定顺序和失败判定。
- `src/auto_perf/feishu.py`：移除 baseline delta 表格，改为不会触发表格分页的紧凑
  等宽代码块；展示 cycle/s、Verilator inst/s 和两位小数倍率。
- `tests/test_auto_perf.py`：验证双命令、后端和 variant 参数、顺序、倍率、失败合并、
  列删除及无 Markdown 表格语法。
- `README.md` 与监控设计文档：更新测试流程、指标和预计耗时。

### 边界条件、错误处理与兼容性

- 为可靠避免客户端表格分页，正文使用 fenced code block 形式的紧凑四列等宽文本，
  不输出 Markdown `| --- |` 表格分隔行。飞书不会把它识别成分页表格。
- Verilator 矩阵使用独立 `matrix-verilator/` 目录，避免覆盖 PyCircuit 结果和构建。
- 两次矩阵共享 `matrix_timeout_s` 作为各自单次超时，因此任务最坏矩阵耗时可接近原来
  的两倍；`matrix_seconds` 记录两次总耗时。
- Verilator 整体无结果时，为 10 个非 behavioral 行写入统一 verifier 错误，保留
  PyCircuit 指标并标记 partial。
- baseline 参数和数据库内容暂不删除，以保持接口与历史任务兼容；飞书不再读取它。
- 比率按用户明确公式计算，尽管分子 inst/s 与分母 cycle/s 不是同一物理单位。
- 旧 result.json 不含 Verilator 字段，重新渲染时对应列显示 `-`，不会崩溃。

## 与既有文档和约束的一致性检查

已检查 runner、Feishu 卡片、Store baseline、现有测试、DavinciOO 矩阵参数、移除
davinci-top 规划和本地日志规划。方案复用已有 Verilator 后端，不修改
DavinciOO_unify；保持 11 个 PyCircuit 项及 10 个 Verilator 对照项。双矩阵会增加
运行时间，但这是新增测量的必要成本。

## 测试与验证计划

1. mock runner 验证执行两次矩阵，后端分别为默认 PyCircuit 和 Verilator。
2. 验证 PyCircuit 参数含 11 项，Verilator 参数含 10 项且无 behavioral/
   davinci-top。
3. 合并测试验证 behavioral 第一、all-modular 第二，以及倍率例如
   `55 / 50 = 1.10`。
4. 验证任一后端失败时另一侧指标保留、任务为 partial、错误详情不串项。
5. 卡片测试确认不存在 inst/s（PyCircuit 列）、wall(s)、Δ inst/s 和 Markdown
   表格分隔行；存在 `pyc cycle/s`、`verilator inst/s` 和 `1.10x`。
6. 执行 `PYTHONPATH=src python -m unittest discover -s tests -v`、
   `python -m compileall -q main.py src tests` 和 `python main.py --check-config`。
7. 真实运行一个分支并发送飞书，确认只有一段连续结果、无需翻页；该项需要用户在
   实施后指定分支，避免未经请求重复发送消息和消耗双矩阵构建时间。

## 实施步骤

1. 增加双后端矩阵执行和合并函数。
2. 调整失败语义、持久结果和本地日志。
3. 重写飞书紧凑输出并固定顺序。
4. 补充测试、更新文档并完成静态/单元验证。

## 待确认事项

无。按用户明确公式计算倍率；为保证不分页，将视觉表格改为等宽代码块，而不是飞书
可分页的 Markdown 表格组件。

## 实施与验证结果

用户已批准方案。runner 现依次执行 PyCircuit 11 项矩阵和 Verilator 10 项对照矩阵，
按 variant 合并并固定为 behavioral、all-modular、9 个单模块的顺序。飞书正文改为
四列等宽代码块，不再产生可分页 Markdown 表格。

- PyCircuit 输出列只保留 cycle/s。
- 非 behavioral 行包含 Verilator inst/s 和两位小数倍率。
- 后端失败分别保存 `error_detail` / `verilator_error_detail`，另一侧有效指标保留。
- `PYTHONPATH=src python -m unittest discover -s tests -v`：25 项全部通过。
- `python -m compileall -q main.py src tests`：通过。
- `python main.py --check-config`：通过。
- 未主动执行真实双矩阵或发送飞书；按计划等待用户指定验证分支。
