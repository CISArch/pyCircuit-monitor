# pycircuit 自动性能监控

手动启动的 Python 程序。它每 30 秒读取 `CISArch/pycircuit` 所有远端分支，
发现 SHA 变化后持久排队，在临时目录构建对应提交的 `pycc`，按 baseline registry
运行对应设计的 PyCircuit/Verilator 双后端对比，并向飞书发送互动卡片。
默认执行 baseline 是 `rocket`（PyCircuitBaseline 的 rocketchip/soc_vn，Dhrystone
双后端）；`davinci`（私有 trace-matrix）与 `ibex` 保留为可选 baseline。

## 行为

- 第一次启动只记录全部现有分支 SHA，不立即测试；以后新增分支或 SHA 变化才测试。
- 发现新增分支或 SHA 更新时，先向飞书发送变更提示，再唤醒任务 worker。
- 群内明确 `@` 应用机器人并发送完整分支名或至少 7 位 commit ID 前缀，可手动
  加入测试队列；分支不存在或 commit 无法唯一解析时会列出全部分支及短 SHA。
  发送 `历史` 会立刻列出当前 baseline（默认 `rocket`）最近最多 100 次已完成
  测试的平均 cycle/s 和 P/V（表格每页展示最新 10 条，更早记录在表尾注明范围），
  不入队；`历史 davinci` 可查看其他 baseline。
  发送 `最佳` 会从 GitHub 拉取全部远端分支，按各分支当前 head 在该 baseline 下
  最新一次已完成测试的 P/V ratio 从大到小列表；当前 head 从未测过的分支不带数字
  排在表尾，不入队；`最佳 davinci` 同理。
  发送 `状态` 会立刻列出当前进行中与排队的测试，来源分为飞书指令 /
  GitHub 轮询 / 本地 API 三类，不入队。
  发送 `help`（或 `帮助`）会列出机器人当前支持的全部功能，不入队。
- 分支删除只更新快照，不触发测试；两次轮询之间多次变化只测试最后观察到的 SHA。
- 每条流水线内部同一时间只执行一个编译/矩阵任务；三条流水线可并行；程序重启会恢复中断任务。
- GitHub `ls-remote`、clone 或 fetch 失败时会等待 5 秒再试，首次失败后最多重试
  10 次；全部 11 次尝试都失败后，才把本轮轮询或对应任务标记为失败。
- pycircuit clone、工具链、DavinciTop C++ model 和 Verilator 对照都位于固定的
  `AUTO_PERF_WORK_DIR` 工作目录。每个任务开始前清空、完成后删除内容；固定绝对
  路径可提高跨任务 ccache 命中率。
- **trace-matrix baseline（davinci）**：对 `model/tests/fixtures/traces/` 下全部
  `*.pto.trace` 执行 `davinci_top`，每条 trace 的指令流分别送入 PyCircuit C++ model
  和 Verilator model；第一条完整生成模型，后续复用同一份产物。
- **program baseline（rocket）**：按 `stage_paths` 把 baseline 仓库切片复制到任务
  工作区后执行 `cases[].command`（默认 `flows/scripts/run_soc_vn_case.sh`）；用例在
  同一镜像上依次跑 C++ 与 Verilator，各输出一行
  `AUTO_PERF_RESULT {case,backend,status,cycles,seconds,cycles_per_s,verdict}`，
  runner 配对成与 trace-matrix 同构的 rows（MATCH = 双后端 cycles 一致）。
- 任务目录名带 baseline 后缀（`task-<ts>-<branch>-<sha8>[-mt|-backend]--<baseline>`），
  result.json / 状态库 / 队列 / delivery id 也带 baseline；不同 baseline 的同 SHA
  任务互不覆盖。
- 两个后端默认使用 `clang++ -O3`；如显式改用 GCC，PyCircuit 生成代码会额外
  禁用 IPA-SRA，规避该优化导致的错误仿真结果。首次构建时间较长，后续任务可
  复用 ccache。
- 层次化整核生成不再传 `pycc --state-retime`。多数被测 pycc（localize /
  current main）没有该旗标；传 `--state-retime=off` 会在 emit 前被拒。
  `cycle-combine` 默认仍会开 pipeline retime，2 PE 整核上可能再次卡住。
- 飞书使用 Card 2.0 Markdown 表格，一行对应一条 trace/用例，列是
  `用例 / trace`、功能（MATCH/DIFF/ERROR）、两个后端的 cycle/s 和
  `PyCircuit cycle/s / Verilator cycle/s` 倍率；卡片顶部有 `Baseline` 行。
  cycles 和 wall time 仍保存在本地结果与日志中，但不占用飞书表格列；性能值不同
  不算功能不一致。
- **两个后端都有跑通的 trace**、但存在失败或确定性指标不一致时，任务为部分失败（`partial`）；
  若只有一个后端有跑通的 trace（另一个后端整体编译/运行失败），按 `fail` 计而不是 `partial`。卡片会附上
  经过脱敏和限长的错误信息；一侧失败不会阻止另一侧在依赖满足时继续执行。
  clone、pycc 编译等整体失败为 `fail`。矩阵或 clone/fetch/pycc 因本程序时间
  预算被杀掉时为 `timeout`（飞书显示「超时」），与部分失败分开；被杀掉的
  trace 以及其后未开跑的 trace 会列在表里，功能列为 TIMEOUT。
  clone、pycc 编译等整体失败也会附错误日志。
- 每个任务的脱敏后完整命令输出和结果 JSON 保存在日志目录；每个任务开始与结束时
  自动清理超过 `AUTO_PERF_LOG_RETENTION_DAYS` 天的任务目录，并在日志总量超过
  `AUTO_PERF_LOG_MAX_GB`（默认 100 GB）时从最旧的任务开始删除其 `pass_ir/`
  快照，直到回到上限以内（`execution.log` / `result.json` 不参与预算删除）。
  飞书卡片会显示对应本地路径。

## 运行要求

要求 Python 3.10+、git、cmake、ninja、C/C++ 编译器及 LLVM/MLIR 19；program
baseline（rocket）另需 verilator 与 riscv64 交叉 gcc（`AUTO_PERF_RISCV_GCC`）。
群消息接收使用 `lark-channel-sdk`，可在项目根目录执行：

```bash
conda run -n llvm19 python -m pip install -e .
```

## 配置

根目录 `.env` 是程序自动加载的私有配置，已被 `.gitignore` 排除并设置为
`0600`。需要修改飞书地址、轮询周期或 LLVM 路径时直接编辑该文件。

```bash
chmod 600 .env
```

至少填写或确认：

- `AUTO_PERF_FEISHU_APP_ID` / `AUTO_PERF_FEISHU_APP_SECRET`：企业自建应用机器人
  凭据，用于 WebSocket 长连接接收群内 `@` 指令。
- `AUTO_PERF_FEISHU_CHAT_ID`：可选的目标群 ID；未配置时，机器人从收到的第一条
  群指令自动学习并持久保存，结果和 GitHub 更新都发送到该群。
- `AUTO_PERF_POLL_INTERVAL_S`：轮询秒数，默认并推荐当前使用的 30 秒。
- `AUTO_PERF_BASELINES`：baseline registry 路径（默认 `../baselines.yaml`）。
- `AUTO_PERF_BASELINE`：默认执行 baseline；不设时取 registry 的 `default`（当前 rocket）。
  回退私有 trace-matrix：`AUTO_PERF_BASELINE=davinci`。
- `AUTO_PERF_AUTO_BASELINES`：轮询自动入队的 baseline 列表（逗号分隔），
  不设时取 registry 的 `auto`（当前 rocket）。
- `AUTO_PERF_RISCV_GCC`：program baseline 的 riscv64 交叉编译器；未设时依次查
  PATH、`/opt/Xilinx/2026.2/gnu/riscv/lin/bin/` 与宿主 Vitis 路径。
- `DAVINCIOO_ROOT`：davinci baseline 的本地路径；默认按
  `../DavinciOO/DavinciBaseLine` 的工作区布局自动定位（其他 baseline 用 registry 的 root）。
- `AUTO_PERF_LOG_DIR`：任务完整日志目录，默认项目根目录下的 `logs/`。
- `AUTO_PERF_WORK_DIR`：串行任务的固定构建目录，默认
  `~/.cache/auto-perf/work`。
- `AUTO_PERF_LOG_RETENTION_DAYS`：任务日志保留天数，默认 30。
- `AUTO_PERF_LOG_MAX_GB`：日志目录总量上限（GB），默认 100；超出时从最旧任务
  开始删除 `pass_ir/` 快照，设 0 关闭预算控制。
- `AUTO_PERF_MATRIX_BUILD_JOBS`：C++ 与 Verilator 构建并发数，默认使用 CPU
  逻辑核数。
- `AUTO_PERF_DRAIN_CYCLES`：trace 取指结束后的 drain 周期，默认 512。
- `AUTO_PERF_TREG_BITS`：DavinciTop architectural tile register 字段宽度；当前顶层
  固定为 7，配置为其他值会在启动检查时报错。
- `AUTO_PERF_CXX`：C++ model 和 Verilator 使用的 C++ 编译器，默认 `clang++`。
- `AUTO_PERF_CPP_PCH`：C++ 回放是否按模块使用 clang 预编译头，默认打开。设为
  `0` 可关掉。生成始终传 `pycc --cpp-pch`；回放通过 `PYC_REPLAY_PCH` 控制。
- `AUTO_PERF_DUMP_PASS_IR`：每个 pass 的 IR 快照是否落盘，默认关闭。2026-11-25
  起改为 opt-in：开启会让 pycc emit 多花约 30s，每任务另写数 GB。需要 IR 图谱时
  设为 `1`，配合 `AUTO_PERF_DUMP_PASS_IR_PHASE`（before/after/both）与
  `AUTO_PERF_DUMP_PASS_IR_MAX_LINES`（0 = 不截断）。
- `CCACHE_DIR` / `CCACHE_MAXSIZE` / `CCACHE_SLOPPINESS`：跨任务编译器缓存
  （compose 指向宿主机 `~/.cache/auto-perf/ccache`，容量 30G）。生成 C++ 的回放
  编译默认经 ccache，`PYC_REPLAY_CCACHE=0` 可关；pycc 构建靠
  `CMAKE_CXX_COMPILER_LAUNCHER=ccache` 生效。基线设计固定，换 SHA 时只有 codegen
  变了的模块会 miss。
- `AUTO_PERF_TRACE`：可选覆盖。指向单个文件时只测这一条；指向目录时测该目录
  下全部 `*.pto.trace`。未设置时默认测
  `DAVINCIOO_ROOT/model/tests/fixtures/traces/*.pto.trace`。
- `LLVM_DIR`/`MLIR_DIR` 或 `LLVM_CONFIG`：指向 LLVM 19；若
  `llvm-config-19` 已在 `PATH` 中可省略。

检查配置：

```bash
conda run -n llvm19 python main.py --check-config
```

应用机器人需要租户权限 `im:message.group_at_msg:readonly`、
`im:message:send_as_bot`，订阅事件 `im.message.receive_v1`，事件接收方式选择长连接；
修改权限或事件后需要重新发布应用，并把机器人加入目标群。

手动参数（分支/commit 后空格分隔，不设白名单）：`-flag[=值]` 追加到 `pycc --emit=cpp`
（仅 C++，不影响 Verilog 后端），`NAME=值` 作为环境变量传给整个矩阵运行（如
`PYC_THREADS=4`）。参数不经过 shell。带参数任务的分支标签为 `分支 [参数]`，不覆盖原分支基线。

群内指令示例：

```text
@测试机器人 feature/cycle-opt
@测试机器人 测试 a1b2c3d
@测试机器人 test ldz/exp/para-instances-pr --cpp-parallel-instances=4
@测试机器人 历史
@测试机器人 最佳
@测试机器人 状态
@测试机器人 help
```

## 手动运行

```bash
cd /mnt/ldz/pycircuit_projects/auto_perf
conda run --no-capture-output -n llvm19 python main.py
```

按 `Ctrl-C` 停止。程序不监听任何端口，不需要公网 IP、反向代理或回调 URL，
只需要能够主动访问 GitHub 和飞书。日志会显示首次 seed 的分支数量，
以及每轮 changed、deleted 和 queued 数量。

## 测试

```bash
PYTHONPATH=src conda run -n llvm19 python -m unittest discover -s tests -v
```

单元测试不访问 GitHub、飞书，也不执行真实编译。真实端到端验证会消耗较长时间和
大量 CPU/磁盘；可向测试分支 push 后等待下一轮轮询。

## 状态与故障定位

默认数据库为 `~/.local/state/auto-perf/state.sqlite3`。远端分支快照、任务状态
和各分支基线会保留；临时构建不会保留。每个 `logs/task-*` 目录内含
`execution.log` 和 `result.json`，可按飞书卡片中的路径定位。断网或
`git ls-remote` 失败不会覆盖已有快照，下一个 30 秒周期会重试。构建失败阶段会
标记为 clone、fetch、checkout、compile 或 matrix；编译失败时首先检查
LLVM/MLIR 19 路径。双后端阶段进一步区分 `trace-convert`、`cpp-generate`、
`cpp-replay`、`verilog-generate`、`verilator-build` 和 `verilator-replay`。

## 日志目录

任务日志写入容器的 `/workspace/auto_perf_logs/task-*/`，由 compose 绑定挂载到宿主机 `pycircuit-workspace/auto_perf_logs`（普通磁盘，重启不清空；`pyCircuit-monitor` 以只读方式挂载同一目录）。保留策略两层：①超过 `AUTO_PERF_LOG_RETENTION_DAYS`（compose 设 7 天）的任务目录整目录删除；②日志总量超过 `AUTO_PERF_LOG_MAX_GB`（默认 100 GB）时，从最旧任务开始删除其 `pass_ir/` 快照，直到回到上限以内，最新的一个任务目录始终保留。预算删除会在该任务的 `execution.log` 末尾留一条 `log-budget` 记录。旧的 `auto_perf/logs/` 已停止写入。

## 面积测试（异步，解耦）

性能测试全部 PASS 后，runner 会把生成的 Verilog 存入任务日志目录
`area/input.v`，`AreaWorker` 以受控并发（`AUTO_PERF_AREA_MAX_CONCURRENT`，
默认 1）在后台用本地 Yosys/ABC 映射到 Nangate45 开源单元库，解析
`stat.rpt` 的芯片面积与单元数量，并单独发送飞书面积测试卡片；不会阻塞
或影响后续性能测试。依赖安装：`auto_perf/eda/nangate45/scripts/setup.sh`
（Nangate45 Liberty）与 `apt install yosys`。详见
`docs/nangate45-area-test-2026-10-07.md`。


## 三流水线（2026-11-23）

`perf`（主线，所有分支）、`mt`（多线程）、`backend`（Yosys 资源统计 +
Vivado PPA）三条流水线互相独立、各自串行、彼此并行。`mt`/`backend` 由
前端「流水线」页的正则白名单控制：自动轮询与飞书手动指令都按白名单，
Local API 的 `pipelines` 字段可显式强制选择。

- 任务表新增 `pipeline` 列（旧库自动迁移，旧任务归 `perf`）；日志目录
  perf 仍为 `task-<ts>-<branch>-<sha8>`，其余追加 `-mt` / `-backend`。
- 每个流水线使用独立工作目录 `AUTO_PERF_WORK_DIR/<pipeline>`；构建并发由
  `AUTO_PERF_PIPELINE_BUILD_JOBS` 分摊（0 = CPU 核数 / 3）。
- 飞书：三条流水线各发各的卡（多线程 scaling 卡、后端 Yosys+Vivado 卡），
  `历史`/`最佳` 仍只统计 perf。
- 前端 `pyCircuit-monitor` 新增「流水线」页：正则、开关、线程档位、Vivado
  器件/时钟/license/工具检测；监控台支持按流水线过滤与三种详情视图。
- 配置接口（:8790）：`GET/PUT /api/pipelines`、`POST /api/pipelines/probe`；
  监控台经 `/api/autoperf/pipelines*` 代理。

### backend 流水线

生成 Verilog 后当前只跑 **Yosys 资源统计**（`read_verilog → hierarchy → proc →
memory_collect → stat -json`）：总 cells、DFF、`$mem_v2`、wire bits 与
cell 类型分布；可选 Nangate45 面积（`AUTO_PERF_YOSYS_AREA`，默认关，
42MB 全核上很慢）。

Vivado 综合暂时停用：full core 的 BRAM/DSP 超过当前安装的所有器件，
`synth_design` 会跑数小时且拿不到报告。代码里保留了 Vivado 路径，
以后换更大器件或缩小 top 时可以恢复。生成的 Verilog 仍用 1R1W 等价模板
替换 `pyc_sync_mem_nm.v`。

容器需要只读挂载 `/opt/Xilinx` 与 `~/.Xilinx/licenses`，并用 `mac_address`
固定 node-locked license 的 MAC；Vivado 启动还依赖 X11 库与
`en_US.UTF-8` locale（见 `Dockerfile`）。license 未就绪时后端任务标记为
`stage=tool-unavailable`，不影响其余流水线。
