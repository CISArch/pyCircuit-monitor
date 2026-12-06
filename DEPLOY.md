# 部署记录

## 当前形态（2026-11-26 起：单仓库单版本）

monitor（:4173）与 runner（:8790）同仓库部署，容器名沿用 `pycircuit-monitor` /
`auto-perf-v2`，镜像 `pycircuit-monitor:latest` / `auto-perf-v2:latest`。
原 `pyCircuit-monitor-v2` 目录已并回本仓库并删除；更早的旧 runner 容器
`auto-perf`（源码在 DavinciBaseLine/auto_perf）已停止并移除，不保留回滚。

```bash
# 监控台 :4173
docker compose up -d --build

# runner :8790（需要 auto_perf/.env 与 baselines.yaml，均不入库）
docker compose -f compose.auto-perf.yaml up -d --build

# 验证
curl -s http://127.0.0.1:4173/api/autoperf/tasks | head -c 200
curl -s http://127.0.0.1:8790/api/health
curl -s http://127.0.0.1:8790/api/baselines
docker logs --tail 30 auto-perf-v2
```

注意：

- runner 与状态库 `~/.local/state/auto-perf`、日志目录 `auto_perf_logs` 强绑定，
  **不要同时启动两个 runner 容器**（会互相抢任务）。
- 历史：2026-11-24 00:16 起 runner 重构版接管 8790（当时队列恰为空，并用本地
  `v4-ctl-serial-1674ed05` 跑过一次 34 trace 验证：pass、34/34 MATCH、baseline=davinci）；
  2026-11-26 起 4173 监控台镜像也切换为本仓库（多 baseline + 参数列 + 代码对比页）。
- 重构版不再设置 `DAVINCIOO_ROOT`（旧环境变量只作兼容回退），baseline 解析走
  `AUTO_PERF_BASELINES`（/app/baselines.yaml）。
- 默认 baseline 为 `rocket`：compose 需挂载
  `pyCircuitBaseline:/app/baselines/rocket:ro`，并设置
  `AUTO_PERF_BASELINE/AUTO_PERF_AUTO_BASELINES=rocket` 与
  `AUTO_PERF_RISCV_GCC=/opt/Xilinx/2026.2/gnu/riscv/lin/bin/riscv64-unknown-elf-gcc`；
  临时回退私有 baseline 用 `AUTO_PERF_BASELINE=davinci`。
