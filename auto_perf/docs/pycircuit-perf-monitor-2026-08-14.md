# pycircuit 自动性能监控需求分析与实施规划

## 背景与目标

`CISArch/pycircuit` 的编译器改动会影响 `DavinciOO_unify` 中各个 PyCircuit
后端模块的构建和仿真吞吐。本项目提供一个可手动启动的监听程序：每 30 秒主动
读取该 GitHub 仓库所有远端分支，发现 SHA 变化后在临时目录编译 `pycc`，运行
`DavinciOO_unify` 已有吞吐矩阵，并把成功、部分失败或失败结果发送到飞书群。

服务不修改 pycircuit 和 DavinciOO_unify 工作区，也不依赖 GitHub Actions。

## 项目现状与执行流程定位

`auto_perf` 实施前为空目录。外部项目已有以下稳定接口：

- pycircuit 的 `flows/scripts/pyc build` 负责配置、编译和安装 `pycc`，默认安装到
  clone 内 `.pycircuit_out/toolchain/install/bin/pycc`，要求 LLVM/MLIR 19。
- DavinciOO_unify 的 `model/tests/throughput_backend_matrix.py` 通过
  `PYCIRCUIT_ROOT` 定位前端和工具链，逐项测试 behavioral、9 个单模块、
  all-modular，并写出 `throughput_results.json`。通用矩阵仍支持 davinci-top，
  但 auto_perf 调用时显式排除该项。auto_perf 对 10 个非 behavioral 项再执行
  Verilator 对照矩阵。
- 默认 trace 为
  `model/tests/fixtures/traces/models_qwen3_14b_decode_fwd.pto.trace`，默认模型
  配置为 `model/tests/fixtures/rtl_cached_profile.toml`。

本程序位于 GitHub 分支轮询与上述构建/测试入口之间，只负责任务持久化、隔离执行、
结果归一化和通知。

## 相关现有实现说明

DavinciOO_unify 中存在一套 GitHub Actions 版 `pycircuit-perf` 参考实现。它验证
了矩阵入口、结果格式和飞书卡片所需字段。本项目不导入或修改该实现，以避免两个
仓库形成运行时耦合。最初实现的 webhook 入口因需要公网 HTTPS，按用户后续要求
改为本机主动轮询。

## 需求与验收标准

1. 每 30 秒通过 `git ls-remote --heads` 获取 `CISArch/pycircuit` 所有分支 SHA。
2. 数据库首次没有远端快照时只记录当前状态，不测试现存分支；之后新增分支或 SHA
   变化才入队，分支删除只移除快照。
3. SQLite 持久保存快照与任务。程序意外退出后，原 running 任务恢复为 pending。
4. 单 worker 串行执行重型编译、PyCircuit 矩阵和 Verilator 对照矩阵；每个提交
   使用独立临时 clone，任务结束后自动清理。
5. 按 variant 合并两个后端结果。任一后端有行失败时任务状态为 partial；无法拉取、
   编译或无有效 PyCircuit 结果时为 fail；clone / fetch / pycc / 矩阵因本程序
   时间预算被杀掉时为 timeout。
6. 每次任务均尝试发送飞书卡片，内容包括分支、SHA、作者、提交链接、耗时和模块
   指标；指标只显示两个后端的 cycle/s，以及 PyCircuit 除以 Verilator 的倍率。
7. 飞书 webhook 只从环境变量读取，日志与卡片中的敏感 URL 会脱敏。

## 方案设计

### 模块边界、输入与输出

- `config`：读取和校验路径、轮询周期、超时及飞书配置。
- `poller`：调用并解析 `git ls-remote --heads`，把完整分支快照交给状态层。
- `store`：提供 SQLite 分支快照、确定性任务去重、状态迁移和逐分支成功基线。
- `runner`：临时 clone/fetch SHA、编译 pycc、运行双后端矩阵并返回合并结果。
- `feishu`：构造互动卡片并有限重试 POST。
- `worker`：串行领取任务，协调 runner、逐分支基线和飞书通知。

### 上下游关系与数据/控制流

轮询器获取完整远端分支快照后，在一个事务中比较旧 SHA，并把新增或变化分支写入
任务队列。worker 领取最早 pending 任务，创建临时目录并执行 pycircuit 构建，再以固定
DavinciOO_unify 源码和临时输出目录运行矩阵。结果写回数据库、更新同分支基线，
最后发送飞书；通知失败被记录但不改变编译/测试结论。

### 文件和接口改动清单

- `pyproject.toml`、`src/auto_perf/`：独立 Python 包及命令入口。
- `tests/`：轮询解析、快照比较、队列恢复、runner 解析、基线和卡片测试。
- 根目录 `main.py`：自动加载私有 `.env` 并调用包入口，使启动命令固定为
  `python main.py`；`.env.example` 保留为配置字段说明。
- `README.md`：安装、轮询行为和验证说明。
- `.gitignore`：排除密钥、数据库、日志和构建产物。

不修改 `/home/lidongzhe/pyCircuit` 或 `/home/lidongzhe/DavinciOO_unify`。

### 边界条件、错误处理与兼容性

- 远端查询超时、断网或输出非法时不修改 SQLite，等待下一周期重试。
- 两次轮询间同一分支多次变化时只能观察到最后 SHA；一次 push 中的多个提交也只
  测试分支 head，这是轮询模型的固有限制。
- 子进程使用新进程组和分阶段超时，超时后终止整组；日志只保留脱敏尾部。
- 矩阵脚本可能在单行失败时仍退出 0，因此以 `throughput_results.json` 为准。
- 飞书失败最多重试三次，结果保留在数据库和服务日志中。
- 程序不监听端口，只需具备访问 GitHub 和飞书的出站网络。

## 与既有文档和约束的一致性检查

已检查 pycircuit `README.md`、`flows/scripts/pyc`，以及 DavinciOO_unify 的
`throughput_backend_matrix.py` 和已有 pycircuit 性能监控规划。方案遵循 LLVM 19、
`PYCIRCUIT_ROOT`、`PYCC`、临时构建目录和现有结果格式，不改变模型参数或测试
语义。当前工作区不是 Git 仓库，因此实施不创建提交；用户已明确授权在该空目录
创建项目。

## 测试与验证计划

- `python3 -m unittest discover -s tests -v`：覆盖 ls-remote 解析、首次 seed、
  新增/变化/删除分支、去重、恢复、结果状态、基线和飞书卡片。
- 使用临时数据库对真实远端连续轮询两次，验证第一次 seed、第二次无变化均不入队。
- `python3 -m auto_perf.main --check-config` 验证部署配置。
- 依赖满足时选择已知 SHA 做真实 pycc 构建和完整矩阵，记录耗时与结果。
- 真实飞书联调只需要有效机器人 webhook。

## 实施步骤

1. 建立项目、配置、轮询和状态模块。
2. 实现分支快照、任务恢复和 worker。
3. 实现隔离构建、矩阵解析及分支基线。
4. 实现飞书卡片、部署文件和说明。
5. 执行单元、本地签名集成和可行的真实端到端验证。

## 待确认事项

代码实现仅不受轮换后的飞书 webhook 阻塞。地址保存在已忽略且权限为 `0600` 的
根目录 `.env`，不写入源码或文档；程序自动加载，无需手动 `source`。

## 实施结果（2026-08-14）

第一版按用户要求实现为手动启动程序，不提供 systemd 服务；当时使用 HMAC
webhook 触发，并已完成 SQLite 持久队列与恢复、临时编译、完整矩阵解析、
逐分支基线和飞书卡片。

验证结果：

- `python3 -W error::ResourceWarning -m unittest discover -s tests -v`：
  10 项全部通过，无资源泄漏警告。
- `python3 -m compileall -q src tests`：通过。
- 使用占位 secret 和飞书 dry-run 执行 `--check-config`：通过。
- 使用远端 `perf` 分支 SHA `6508c0ebccf0069dfc911185265db5f7ab1de49e`
  完成真实临时 clone、pycc 构建和完整矩阵。pycc 编译 12.5 秒，矩阵 58.5 秒，
  总计 76.8 秒；临时目录在返回后已清理。
- 真实矩阵得到 12 行结果，其中 behavioral、dispatch、issue_queue、
  ready_table、scalar_engine、vector_engine、cube_engine、tma_engine 通过；
  rob、rename、all-modular、davinci-top 构建失败。因此程序正确归类为
  `partial` 并保留其余指标。这是所测 pycircuit SHA 与矩阵 variant 的实际结果，
  不是监控程序执行失败。

原 webhook 版未执行真实飞书 POST；轮询改造后的实际验证结果见后续实施记录。

## 轮询改造实施结果（2026-08-14）

已删除 HTTP server、GitHub webhook/HMAC 配置和事件解析，改为每 30 秒主动执行
`git ls-remote --heads`。新增 SQLite `remote_refs`/`poll_state`，首次启动只 seed，
之后以 `poll:<branch>:<sha>` 确定性任务 ID 对新增和变化分支入队。原任务表和
running 恢复逻辑保持兼容。提交作者在临时 checkout 后由 `git show` 获取。

验证结果：

- `python3 -W error::ResourceWarning -m unittest discover -s tests -v`：
  12 项全部通过。
- `python3 -m compileall -q src tests`：通过。
- 不设置 GitHub webhook secret，使用飞书 dry-run 执行 `--check-config`：通过。
- 使用临时 SQLite 连续两次真实查询 `CISArch/pycircuit`：两次均读到 13 个分支；
  第一次 `seeded=true`、入队 0，第二次 changed 0、入队 0，pending 0。
- 单元测试模拟 SHA 更新和新增分支时精确入队，删除分支不入队，远端失败不修改
  已保存快照。

本次只改变触发方式，未重复上一轮已经成功执行的真实 pycc 编译和完整性能矩阵。
真实飞书 POST 仍待管理员配置轮换后的机器人地址后验证。

## 单命令入口实施结果（2026-08-14）

新增根目录 `main.py`，启动时将 `src/` 加入模块路径并安全解析私有 `.env`。
解析器不执行 shell 内容，只接受注释、空行、合法 `KEY=VALUE` 和单双引号值；
shell 中已有变量优先。私有 `.env` 已设置 `0600`，因此无需虚拟环境、安装包或
手动加载环境，正常启动命令为 `python main.py`。

## 飞书 Card 2.0 Markdown 实施结果（2026-08-14）

飞书自定义机器人没有独立 `msg_type=markdown`。按官方自定义机器人文档，消息继续
使用 `msg_type=interactive`，卡片升级为 `schema=2.0`，正文位于
`card.body.elements` 的 `tag=markdown` 组件中。原有状态颜色、分支、提交、
作者、耗时、错误和逐 variant 指标内容保持不变，旧版 `div + lark_md` 结构已删除。

验证结果：15 项单元测试和 `compileall` 通过，dry-run 结构为
`interactive / 2.0 / markdown`。随后真实执行
`cycle-combine@b8efde8d9b79176875f2dd10a747677bea55ac66`，得到 12 行矩阵结果，
其中 3 个 variant 失败，整体状态正确标记为 `partial`；飞书接口返回成功，Card
2.0 Markdown 结果已发送。
