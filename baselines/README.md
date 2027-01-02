# baselines/ —— 测试基准数据树与统一调用入口

本目录收纳测试基准（两棵数据树为 monitor 仓库的子目录，不入 git，见 `.gitignore`；`rocket-essent/` 入库）：

| 目录 | 内容 | 来源 |
|---|---|---|
| `pyCircuitBaseline/` | 公开 CPU baseline 库（fir2pyc 生成的 Rocket TestHarness + imported BOOM） | `git clone` 独立仓库（registry id: `rocket`、`boom`） |
| `DavinciBaseLine/` | 私有 baseline 数据树（模型 / traces / 对拍脚本） | 手工放置（registry id: `davinci`） |
| `rocket-essent/` | 入库的小目录（非数据树）：ESSENT 论文 demo 的 Rocket 设计（rocket-chip `3aa01f8`，FIRRTL 1.1.0），复用 `pyCircuitBaseline` 的 fir2pyc 流水线跑同样六个软件负载 | 本仓库（registry id: `rocket-essent`，与 `rocket`、`davinci` 并列） |

## boom：imported BOOM

与 `rocket` 并列的 baseline，跑与 `rocket` 相同的六个软件负载（dhrystone、coremark、mm、multiply、qsort、median）。

- **入口**：`pyCircuitBaseline/flows/scripts/run_boom_bench_case.sh --bench <name> --with-chisel`，它转给
  `rocket` 的 `run_rocket_bench_case.sh`，输出相同的 `AUTO_PERF_RESULT`（pyCircuit C++、pyCircuit Verilog
  与 firtool/Verilator 参考）。
- **设计**：上游 rocket-chip `TestHarness` 加一个 MediumBOOM 核，系统外围与 `rocket` 相同；
  `pyCircuitBaseline` 从源码生成 FIRRTL（`make boom-fir`，需 JDK 17 与 mill；`ROCKET_CHIP_DIR`
  可指定已有的 rocket-chip 检出），结果按 `pyCircuitBaseline/designs/boom/spec.json` 校验。
- **fir2pyc**：取 `pyCircuitBaseline` 的 `flows/fir2pyc` 子模块（CISArch/fir2pyc main，含 PR #61、#62）。
- **数据树**：`pyCircuitBaseline/` 须检出含 CISArch/pyCircuitBaseline PR #10 的提交，并初始化
  `designs/boom/riscv-boom` 子模块。
- **耗时**：pyCircuit C++ 模型 7.6–15.6 kcycles/s，五个 case 在 60 秒预算内跑完，coremark 只报告已到达的
  拍数（`completed: false`，与 `rocket` 相同）；首个任务生成设计并编译三个模型约 25 分钟（随 pycc
  版本变化），之后的任务复用模型，`timeout_s` 取 10800。

## rocket-essent：ESSENT 同款设计

与 `rocket`、`davinci` 并列的第三个 baseline：设计取自 ESSENT 论文 demo（`ucsc-vama/essent-rocket-demo`），
rocket-chip `3aa01f8`、Chisel 3.5.6、FIRRTL 1.1.0（`rocket` 用的是 052ab7b / Chisel 6.7.0 / FIRRTL 3.3.0，二者不是同一份设计）。

- **FIR 一个字节不改**：`ROCKET_ESSENT_FIR` 指向 ESSENT demo 生成的 `freechips.rocketchip.system.DefaultConfig.fir`，sha256 由
  `rocket-essent/spec.json` 校验。
- **复用原流水线**：`rocket-essent/run_case.sh` 只设置 `ROCKET_FIR`（覆盖 `monitor.env` 里指向基线 FIR 的全局值）与
  `ROCKET_SPEC`，然后调 `pyCircuitBaseline/flows/scripts/run_rocket_bench_case.sh`；driver、Verilator tb、镜像与 `rocket` 完全相同。
- **依赖的上游改动**（须先于本仓 bump 推送）：`CISArch/fir2pyc` 把字面量下标的 `firrtl.subaccess` 折成 `subindex`（否则 1.x FIR 报
  `bad index [0] at sectored_entries[0].valid`）；`pyCircuitBaseline` 的 `rocket_bench_fir` 同时认 `0h…` 与 `"h…"` 两种字面量写法，并新增
  `ROCKET_SPEC` 覆盖项。
- 不带 `--with-chisel`：1.1.0 FIR 不走 firtool 的 Chisel 参考后端。

## 配置文件

- `baselines.yaml` —— **实际生效**的注册表（gitignore，按本机部署修改）。
- `baselines.yaml.example` —— 入库模板；新机器上复制为 `baselines.yaml`。
- `options.yaml` —— **统一优化选项**（入库）：生成 / 编译 / 运行三类，所有 baseline 共用；
  `overrides:` 段表达 per-baseline 差异。覆盖顺序：
  任务 knobs.options > SQLite `options` 设置（控制台可改）> 本文件 defaults > overrides。
  monitor 在任务执行前翻译为 `PYC_OPT_*` 环境变量注入脚本（davinci 另生成
  `PYC_CPP_PARAMS` JSON，`build_pycircuit_module` 零改动消费）。

字段说明见模板内注释。后端启动时把它同步进 SQLite `baselines` 表
（`monitor/store/registry_sync.py`），容器内挂载点为
`/app/baselines/pyCircuitBaseline` 与 `/app/baselines/DavinciBaseLine`（均只读，
任务执行时由引擎把 `stage_paths` 切片复制进可写工作区）。

## Makefile：统一调用入口

所有手工/自动化调用都从本目录的 Makefile 进，不直接记各仓库的脚本路径：

```bash
make list                     # 列出 baseline 与用例
make check                    # 前置条件自检（pycc / riscv-gcc / verilator …）
make rocket-dhrystone         # Rocket Dhrystone 双后端（默认 DHRY_RUNS=1000）
make rocket-bench BENCH=coremark
make davinci-align TRACE=model/tests/fixtures/traces/xxx.pto.trace
make clean                    # 清掉 work/
```

可覆盖变量（环境变量或 `Makefile.local`，后者不入库）：

```bash
PYCIRCUIT=../../pyCircuit-bits-fastpath make rocket-dhrystone
make rocket-dhrystone LOGIC_DEPTH=2048        # 覆盖生成逻辑深度
make rocket-bench BENCH=mm CXX_OPT=-O2
```

Makefile 把这些变量导出为同一组 `PYC_OPT_*` 环境变量，与网页/飞书提测的
选项覆盖走同一条生效路径。

默认值自动探测：`PYCIRCUIT` 依次找工作区下 `pyCircuit-bits-fastpath` /
`pyCircuit-dev` / `pyCircuit`（取第一个存在者）；`RISCV_GCC` 找容器路径
`/opt/Xilinx/...` 或宿主 `~/Xilinx/...`。

工作副本与产物统一落在 `work/`（已 gitignore）：每次调用先把 baseline 的
可执行切片复制到 `work/rocket/`，再在副本里跑（脚本以自身位置推导仓库根，
且需要写 `.pycircuit_out`，不能在只读数据树上直接跑）。

## 子模块工作流（重要）

两棵数据树是本仓库的 **git submodule**：

- `pyCircuitBaseline` → `CISArch/pyCircuitBaseline`（分支 `ldz/feat/rv32-benchmarks`）
- `DavinciBaseLine` → `CISArch/DavinciBaseLine`（私有，分支 `ldz/feat/auto-perf-pipelines`；自带嵌套子模块 `toolchains/*`）

**铁律：子模块先推，父仓 bump 跟随，两边都要推。**

```bash
# 1) 在子模块里正常提交并推送
cd baselines/pyCircuitBaseline && git push origin HEAD

# 2) 回到 baselines/ 登记新 SHA 并推送父仓
make parent-bump

# 拉取他人更新（本地 tip 前进后同样 make parent-bump）
make submodules-update
```

新机器克隆：`git clone --recurse-submodules`，或
`git submodule update --init --recursive`（DavinciBaseLine 需 SSH key，其嵌套
子模块 `toolchains/*` 用 `--recursive` 一并拉取）。

## 与后端的关系

- 自动提测（网页 / 飞书 / HTTP）走 `baselines.yaml` + 后端执行器，
  与 Makefile 共用同一批底层脚本（`run_rocket_bench_case.sh` 等）。
- Makefile 是人工 / CI 的批量与本地调试入口；两者互不干扰。