# AutoPerf 本地测试请求使用说明（Agent 入口）

> 交给自动化 Agent 的最小可用说明。读这一份即可提交测试、查询进度、
> 接收结果；更多背景见文末链接。

## 这是什么

AutoPerf 是一个跑在 Docker 容器（容器名 `auto-perf`）里的性能/面积测试
机器人。它监听 HTTP 端口 **8790**，接受"指定本机 pyCircuit 路径"的测试
请求；请求与飞书命令产生的任务共用同一条排队链路，串行执行，结束后把
结构化结果 POST 回你提供的 callback URL。

## 提交前准备

1. 你的 pyCircuit 代码目录必须位于容器可见的允许根下，当前白名单：
   - `/home/ubuntu/requests/...`（宿主机 `~/auto-perf-requests/...`）
   - `/opt/DavinciBaseLine/...`（宿主机 `/home/ldz/DavinciBaseLine/...`）
   目录必须包含 `compiler/frontend/`（即一棵 pyCircuit 树）。
2. 记得准备一个能接收 POST 的回调服务（也可以不准备，改用轮询查询）。

## 提交测试

```bash
curl -X POST http://127.0.0.1:8790/api/tasks \
  -H "Content-Type: application/json" \
  -d '{"pycircuit_path": "/home/ubuntu/requests/my-pyc",
       "callback_url": "http://<你的IP>:<端口>/on-done",
       "branch_label": "my-experiment",
       "pipelines": ["perf", "mt"]}'
# => {"task_id": "local:<uuid>", "queued": true,
#     "tasks": [{"pipeline": "perf", "task_id": "local:<uuid>"},
#               {"pipeline": "mt", "task_id": "local:<uuid>:mt"}]}
```

### 方式二：按分支名 / commit hash 触发（代码在 GitHub 上，无需本地目录）

```bash
curl -X POST http://127.0.0.1:8790/api/tasks \
  -H "Content-Type: application/json" \
  -d '{"commit": "zxy/feat/cycle-combine",
       "callback_url": "http://<你的IP>:<端口>/on-done"}'
# => {"task_id":"local:<uuid>","queued":true,
#     "branch":"zxy/feat/cycle-combine","sha":"<完整40位sha>"}
```

- `commit` 接受**完整分支名**或**至少 7 位的 commit hash 前缀**；
- 机器人会对 GitHub 上的 CISArch/pycircuit 做 clone + checkout 指定 SHA 后执行
  同一套性能测试（本地路径任务则是复制目录执行，不走 GitHub）；
- 结果回调格式完全相同；PASS 后照常触发面积测试（当前面积已临时关闭）；
- 解析失败（分支不存在 / hash 不唯一）返回 400 与原因。
- `baseline` 选填：不设时取 registry 的 `default`（当前 `rocket`，program baseline）。
  program baseline 只支持 `perf`，显式选择 `mt`/`backend` 返回 400；不同 baseline
  的任务目录、结果与分支基线互相独立。

- `pycircuit_path` 必填：容器内视角的本机 pyCircuit 路径。
- `callback_url` 必填：完成后接收结果的 HTTP 端点。
- `branch_label` 选填：展示用名称，默认 `local:<目录名>`。
- `pipelines` 选填：`"auto"`（默认，按前端配置的正则白名单决定是否加跑
  多线程/后端综合；program baseline 会被收窄为 perf）或显式数组
  （`["perf","mt","backend"]` 的任意子集，**强制**执行、绕过白名单与 enabled 开关；
  与所选 baseline 不兼容时返回 400）。
- `params` 选填：手动参数，语法与飞书手动指令一致，两种形态：
  - 字符串：空格分隔的 token，`-旗标[=值]` 透传给 pycc 的 C++ 生成，
    `NAME=值` 作为矩阵运行（生成 + replay）的环境变量，例如
    `"params": "--cpp-parallel-instances=2 PYC_THREADS=4"`；
  - 对象：`{"pycc_args": ["--cpp-parallel-instances=2"], "env": {"PYC_THREADS": "4"}}`。
  带参数的任务分支标签会追加 ` [参数]` 后缀（与飞书手动指令同规则），
  因此**不会覆盖**无参数任务的分支基线；参数原样记录在 result.json 的
  `result.params`（`{pycc_args, env}`，不含 baseline）与 execution.log 头部
  `params=` 行，监控台历史列表与任务详情页会展示该字段。格式非法返回 400。
- 三条流水线互相独立、并行执行；同一请求会返回 `tasks` 数组，每个元素
  对应一条流水线的 task_id。顶层 `task_id` 优先取 perf（未选 perf 时取
  第一个）。
- 单条流水线内部串行；`GET /api/health` 的 `counts_by_pipeline` 可查看
  各流水线积压。

## 生成参数（C++）

私有 baseline 生成 C++ 的 pycc 参数（层级/内联/逻辑深度/编译预算/分片/PCH）默认值见
`config.CPP_PARAM_DEFAULTS`。控制台「流水线」页的「生成参数（C++）」一行输入与下面两个
接口读写同一份设置，保存后**下一条任务生效**：

```bash
curl http://127.0.0.1:8790/api/settings
# => {"cpp_params":{"hierarchy":"flatten","noinline":true,"logic_depth":65535,
#     "compile_budget":false,"split":"module","pch":true,
#     "shard_threshold_lines":1000,"shard_threshold_bytes":4194304,
#     "shard_max_ast_nodes":5000},
#     "cpp_params_default":{...},"cpp_params_source":"default"}

# 保留模块边界并调小分片 AST 节点预算（只影响生成的 C++）
curl -X PUT http://127.0.0.1:8790/api/settings \
  -H "Content-Type: application/json" \
  -d '{"cpp_params":{"hierarchy":"hierarchical","shard_max_ast_nodes":2000}}'
```

未给出的字段沿用默认值；`hierarchy` 只接受 `flatten|hierarchical`、`split` 只接受
`module|none`，数值须非负，其余返回 400。`AUTO_PERF_CPP_PARAMS`（JSON）给进程默认值，
单次测试可在提测参数里用 `PYC_CPP_HIERARCHY=…` 覆盖层级模式。

## 查询进度 / 结果

```bash
curl http://127.0.0.1:8790/api/tasks/local:<uuid>
# => {"id":..,"status":"pending|running|pass|partial|fail|timeout",
#     "result": { ... 完整结构化结果 ... }}
```

`result` 关键字段：`pipeline`、`status`、`rows[]`（每个 trace 的双后端比较，含
`cycles_per_s`/`verilator_cycles_per_s`/`error`）、`compile_seconds`、
`matrix_seconds`、`total_seconds`、`local_log_dir`（本机日志目录，任务日志统一在
`/tmp/auto_perf_logs/task-*/`）、`source: "local"`；提测带 `params` 时另有
`result.params`（`{pycc_args, env}`）记录本次测试携带的手动参数。

- `mt`：`result.mt = {threads, baseline_threads, best_threads, best_speedup, runs[]}`，
  每个 run 含该线程档的 rows（`threads`/`speedup`/`cycles_per_s`）。
- `backend`：`result.backend = {tool_versions, part, clock_ns, top, synth_only,
  yosys:{status,stat,area,...}, vivado:{status,utilization,timing,...}}`；
  license 未就绪时 `status=fail, stage="tool-unavailable"`。

## 接收结果（回调）

任务结束时你会收到一次 `POST`：

```json
{
  "task_id": "local:<uuid>",
  "branch": "my-experiment",
  "sha": "<git HEAD 或内容指纹>",
  "kind": "perf",
  "status": "pass",
  "result": { ...同上... }
}
```

- 回调带 3 次指数退避重试；仍失败会记录在任务的 `callback_error`，
  你随时可用 GET 接口兜底查询。
- `kind` 等于流水线名：`"perf"` / `"mt"` / `"backend"`。
- Yosys/Nangate45 面积综合保留为独立 `area_worker`（当前 `AUTO_PERF_AREA_ENABLED=0`，
  不再作为 perf 的自动后续）；后端资源/PPA 由 `backend` 流水线单独输出
  （`result.backend.yosys` 与 `result.backend.vivado`）。
- 回调请求头 `Content-Type: application/json`；请回 2xx 表示接收成功。

## 判定语义

- `pass`：所有 trace 双后端（PyCircuit/Verilator）全部一致通过；
- `partial`：两个后端**都有**跑通的 trace，但存在失败/指标不一致；
- `fail`：只有一个后端有跑通的 trace（另一个整体失败），或两个后端都没跑通；
- `timeout`：矩阵超时；
- 面积测试只对 perf 全 PASS 的任务触发，失败/超时不影响 perf 结论。

## 常见问题

- **提交 400 "outside the allowed roots"**：路径不在白名单内，把代码放到
  `~/auto-perf-requests/` 下再提交。
- **400 "does not look like a pyCircuit tree"**：目录缺 `compiler/frontend/`。
- **容器没起 / 端口不通**：`docker ps | grep auto-perf`；日志
  `docker logs auto-perf`；宿主机上 `docker compose up -d auto-perf` 重启。
- **修改了 pyCircuit 代码想重测**：直接再次 POST 即可，每次请求都会复制
  一份全新工作区，互不影响；先拿到新的 `task_id`。
- **不要**在任务运行中修改提交路径下的文件——提交时已做复制，但复制是
  普通文件拷贝，提交后立即修改可能与复制竞态。

## 相关文件

- 完整接口/配置文档：`auto_perf/docs/local-request-api-2026-10-08.md`
- 面积测试设计：`auto_perf/docs/nangate45-area-test-2026-10-07.md`
- 机器人总 README：`auto_perf/README.md`
- 源码：`auto_perf/src/auto_perf/`（入口 `main.py`）
- 任务历史日志：`auto_perf/logs/task-*/`
