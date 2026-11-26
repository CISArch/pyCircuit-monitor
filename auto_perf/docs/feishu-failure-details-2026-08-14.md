# 飞书失败详情回传需求分析与实施规划

## 背景与目标

当前性能矩阵会继续执行全部 variant，并在结果 JSON 中记录失败项，但 JSON 只保存
外层命令异常，例如“cmake 返回 1”。真正的 pycc、CMake 或 C++ 编译错误只存在于
矩阵标准输出。飞书卡片目前只显示 `FAIL`，无法直接判断根因。

目标是：任意 variant 失败时，从本次矩阵输出中提取该 variant 的实际报错，脱敏、
限长后附在同一张 Card 2.0 Markdown 卡片中；随后重跑 `cycle-combine` 验证。

## 项目现状与执行流程定位

`throughput_backend_matrix.py` 在每项开始时输出 `=== <variant> ===`，失败时输出
`FAIL <variant>: ...`，并继续下一项。`runner.py` 已捕获完整 stdout，但只把全局
最后 2000 字符放入 `result.log_tail`，所以位于中间的失败日志会丢失。
`feishu.py` 只读取结果行的 `error` 字段，没有显示 stdout。

## 相关现有实现说明

- `runner.run_task()`：执行矩阵、加载 `throughput_results.json`、判定 partial。
- `throughput_backend_matrix.py`：输出稳定的 variant 分段标记。
- `feishu.build_card()`：生成 Card 2.0 Markdown 表格。
- `security.redact()`：删除 GitHub token 和飞书 webhook。

## 需求与验收标准

1. 每个失败 variant 都包含自己的 `error_detail`，不得误配其他 variant 日志。
2. 优先保留首条 `error:`、`fatal:`、CMake Error、Traceback 及附近上下文。
3. 每项详情脱敏并限制长度，整张卡片保持在飞书自定义机器人消息限制内。
4. clone、fetch、compile 或矩阵整体失败时，也显示全局 `log_tail`。
5. 成功卡片不增加错误详情；现有指标、状态和基线比较不变。
6. 重跑 `cycle-combine` 后，飞书应显示失败项及实际报错。

## 方案设计

### 模块边界、输入与输出

- runner：输入矩阵 stdout 和结果行，输出附加 `error_detail` 的失败行。
- feishu：输入结构化结果，输出 Markdown 的“失败详情”小节。
- security：继续统一脱敏，避免日志带出凭据。

### 上下游关系与数据/控制流

runner 按 `=== variant ===` 切分 stdout。对结果 JSON 中带 `error` 的 variant，
定位同名分段，从第一条高价值错误行开始截取上下文；找不到时退回该分段尾部。
卡片在指标表后逐项输出 fenced code block。

### 文件和接口改动清单

- `src/auto_perf/runner.py`：新增私有分段和错误摘要函数，填充 `error_detail`。
- `src/auto_perf/feishu.py`：渲染失败详情和全局失败日志。
- `tests/test_auto_perf.py`：覆盖多失败项归属、脱敏、长度、Card 2.0 展示。
- `README.md` 与既有实施文档：记录失败回传行为。

### 边界条件、错误处理与兼容性

- 每项最多保留约 1500 字符；替换日志内 Markdown 围栏，避免破坏卡片。
- 不解析或修改 DavinciOO_unify，不依赖异常文本语言，只依赖稳定分段标记。
- 若矩阵将来不输出分段标记，仍发送原始 `error`，不阻塞通知。

## 与既有文档和约束的一致性检查

方案不修改 pycircuit、DavinciOO_unify 或性能语义，只增强 auto_perf 的结果提取和
飞书展示；与现有 Card 2.0、日志脱敏和临时目录清理约束一致。

## 测试与验证计划

- 单元测试构造两个失败分段，确认错误不串项、敏感 URL 被删除且详情限长。
- 验证成功结果不含“失败详情”。
- 运行全部测试和 `compileall`。
- 真实重跑 `cycle-combine@b8efde8d…`，确认飞书接口成功且卡片含失败日志。

## 实施步骤

1. 实现 stdout 分段与错误摘要。
2. 扩展 Markdown 卡片并补充测试、文档。
3. 重跑指定分支并检查飞书返回值。

## 待确认事项

无。默认所有失败 variant 均显示详情，并通过逐项限长控制卡片大小。

## 实施结果（2026-08-15）

已实现按 `=== variant ===` 分段的错误提取。每个失败行新增独立
`error_detail`，从首条高价值错误开始保留上下文，统一脱敏并限长。Card 2.0
Markdown 在汇总表后显示所有失败 variant 的 fenced code block；整体失败且没有
矩阵行时显示全局日志。

验证结果：

- 17 项单元测试全部通过，无资源泄漏警告。
- `python3 -m compileall -q main.py src tests` 通过。
- 真实重跑 `cycle-combine@b8efde8d9b79176875f2dd10a747677bea55ac66`：
  状态 `partial`，rename、all-modular、davinci-top 三项失败，三项均成功提取
  `error_detail`。
- 飞书接口返回成功，含失败详情的 Card 2.0 Markdown 已发送。
