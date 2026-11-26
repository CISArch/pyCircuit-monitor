# auto_perf 三流水线设计与运维（2026-11-23）

## 目标

一条分支变更（或一次手动提测）按策略产生 1~3 个独立任务：

| 流水线 | 触发 | 内容 | 卡片 |
|---|---|---|---|
| `perf` | 所有分支 | 双后端吞吐矩阵（原逻辑不变） | 性能卡 |
| `mt` | 正则白名单命中 | 每档池宽 `--cpp-parallel-instances`（1=串行基线 / 0=auto / N=固定 N 路池）**重新生成重建** + 全 trace replay，与 Verilator 对拍；最佳档=逐 trace 加速比的几何平均 | 多线程 scaling 卡 |
| `backend` | 正则白名单命中 | 生成 Verilog → Yosys 资源 → Vivado synth PPA | Yosys+Vivado 卡 |

三条流水线各自排队、各自串行，彼此并行；worker 线程名
`auto-perf-worker-<pipeline>`，工作目录 `AUTO_PERF_WORK_DIR/<pipeline>`。

## 任务与目录

- `tasks.pipeline` 列：`perf`（默认）/ `mt` / `backend`，旧库启动时自动
  `ALTER TABLE` 补齐，旧行归 `perf`。
- delivery id：perf 保持原格式；其余追加 `:mt` / `:backend`。
- 日志目录：perf 保持 `task-<UTCts>-<branch>-<sha8>`；其余为
  `task-<UTCts>-<branch>-<sha8>-<pipeline>`。
- `result.json` 顶层新增 `pipeline`；perf 的 `rows` 结构不变。

## 配置

存储在机器人 SQLite `settings` 表（键 `pipeline:mt` / `pipeline:backend`），
通过 `GET/PUT /api/pipelines` 读写；env 只在首次启动时作为种子。

```json
{
  "enabled": true,
  "patterns": ["^zzj/"],
  "threads": [1, 2, 4, 8],
  "timeout_s": 7200
}
```

```json
{
  "enabled": false,
  "patterns": [],
  "part": "xcku5p-ffva676-2-e",
  "clock_ns": 10.0,
  "top": "v5_superscalar_v5_core",
  "directive": "default",
  "timeout_s": 14400,
  "max_threads": 8,
  "vivado_bin": "/opt/Xilinx/2026.2/Vivado/bin/vivado",
  "license_file": "/home/ubuntu/.Xilinx/licenses/Xilinx.lic",
  "yosys_bin": "yosys",
  "yosys_timeout_s": 3600,
  "yosys_area": false,
  "yosys_area_timeout_s": 7200,
  "synth_only": true
}
```

- 正则按 `re.search` 作用于分支名；空列表 = 永不命中；`enabled=false` 关闭。
- `yosys_bin` 置空 = 关闭 Yosys 资源统计（前端开关即此语义）。
- `clock_ns` 同时写入 `constraints.xdc` 的 `create_clock -period`。

## HTTP API

- `GET /api/health`：`counts`、`counts_by_pipeline`、`tools.backend`。
- `GET /api/pipelines`：`{revision, pipelines:{perf, mt, backend}, tools}`。
- `PUT /api/pipelines`：`{expected_revision?, pipelines:{mt, backend}}`；
  校验失败 400，revision 冲突 409。
- `POST /api/pipelines/probe`：`{"pipeline":"backend"}`，检查 Yosys 版本并跑
  一个极小 Vivado `synth_design` 验证 license（结果缓存 10 分钟）。
- `POST /api/tasks`：新增 `pipelines`（`"auto"` 或显式子集，显式即强制）。

## 后端实现要点

### Yosys

```text
read_verilog -sv -Iincludes ./input.v
hierarchy -check -top <top>
proc
memory_collect
tee -o yosys/stat.json stat -json
```

实测 42MB 全核约 **68 秒 / 4.3 GB**（Yosys 0.52；`stat -json` 自带
`design` 汇总块，无需 flatten）；`memory -nomap` 与 Nangate45 面积流超过
20 分钟未完成，故面积默认关闭。

### Vivado

- `read_verilog` 不接受 `-I`/`-D`：include 用
  `set_property include_dirs`，`SYNTHESIS` 用 `input.v` 首行 `` `define ``。
- 约束用 `read_xdc` 在 `synth_design` 之前。
- 生成的 Verilog 中 `pyc_sync_mem_nm` 的 `mem[addr][slice]` 被 Vivado 拒绝
  （`Synth 8-2599`）。所有实例均为 1R1W 时，用
  `src/auto_perf/vivado_templates/pyc_sync_mem_nm_1r1w.v` 替换副本（语义
  等价：临时字合并后整字写入），并在 `backend/patches.log` 记录；其他端口
  组合以 `unsupported-template` 失败。
- 全核 `synth_design -rtl` 实测约 6 分钟 / 15 GB；全量 synth 预计小时级，
  默认 `AUTO_PERF_BACKEND_TIMEOUT_S=14400`。

### 容器

- 只读挂载 `/home/lidongzhe/Xilinx` 与 `~/.Xilinx/licenses`。
- node-locked license：`mac_address: 90:5a:08:bc:d9:b9`（对应 hostid
  `905a08bcd9b9`）；如实际 checkout 失败，回退 `network_mode: host`。
- Vivado 启动需要 X11 库与 `en_US.UTF-8`；Dockerfile 已安装并
  `locale-gen`。

## 故障定位

| 现象 | 排查 |
|---|---|
| `stage=feature-unavailable`（mt） | 该提交的 pycc 不支持 `--cpp-parallel-instances` |
| `stage=tool-unavailable`（backend） | license 未就绪/不匹配，先跑 probe |
| `stage=unsupported-template` | 设计使用了非 1R1W `pyc_sync_mem_nm` |
| `stage=vivado` | 看 `backend/vivado/vivado.log` 与 `util.rpt`/`timing.rpt` |
| 前端排队行没有 pipeline | 旧状态库缺列；重启机器人自动迁移 |

## 回退

- 前端关闭 mt/backend 的 enabled 即只跑 perf。
- 彻底回退单流水线：保持 `pipeline:mt`/`pipeline:backend` 的
  `enabled=false`（或清空正则），perf 行为与旧版本一致。
