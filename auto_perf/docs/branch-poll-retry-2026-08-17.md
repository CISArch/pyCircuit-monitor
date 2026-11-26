# 远端分支轮询失败重试需求分析与实施规划

## 背景与目标

程序每 30 秒通过 `git ls-remote --heads` 获取 PyCircuit 的全部远端分支。当前该命令
遇到 GitHub HTTP/2、TLS 或超时错误时会立即记录一次 ERROR，本轮轮询结束，只能等待
下一个 30 秒周期。clone/fetch 阶段已经实现“首次执行后最多重试 10 次”，但分支发现
阶段尚未使用同等策略。

本次目标是让单轮 `ls-remote` 在失败后最多重试 10 次，即首次执行加 10 次重试、
总计最多 11 次；全部失败后才向上抛出 `PollError` 并记录最终 ERROR。

## 项目现状与执行流程定位

`poller.list_remote_branches()` 当前一次性执行 `git ls-remote`，处理命令启动失败、
30 秒超时、非零退出码和输出解析。`Poller.poll_once()` 只有得到完整快照后才调用
SQLite 的 `apply_remote_snapshot()`；`Poller.run()` 捕获 `PollError`、记录 ERROR，
再等待下一个轮询周期。

因此重试应封装在 `list_remote_branches()` 内部：同一轮只在取得完整快照后更新
SQLite，失败尝试不会修改状态或创建任务。

## 相关现有实现说明

- `poller.parse_ls_remote()`：严格验证 SHA、引用格式、重复分支和空结果。
- `poller.list_remote_branches()`：执行一次命令并将失败转换为 `PollError`。
- `poller.Poller.run()`：目前在单次失败后记录最终 ERROR。
- `runner.py`：clone/fetch 已采用首次加 10 次重试、固定间隔 5 秒，可作为一致性依据。
- `tests/test_auto_perf.py`：已有轮询成功和失败不覆盖快照测试。

## 需求与验收标准

1. `git ls-remote` 首次失败后最多重试 10 次，总计最多执行 11 次。
2. 每次失败后等待 5 秒；任一次成功且输出有效时立即返回，不继续重试。
3. 启动失败、超时、非零退出码和无效/空快照均视为一次失败并允许重试。
4. 中间失败记录 WARNING，并包含当前尝试编号；只有 11 次全部失败才由现有主循环
   记录 ERROR。
5. 所有失败尝试都不得修改 SQLite 分支快照、删除分支或创建任务。
6. 第 11 次失败抛出的错误保留最后一次失败原因，便于定位。
7. 不改变 30 秒正常轮询间隔、clone/fetch 重试和任务执行逻辑。

## 方案设计

### 模块边界、输入与输出

将当前单次命令逻辑提取为 poller 私有函数；公开模块函数
`list_remote_branches(config)` 负责循环调用。输入和成功返回值仍为 Config 与
`dict[branch, sha]`，失败接口仍为 `PollError`，调用方无需修改。

重试常量固定为 10 次、间隔 5 秒，与 runner 拉取策略一致，不增加新的环境配置。

### 上下游关系与数据/控制流

`Poller.poll_once()` 调用带重试的 `list_remote_branches()`。每个失败尝试只产生
WARNING 和等待；成功后才把快照交给 Store。全部失败时最后一个 `PollError` 传播到
`Poller.run()`，由现有代码输出单条 ERROR。

### 文件和接口改动清单

- `src/auto_perf/poller.py`：拆分单次执行，增加 11 次尝试和 WARNING 日志。
- `tests/test_auto_perf.py`：覆盖失败后成功、11 次耗尽、超时/解析错误和等待次数。
- `README.md`：说明轮询和 clone/fetch 均具备 10 次重试。

### 边界条件、错误处理与兼容性

- 每次命令仍使用 `AUTO_PERF_POLL_TIMEOUT_S`，默认 30 秒。极端情况下单轮最长约为
  11×30 秒命令超时加 10×5 秒等待，之后才进入下一个 30 秒周期。
- 重试期间 Store 尚未收到任何数据，因此已有快照不会被空结果覆盖。
- 中间日志使用 WARNING 而非 ERROR，避免将可恢复故障误报为最终失败。
- 5 秒 sleep 在单元测试中 mock，不增加测试耗时。
- 不抽取跨 runner/poller 的公共重试框架，避免两个模块不同返回值和清理语义导致
  不必要抽象；只保持次数和间隔一致。

## 与既有文档和约束的一致性检查

已检查 poller、Store 快照应用逻辑、runner 网络重试方案、README 和现有测试。
本方案保持“只有完整非空快照才能更新状态”的安全约束，并与已批准的网络重试次数、
间隔一致。未发现接口冲突。

## 测试与验证计划

1. 前两次命令失败、第三次成功：确认返回分支且 sleep 两次。
2. 11 次全部失败：确认执行 11 次、sleep 10 次、最终抛出最后一个错误。
3. 超时后成功：确认超时也会重试。
4. 无效或空输出后成功：确认解析失败也不会写入 Store。
5. 保留现有“轮询失败不改变快照”测试。
6. 执行 `PYTHONPATH=src python -m unittest discover -s tests -v`、
   `python -m compileall -q main.py src tests` 和 `python main.py --check-config`。

## 实施步骤

1. 提取单次 `ls-remote` 执行并增加重试循环。
2. 补充重试次数、恢复和错误路径测试。
3. 更新 README，执行完整回归验证并记录结果。

## 待确认事项

无。沿用已批准的语义：首次执行之外最多重试 10 次，间隔固定 5 秒。

## 实施与验证结果

用户已批准方案。`list_remote_branches()` 现封装单次查询并最多执行 11 次；中间失败
记录 WARNING，最终失败仍由 Poller 主循环记录 ERROR。任何一次取得完整有效快照后
立即结束重试。

- `PYTHONPATH=src python -m unittest discover -s tests -v`：24 项全部通过。
- `python -m compileall -q main.py src tests`：通过。
- `python main.py --check-config`：通过。
- 真实 GitHub 查询验证：第一次出现 `SSL_ERROR_ZERO_RETURN`，5 秒后第二次自动成功，
  返回 14 个分支，证明瞬时网络错误不会立即终止本轮轮询。
