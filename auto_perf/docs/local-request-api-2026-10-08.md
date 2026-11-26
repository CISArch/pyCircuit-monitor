# AutoPerf 本地测试请求接入（2026-10-08）

## 功能

- HTTP 接口提交本机 pyCircuit 路径的测试请求，与飞书任务共用同一条
  SQLite 排队链路，单 Worker 串行执行。
- 不从 GitHub 拉取：直接复制请求方路径到隔离工作区后构建、跑对齐矩阵。
- 测试结束后把结构化结果 POST 回请求方的 callback_url；PASS 触发的
  面积测试完成后追加一次 kind=area 的回调。
- 本地任务不发飞书卡片（结果只走回调）；飞书任务行为不变。

## 接口（默认 0.0.0.0:8790）

- `POST /api/tasks`：`{"pycircuit_path", "callback_url", "branch_label"?}`
  → `{"task_id", "queued"}`；`task_id` 形如 `local:<uuid>`。
- `GET /api/tasks/<task_id>`：任务状态与完整 result。
- `GET /api/health`：存活 + 各状态任务计数。
- 鉴权：设置 `AUTO_PERF_HTTP_TOKEN` 后需请求头 `X-Auto-Perf-Token`。

## 配置

- `AUTO_PERF_HTTP_ENABLED`（默认开）、`AUTO_PERF_HTTP_PORT`（默认 8790）、
  `AUTO_PERF_HTTP_BIND`（默认 0.0.0.0）、`AUTO_PERF_HTTP_TOKEN`（默认空=不鉴权）。
- `AUTO_PERF_LOCAL_ROOTS`（默认 `/opt/DavinciBaseLine:/home/ubuntu/requests`）：
  允许的路径白名单，请求路径必须位于其中且包含 `compiler/frontend`。

## 实现

- `store.py`：`local_requests` 表（delivery_id/local_path/branch_label/
  callback_url/callback_error）+ `enqueue_local`/`local_request`/
  `record_callback_error`；`claim` LEFT JOIN 带出 `local_path`/`callback_url`。
- `runner.py`：local 分支跳过 clone/fetch/checkout，`_copy_local_source`
  复制（忽略 .git 等）到工作区后走原有构建与矩阵；结果带
  `source=local`、`local_path`、`local_copy_seconds`。
- `callback.py`：`post_callback` 3 次指数退避，失败写入
  `local_requests.callback_error`。
- `http_api.py`：标准库 `ThreadingHTTPServer`，零新依赖；提交时校验
  白名单与 pyCircuit 树结构，sha 取 `git rev-parse HEAD` 或内容指纹。
- `worker.py`：`callback_url` 非空的任务走 `_deliver_callback`；面积任务
  携带 delivery_id/callback_url，完成后 `AreaWorker._notify` 回调。
- compose：映射 8790 端口，挂载 `~/auto-perf-requests:/home/ubuntu/requests`。

## 使用示例

```bash
# 宿主机上：把代码放到 ~/auto-perf-requests/my-pyc 或引用 DavinciBaseLine 内路径
curl -X POST http://127.0.0.1:8790/api/tasks \
  -H "Content-Type: application/json" \
  -d '{"pycircuit_path":"/home/ubuntu/requests/my-pyc",
       "callback_url":"http://192.168.1.20:9000/done"}'
# -> {"task_id":"local:...","queued":true}
# 完成后请求方收到 POST：{"task_id","branch","sha","kind":"perf","status","result"}
```

## 验证

- 单元测试 78 个全过（store 往返、回调重试、API 提交/查询/白名单、
  worker 回调分发与飞书跳过）。
- 容器内冒烟：提交 `~/auto-perf-requests` 下最小树 → 排队 → 复制 →
  构建失败（预期）→ 终态可查；路径白名单拒绝 `/tmp`。
