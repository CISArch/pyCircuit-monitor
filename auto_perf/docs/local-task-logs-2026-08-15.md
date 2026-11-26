# 性能任务本地完整日志需求分析与实施规划

## 背景与目标

当前 runner 会在内存中捕获 clone、pycc 编译和性能矩阵输出，只把脱敏后的短摘要
写入 SQLite/飞书；任务结束后临时目录删除，完整日志无法复盘。

用户确认需要为每个任务保存 clone、编译、矩阵完整输出和最终结果 JSON，并自动
保留 30 天。

## 项目现状与执行流程定位

`runner.run_task()` 串行执行 git clone/fetch/checkout、pycircuit build 和
DavinciOO_unify 矩阵。私有 `_run()` 当前返回完整合并 stdout/stderr。worker 在
runner 返回后写数据库和飞书，因此日志保存应位于 runner 内，才能覆盖早期失败。

## 相关现有实现说明

- `config.Config` 管理状态数据库、超时和路径。
- `runner._run()` 捕获子进程输出，`run_task()` 负责阶段和最终结果。
- `security.redact()` 已能移除 GitHub token 和飞书 webhook。
- `.gitignore` 已排除数据库、日志扩展名和私有配置。

## 需求与验收标准

1. 每个任务开始即创建独立日志目录。
2. `execution.log` 按阶段保存命令、退出码、超时标记和完整合并输出。
3. 所有写入磁盘的命令与输出先脱敏，不保存 webhook/token。
4. 无论 pass、partial、timeout 或任一早期失败，均写 `result.json`。
5. 结果和飞书中包含本地日志目录，便于定位。
6. 启动新任务时自动删除超过 30 天的任务日志目录。
7. 日志默认保存到项目 `logs/`，可由环境变量覆盖。

## 方案设计

### 模块边界、输入与输出

- config：新增 `log_dir` 和 `log_retention_days`，默认项目 `logs/`、30 天。
- runner：新增私有任务日志写入器，封装阶段执行和最终结果落盘。
- cleanup：仅清理专用日志目录下符合任务目录命名规则且超过保留期的目录。

### 上下游关系与数据/控制流

runner 创建目录后，每完成一个子进程就立即 append，避免后续崩溃丢失已产生输出。
最终结果通过统一 `finish()` 写 JSON，再返回 worker。日志不依赖飞书是否发送成功。

### 文件和接口改动清单

- `src/auto_perf/config.py`：日志路径和保留天数。
- `src/auto_perf/runner.py`：阶段日志、结果 JSON、30 天清理。
- `.env.example`、`.gitignore`、`README.md`：配置和使用说明。
- `tests/test_auto_perf.py`：成功、失败、脱敏和过期清理测试。

### 边界条件、错误处理与兼容性

- 分支名转换为安全文件名，目录同时包含 UTC 时间和短 SHA，避免冲突。
- 日志写入失败不掩盖原测试结论，但在结果 `logging_error` 中报告。
- 只删除由程序创建、符合命名前缀的目录；不递归清理其他文件。
- 使用 UTF-8，无法解码的子进程内容已由 text 模式处理。

## 与既有文档和约束的一致性检查

方案复用现有脱敏规则，不改变临时构建、矩阵语义、飞书内容或 SQLite 状态。`logs/`
加入忽略规则，不把运行产物纳入源码。

## 测试与验证计划

- 单元测试确认各阶段日志和 result JSON 均存在。
- 注入伪造 webhook/token，确认磁盘中只有 `[redacted]`。
- 创建超过 30 天和未过期目录，确认只删除前者。
- 运行全部测试、`compileall` 和一次 `cycle-combine` 真实任务，核对本地文件。

## 实施步骤

1. 增加配置和安全目录命名/清理。
2. 接入所有 runner 阶段及统一结果落盘。
3. 更新文档测试并执行真实验证。

## 待确认事项

无。已确认保存全部任务日志并保留 30 天。
