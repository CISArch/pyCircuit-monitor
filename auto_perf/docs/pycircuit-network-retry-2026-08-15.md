# PyCircuit 拉取网络失败重试需求分析与实施规划

## 背景与目标

性能监控检测到远端分支 SHA 变化后，会为该提交启动独立任务，并从 GitHub clone、
fetch 对应的 PyCircuit 源码。当前任一命令第一次返回非零退出码或超时，任务就立即
标记为失败。GitHub 连接偶发 `SSL_ERROR_ZERO_RETURN` 时，即使提交本身有效，也会
产生一次无意义的失败通知。

本次目标是让网络拉取阶段在短暂故障后自动恢复：首次执行失败后最多重试 10 次，
即最多执行 11 次；全部失败后才按原有方式返回 clone 或 fetch 失败。

## 项目现状与执行流程定位

轮询器 `poller.py` 使用 `git ls-remote` 发现分支变化并将任务写入 SQLite。worker
领取任务后调用 `runner.run_task()`；runner 依次执行 clone、fetch、checkout、
PyCircuit 编译和 DavinciOO 性能矩阵。`runner._TaskArtifacts.run()` 负责调用底层
`_run()` 并把每条命令的退出码、超时状态和完整输出写入任务日志。

网络故障发生在任务已经进入 runner 之后，因此重试应放在 runner 的 clone/fetch
阶段，而不是轮询器或 worker 中。这样不会重复创建任务，也不会重复发送飞书消息。

## 相关现有实现说明

- `runner._run()`：执行一次子进程，并在超时后终止整个进程组。
- `runner._TaskArtifacts.run()`：执行一次命令并追加一个日志阶段。
- `runner.run_task()`：clone 或 fetch 首次失败后立即调用 `_failure()`。
- `tests/test_auto_perf.py`：通过 mock `_run()` 验证 runner 和日志行为。
- `docs/local-task-logs-2026-08-15.md`：要求各阶段完整输出必须落盘且日志写入失败
  不得改变任务本身结论。

## 需求与验收标准

1. clone 首次失败后最多重试 10 次；任一次成功即继续 fetch。
2. fetch 首次失败后最多重试 10 次；任一次成功即继续 checkout。
3. checkout、编译和性能矩阵不增加重试，因为它们不是远端拉取操作，重复执行还可能
   掩盖确定性的代码或构建错误。
4. 每次尝试继续使用现有单次超时；超时和非零退出码都允许重试。
5. 重试之间采用 5 秒固定等待，避免网络恢复前立即连续请求。
6. `execution.log` 分别保存每次尝试，阶段名包含当前次数和总次数。
7. 所有尝试失败时，最终结果保持现有 `stage=clone/fetch` 和错误消息，并在
   `log_tail` 中使用最后一次失败输出；完整历史保留在本地日志。
8. 重试过程只产生一个最终任务结果和一条飞书通知。

## 方案设计

### 模块边界、输入与输出

在 `runner.py` 内新增私有重试执行函数，输入为阶段名、命令、工作目录、环境、
单次超时、重试次数和间隔；输出仍为现有 `(exit_code, output, timed_out)`，以保持
`run_task()` 后续错误处理不变。

固定常量定义为“10 次重试、5 秒间隔”。不新增环境配置，避免为明确固定需求扩大
公开配置面。

### 上下游关系与数据/控制流

`run_task()` 的 clone/fetch 调用重试函数。该函数每次通过
`_TaskArtifacts.run()` 执行，因此既复用进程组超时处理，也自然保存每次完整日志。
失败且仍有次数时等待 5 秒；成功立即返回。达到上限后将最后一次结果交给现有
`_failure()`，worker 仍只处理一个结果。

### 文件和接口改动清单

- `src/auto_perf/runner.py`：增加私有重试常量和函数；clone/fetch 接入重试。
- `tests/test_auto_perf.py`：增加失败后成功、全部失败、超时重试及非网络阶段不重试
  的测试，并 mock 等待以避免测试变慢。
- `README.md`：说明 GitHub clone/fetch 会自动重试以及最坏等待行为。

### 边界条件、错误处理与兼容性

- 总执行次数是首次执行加 10 次重试，共 11 次。
- 最坏情况下命令自身可能每次都耗尽单次超时，因此整体任务耗时会增加；这是“全部
  尝试后才失败”的必然代价。
- clone 失败后可能留下不完整目录。再次 clone 前必须安全删除本任务临时根目录下的
  clone 目标，避免后续报“目录已存在”；不得删除任务临时目录之外的路径。
- fetch 在同一 clone 中原地重试，无需重新 clone。
- 等待使用可注入/可 mock 的 `time.sleep()`；程序收到停止信号时，当前 runner 仍按
  既有语义完成当前任务，本次不扩展取消协议。
- 日志脱敏、30 天清理、SQLite 队列和飞书格式保持不变。

## 与既有文档和约束的一致性检查

已检查 README、runner、worker、poller、现有 runner 测试以及本地日志规划文档。
方案不改变“同一时间一个任务”“每个任务一条通知”和完整阶段日志要求。未发现接口
或行为冲突。

## 测试与验证计划

1. clone 前两次失败、第三次成功：确认继续执行且三次日志均存在。
2. clone 首次加 10 次重试全部失败：确认 `_run()` 共调用 11 次并返回 clone 失败。
3. fetch 先失败后成功：确认不重新 clone，随后正常 checkout。
4. 超时结果参与重试；mock `time.sleep()` 并确认失败之间等待 5 秒、成功后不等待。
5. 编译失败只执行一次，防止重试范围扩散。
6. 执行 `PYTHONPATH=src python -m unittest discover -s tests -v` 和
   `python -m compileall -q main.py src tests`。
7. 使用一次 mock 网络失败的单任务验证 `execution.log` 中尝试编号和最终
   `result.json`；不主动制造真实 GitHub 故障。

## 实施步骤

1. 增加 clone 目标清理和私有重试执行逻辑。
2. 将 clone/fetch 切换到重试路径，保持最终失败结构兼容。
3. 补充单元测试、README，并运行完整验证。

## 待确认事项

请确认“最多重试 10 次”按“首次执行之外再重试 10 次”理解，即总计最多 11 次；
重试间隔固定为 5 秒。批准后再修改实现代码。

## 实施与验证结果

用户已批准总计最多 11 次、间隔 5 秒的方案。实现已接入 clone 和 fetch，日志阶段
包含尝试编号；clone 重试前会清理由本任务失败尝试留下的目标目录。编译及矩阵未扩大
重试范围。

- `PYTHONPATH=src python -m unittest discover -s tests -v`：21 项全部通过。
- `python -m compileall -q main.py src tests`：通过。
- mock 验证覆盖 clone/fetch 失败后恢复、超时恢复、11 次耗尽、日志编号，以及编译
  失败不重试。
