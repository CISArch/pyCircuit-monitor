# 自动性能监控移除 davinci-top 测试项需求分析与实施规划

## 背景与目标

当前自动性能任务调用 DavinciOO_unify 的吞吐矩阵时不指定 `--variants`，因此矩阵默认
执行 behavioral、9 个单模块、all-modular 和 davinci-top，共 12 项。用户要求删除
“davincioo-top”测试项；项目中的实际名称是 `davinci-top`。

本方案将其理解为：只从 `/home/lidongzhe/auto_perf` 发起的自动或手动监控任务中移除
`davinci-top`，保留 DavinciOO_unify 通用矩阵脚本本身的该能力，避免影响其他调用者。

## 项目现状与执行流程定位

`runner.run_task()` 构造 `throughput_backend_matrix.py` 命令，目前只传 trace、构建目录
和模型配置。矩阵脚本在未指定 `--variants` 时生成 12 个测试项；若传入
`--variants`，会按调用方给出的名称过滤。

矩阵输出写入 `throughput_results.json`，runner 再生成任务状态、本地日志和飞书卡片。
因此在 runner 调用处明确指定 11 个保留项，就能同时从执行、结果 JSON、基线和飞书
中移除 davinci-top。

## 相关现有实现说明

- `src/auto_perf/runner.py`：构造并执行吞吐矩阵命令。
- `DavinciOO_unify/model/tests/throughput_backend_matrix.py`：支持
  `--variants`，可选项包含 behavioral、9 个模块、all-modular、davinci-top。
- `src/auto_perf/feishu.py`：完全按结果行渲染，不需要额外过滤。
- `README.md` 和监控设计文档目前明确写有 davinci-top。

## 需求与验收标准

1. 自动轮询任务和现有手动 `run_task()` 都不再执行 davinci-top。
2. 保留 behavioral、dispatch、rob、issue_queue、ready_table、rename、
   scalar_engine、vector_engine、cube_engine、tma_engine 和 all-modular，共 11 项。
3. 结果 JSON、飞书表格、失败计数和分支基线中不出现 davinci-top。
4. 不修改 DavinciOO_unify 的通用矩阵脚本，其他调用方仍可显式运行 davinci-top。
5. clone/fetch 重试、本地日志和失败详情行为保持不变。

## 方案设计

### 模块边界、输入与输出

在 `runner.py` 定义仅供该模块使用的固定 variant 元组，并在矩阵命令中追加
`--variants` 及这 11 个名称。矩阵脚本继续负责过滤和执行，runner 不对结果做二次
删除。

### 上下游关系与数据/控制流

worker 调用 runner，runner 传递明确 variant 列表，DavinciOO 矩阵只生成指定行，
随后现有 JSON 解析和飞书渲染自然只处理 11 项。

### 文件和接口改动清单

- `src/auto_perf/runner.py`：矩阵命令增加固定 `--variants` 参数。
- `tests/test_auto_perf.py`：验证命令含 11 个保留项且不含 davinci-top。
- `README.md`：将结果范围改为 behavioral、9 个模块和 all-modular。
- `docs/pycircuit-perf-monitor-2026-08-14.md`：更新当前测试范围说明。

### 边界条件、错误处理与兼容性

- variant 名称必须与 DavinciOO 脚本 choices 完全一致；单元测试锁定列表。
- 历史 SQLite 结果和既有本地日志不会被改写，可能仍含 davinci-top；只有新任务移除。
- 旧基线含额外 davinci-top 行不会影响其余项目按名称比较，下一次全部通过后会保存
  新的 11 项基线。
- DavinciOO_unify 仓库不做任何修改。

## 与既有文档和约束的一致性检查

已检查 runner、Feishu 渲染、现有 runner 测试、README、监控设计文档以及 DavinciOO
矩阵参数。使用已有 `--variants` 是最小改动，不改变外部脚本默认行为。需要同步修正
README 和监控设计文档中的 12 项描述；不存在其他接口冲突。

## 测试与验证计划

1. 在 runner mock 测试中捕获矩阵命令，确认包含 `--variants`。
2. 确认参数包含 behavioral、9 个模块和 all-modular，共 11 项。
3. 确认参数不包含 davinci-top。
4. 执行 `PYTHONPATH=src python -m unittest discover -s tests -v`。
5. 执行 `python -m compileall -q main.py src tests` 和
   `python main.py --check-config`。

## 实施步骤

1. runner 显式传入 11 项矩阵列表。
2. 补充命令参数测试。
3. 更新 README、监控设计文档并执行完整验证。

## 待确认事项

请确认本次仅从 auto_perf 任务中移除 davinci-top，不删除 DavinciOO_unify 通用矩阵
脚本对该测试项的支持。

## 实施与验证结果

用户已批准仅修改 auto_perf。runner 现通过 `--variants` 显式传入 behavioral、
9 个模块和 all-modular，共 11 项；DavinciOO 通用矩阵未修改。

- 单元测试确认完整保留列表且命令中不存在 davinci-top。
- `PYTHONPATH=src python -m unittest discover -s tests -v`：21 项通过。
- `python -m compileall -q main.py src tests`：通过。
- `python main.py --check-config`：通过。
