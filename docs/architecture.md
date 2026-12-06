# 单体化架构：monitor 后端 + frontend

目标：一个仓库、一个 Python 后端（执行测试 + 存储 + HTTP API）、一个前端（只做交互）。
P0 阶段只搬运行边界，不改测试语义；baseline 执行器的对外契约留到下一轮。

## 目录

~~~text
pyCircuit-monitor/
├── pyproject.toml          # 只打包 monitor/
├── monitor/                # Python 后端
│   ├── app.py              # FastAPI 工厂：路由、SPA 托管、app.state
│   ├── settings.py         # 环境变量 → Settings（data_dir/state_db/tasks_dir）
│   ├── cli.py              # monitor serve | init-db | import-legacy
│   ├── domain/models.py    # ResultDoc / CaseResult / BackendResult
│   ├── store/              # schema.sql、db.py、repo.py、importer.py
│   ├── api/                # health/tasks/logs/stats/admin/cpp/ir/artifacts
│   ├── engine/             # 调度与执行（搬迁自 auto_perf/src/auto_perf）
│   └── integrations/       # github 轮询、飞书、回调
├── frontend/               # React + Vite，dev 代理 /api → :8000
├── deploy/                 # Dockerfile、compose
├── tests/                  # pytest
├── data/                   # 运行时：state.db + tasks/<id>/
└── docs/                   # 本文档 + api-routes.md
~~~

## 运行时

单进程：uvicorn 托管 FastAPI。进程内三件事：HTTP、调度器（perf/mt/backend 各一协程）、
后台池（area/回调）。执行通过子进程调用 baseline 脚本，不阻塞事件循环。

## 数据

SQLite 是唯一事实源：tasks / cases / case_backends / case_metrics / artifacts /
events / baselines / pipeline_config / settings / remote_refs。
文件只存大对象：data/tasks/<task_id>/{execution.log,result.json,cpp/,pass_ir/,area/}。
读接口一律查库 + 按字节区间读文件；不再扫目录推断任务。

## 兼容

旧数据用 monitor import-legacy 导入（幂等）。部署时把 MONITOR_TASKS_DIR 指向历史日志根
（如 /data/auto_perf_logs）即可让旧任务直接可见；新任务写入同一目录。
P1 期间 /api/autoperf/* 与 8790 保留，前端切到 /api/v1 后再删。

## 阶段

- P0（已完成）：骨架 + 读接口 + 前端搬入 + 单镜像部署文件；历史任务导入 SQLite。
- P1（已完成）：`POST /api/v1/tasks` + 进程内 Scheduler + 旧 engine（`AUTO_PERF_*` 由 Settings 注入）；
  66 测试通过，并在 auto-perf-v2 镜像里真实跑通 rocket 六 case（全 MATCH，compile 20s / matrix 65s）。
- P2（已上线，2026-12-05）：执行镜像 = `auto-perf-v2:latest` + `monitor/` + `frontend/dist`；宿主 :4173 由新服务提供，
  Scheduler、分支 Watcher、飞书卡片（`engine/notify.py`）与 @机器人命令（`integrations/repo_store.py` 适配 Repo）均已接线；
  提测支持分支/SHA 与打包上传（`api/uploads.py` → `data/uploads/<id>/tree`，任务按 local 源复制后重建 pycc）；
  优化选项统一管理：`baselines/options.yaml`（defaults + per-baseline overrides）→
  `engine/options.py` 翻译为 `PYC_OPT_*` env 注入两端脚本（davinci 另生成
  `PYC_CPP_PARAMS`），覆盖链为 knobs.options > SQLite options 设置 > yaml；
- 简化（2026-12-06）：`baselines/` 收纳两棵数据树 + 注册表 + Makefile 统一入口（容器只读挂载）；本地路径提测移除；
  旧栈删除——`auto_perf/`、`server/`、`docker/`、根 `scripts/`、`dist/` 与旧 compose，编排收敛为
  `deploy/compose.yaml` + `deploy/Dockerfile`（运行环境 `deploy/monitor.env`，不入库）。area 后台池未接（原生产亦关闭）。
- P3：baseline harness 契约（可选）。
