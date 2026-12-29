# pyCircuit-monitor

pyCircuit 的测试监控台与性能提测平台。**单体仓库、单容器**：

- `monitor/` —— Python 后端（FastAPI）：执行测试、SQLite 存储、HTTP API、静态托管前端；
- `frontend/` —— React + Vite 监控台（监控台 / 最佳 / 运行配置 / 代码对比 / IR 图谱 五页）；
- `baselines/` —— 两个测试基准数据树 + 注册表 + 统一 Makefile 入口（见 `baselines/README.md`）；
- `deploy/` —— 镜像与编排（单服务，宿主 **:4173** → 容器 :8000）。

旧 Node 中间件（`server/`）与旧 Python runner（`auto_perf/`）已删除，需要时从 git
历史（master 分支）恢复。

## 本地开发

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
MONITOR_TASKS_DIR=../auto_perf_logs .venv/bin/python -m monitor.cli import-legacy  # 导入历史任务（幂等）
MONITOR_TASKS_DIR=../auto_perf_logs .venv/bin/python -m monitor.cli serve          # http://127.0.0.1:8000

cd frontend && npm install && npm run dev   # 前端 dev，/api 代理到 :8000
.venv/bin/python -m pytest tests            # 测试
```

## 提测

三个入口共用同一条队列（SQLite），流水线内串行：

- **网页**：监控台「手动提测」——分支 / SHA 或上传打包目录（zip/tar）；
- **HTTP**：`POST /api/v1/tasks {"commit": "..."}` 或 `{"upload_id": "..."}`；
- **飞书**：`@机器人 + 分支名 / ≥7 位 SHA` 入队；任务完成后自动发结果卡片。

`params` 手动参数与飞书同语法：`-旗标[=值]` 透传 pycc，`NAME=值` 作为运行期环境变量。
完整路由见 `docs/api-routes.md`，契约说明见 `docs/architecture.md`。

## 运行配置

「运行配置」页管理生成参数（C++）与流水线开关；配置存 SQLite，带 revision 乐观锁。

## 部署

```bash
# baselines/ 下准备两棵数据树（见 baselines/README.md）与 baselines.yaml
cp deploy/monitor.env.example deploy/monitor.env   # 填飞书凭据等（不入库）
docker build -f deploy/Dockerfile -t pycircuit-monitor:exec .
docker compose -f deploy/compose.yaml up -d        # 宿主 :4173
```

镜像基于带工具链的 runner 镜像（LLVM/MLIR、Verilator、RISC-V gcc），只叠加
`monitor/` 与前端产物；任务日志与状态库经挂载持久化。

## 数据与保留策略

- SQLite（`MONITOR_STATE_DB`）是唯一事实源：任务、用例、指标、产物登记、配置。
- 文件只存大对象：`MONITOR_TASKS_DIR` 下每个任务一个目录（execution.log / result.json /
  生成 C++ 快照 / pass IR）。
- 超过 `MONITOR_LOG_RETENTION_DAYS`（默认 7 天）或总容量上限时，从最旧任务开始清理。
- 旧部署的 `auto_perf_logs` 目录可用 `import-legacy` 一次性导入（幂等）。

## 第三方声明

仓库内改编自第三方软件的部分及其许可见 `THIRD_PARTY_NOTICES.md`（当前：主页 PR 状态图标改编自
MIT 许可的 DeepSeek Harness forge 插件）。

## 飞书

- 凭据：`AUTO_PERF_FEISHU_APP_ID / AUTO_PERF_FEISHU_APP_SECRET`；目标群
  `feishu_chat_id`（存在 SQLite settings，或环境变量 `AUTO_PERF_FEISHU_CHAT_ID`）。
- 任务完成自动发结果卡片；`MONITOR_FEISHU_BOT=1` 开启 @机器人 命令
  （分支名提测 / `历史` / `最佳` / `状态`）。
- `MONITOR_FEISHU_DRY_RUN=1` 只记事件不发送。
