# pyCircuit-monitor

pyCircuit 的测试监控台 + IR 可视化。**重构中**：目标形态是一个仓库、一个 Python 后端
（`monitor/`：执行测试 + SQLite 存储 + HTTP API）、一个前端（`frontend/`：Vite + React + AntV G6）。
旧的 Node 中间件（`server/api.ts`、`:4173`）与 Python runner（`auto_perf/`、`:8790`）在 P1 期间
仍保留，切换完成后删除。

## 新后端（P0 已落地）

~~~bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
MONITOR_TASKS_DIR=../auto_perf_logs .venv/bin/python -m monitor.cli import-legacy   # 导入历史任务
MONITOR_TASKS_DIR=../auto_perf_logs .venv/bin/python -m monitor.cli serve           # http://127.0.0.1:8000
~~~

- 路由：`/api/v1/*`（契约见 `docs/api-routes.md`），前端 dev 用 Vite 代理到 :8000。
- 数据：SQLite 是唯一事实源（`data/state.db`），文件只存大对象（`tasks_dir/<task_id>/`）。
- 提测：`POST /api/v1/tasks {commit, pipelines?, baseline?, params?, callback_url?}`（分支名或 40 位 SHA），
  入队后由进程内 Scheduler 按流水线串行执行（`MONITOR_SCHEDULER=1` 开启）。
- 上传提测：`POST /api/v1/uploads`（multipart `file`，zip/tar）返回 `upload_id`，
  再 `POST /api/v1/tasks {"upload_id": ...}`；上传包校验 `compiler/frontend`、拒绝穿越/软链/超限，
  默认 `MONITOR_UPLOAD_MAX_MB=512`、`MONITOR_UPLOAD_TTL_HOURS=24` 后清理。
- 执行器沿用旧 engine（`AUTO_PERF_*` 由 Settings 注入）。
- 前端构建：`cd frontend && npm run build`，产物由后端同源托管。
- 部署（当前线上）：`docker build -f deploy/Dockerfile.exec -t pycircuit-monitor:exec .` 后
  `docker compose -f deploy/compose.exec.yaml up -d`（单服务，宿主 :4173 → 容器 :8000，带工具链的 auto-perf-v2 基础镜像）。
- 只读看板/无工具链环境可用 `deploy/compose.yaml`（slim 镜像，调度默认关闭）。
- 飞书：任务完成发卡片（`AUTO_PERF_FEISHU_*` 凭据 + `feishu_chat_id` 设置）；@机器人 命令经
  `monitor/integrations/repo_store.py` 适配到 SQLite（`MONITOR_FEISHU_BOT=1` 开启）。
- `baselines/`：两个测试基准数据树 + 注册表 + 统一 Makefile 入口，见 `baselines/README.md`。
- 设计说明见 `docs/architecture.md`。

## 旧栈（P1 期间保留，切换后删除）

五个功能页（顶部导航切换，URL `?view=` 持久化）：

1. **监控台（默认首页）** — auto_perf 测试机器人（本仓库 `auto_perf/`，HTTP :8790）的实时状态、历史与结果
2. **最佳** — 迁移自飞书机器人 `最佳` 命令：各远端分支按 P/V ratio 从大到小排名（见下）
3. **运行配置** — auto_perf 三条流水线（perf / mt / backend）的配置、池宽档位与后端综合，以及私有 baseline 的 C++ 生成参数（`?view=pipelines`）
4. **代码对比** — 任选两条测试记录，按文件列出各自生成的 C++ 源码差异并查看统一 diff（`?view=cppdiff`）
5. **IR 图谱** — 原有 pyc MLIR use-def 图可视化（pass 时间线 / diff）

## auto_perf runner（:8790）

- **通用 runner + baseline registry**：`baselines.yaml` 注册多个 baseline——默认
  `rocket`（PyCircuitBaseline 的 rocketchip/soc_vn，program 模式，C++/Verilator 双后端
  Dhrystone）、`davinci`（私有 trace-matrix 设计数据）与 `ibex`（公开 RISC-V CPU）；
  runner 代码与具体设计无关，设计差异收敛在 adapter；结果带 `baseline` 字段。
  `default` 决定未显式选择时的执行 baseline（当前 rocket），`auto` 决定轮询自动入队的
  baseline（`AUTO_PERF_BASELINE` / `AUTO_PERF_AUTO_BASELINES` 可覆盖）。
  仓库**不带** baseline 数据：`baselines/` 用本地 symlink（`rocket`→`pyCircuitBaseline`、
  `davinci`→`DavinciBaseLine`、`ibex`→`pycircuit-riscv-cpu-baseline`）或 compose 挂载接入；
  `baselines.yaml` 本地维护不入库（模板 `baselines.yaml.example`）。
- **program baseline 执行**：按 `stage_paths` 把 baseline 仓库切片复制到任务工作区（baseline
  仓只读），再按 `cases[].command` 执行用例；用例输出一行
  `AUTO_PERF_RESULT {case,backend,status,cycles,seconds,cycles_per_s,verdict}`，runner 配对
  cpp/verilator 两条结果生成与 trace-matrix 同构的 `rows`（MATCH = 双后端 cycles 一致）。
  rocket 需要 `AUTO_PERF_RISCV_GCC` 指向 riscv64 交叉编译器；program baseline 只支持 perf。
- **手动提测可带 baseline 与参数**：`POST /api/tasks {baseline, params}`；`params` 为
  `-旗标[=值]` / `NAME=值` 空格分隔字符串或 `{pycc_args, env}` 对象（与飞书手动指令同语法），
  带参任务分支标签追加 ` [参数]` 后缀、独立成行，不覆盖无参数基线；`result.params`
  落 result.json / execution.log 头部，监控台历史表「参数」列与任务详情「参数」行展示。
- **三条流水线** perf / mt / backend 代码原样保留；mt/backend 由分支名正则白名单控制，
  且只对 trace-matrix baseline（davinci）生效。
- 本地验证：`cd auto_perf && PYTHONPATH=src python3 -m unittest discover -s tests`。
- 部署与切换记录见 `DEPLOY.md`；后续阶段（ibex adapter、submodule 化、镜像拆分）
  见 `auto_perf/README.md` 与 `baselines.yaml.example` 注释。

## 监控台（Dashboard）

- **多 baseline 隔离**：顶栏 baseline 下拉（写 URL `?baseline=`）是全局作用域；监控台列表/排队/
  运行中/任务详情/分支 P/V 走势、最佳页排名与 P/V 纪录曲线、代码对比任务列表、IR 图谱任务列表
  都只显示当前 baseline 的数据，跨 baseline 的 C++ 对比由服务端直接拒绝（409）。任务详情与列表
  「Baseline」列显示实际 baseline；当前 baseline 无记录时提示切到 davinci 查看历史。
- **实时状态**：机器人在线状态与队列计数（`/api/autoperf/health` 代理，5s 轮询）；
  正在运行的任务实时高亮，execution.log 5s 轮询尾部跟踪自动滚动；
  排队/运行明细（分支名 + SHA + 等待时长）经 `AUTO_PERF_STATE_DB`
  （机器人 SQLite 状态库，只读 SELECT；WAL 库在只读挂载下复制到临时目录读取，3s 缓存）提供。
- **排队任务也在表里**：把尚未开始的任务以「排队」行并入历史表；表格顺序 = 排队 → 运行中 → 已结束，
  组内按时间倒序（最后入队的排最前）；「运行中」状态与分支/SHA 按**具体目录**判定：同一 SHA 常被重复测多次
  （多份 `task-*` 目录），队列里那条 running 行按 `started_at` 与目录名内嵌时刻就近对齐，
  只有它命中的目录显示运行中、其余无 result.json 的显示「已中断」，分支名直接取目录名中段；
  时间统一显示为 `11/20 10:09:12`。排队行无日志、不可点开。
- **历史列表（页面首屏）**：全部 `task-*` 目录（含 result.json 摘要：类型 / 状态 / 分支 / **Baseline** /
  SHA / 摘要指标 · cycle/s 几何均值 / MATCH 数 / **参数** / 耗时），状态 / 类型 / 分支过滤，10s 自动刷新；
  流水线列区分**性能**（perf，目录名无后缀）、**多线程**（mt，`-mt` 后缀）、**后端**（backend，`-backend` 后缀），
  摘要列按流水线显示各自的主指标（perf=P/V、mt=最佳加速比、backend=Vivado LUT 或「工具不可用」）；
  分页浏览（默认 10 条/页，可选 10/20/50/100；表体不滚动，页码按钮在右下角，形如 `< 1 2 3 4 … 12 >`），标题行内嵌机器人在线状态与
  运行/排队/各状态计数，运行中任务以一条提示条置顶。
- **任务详情**（位于顶部状态卡与历史表之间，选中即滚入视野；首屏自动选中运行中任务）：按流水线分支渲染——
  perf 为逐 trace 双后端对比表（cycle/s / Verilator cycle/s / P/V / MATCH）+ 同分支 P/V 走势图；
  mt 为 trace × 池宽矩阵 + 最佳档/加速比摘要；backend 为 Yosys 资源与 Vivado 实现两个区块（见「运行配置」一节）。
  三者都有 execution.log 分页查看（带行号整页翻页，无内部滚动条；默认末页，运行中任务 5s 跟随最新页）、
  一键「在 IR 图谱中查看」该任务的 pass dump 时间线与「C++ 对比 →」跳代码对比页（预设该记录为基线）。

### 手动提测

监控台历史表标题下方有「手动提测」输入框：填**完整分支名**或**≥7 位 commit SHA**
（带分支名补全，数据来自机器人 `remote_refs`），回车或点「提交测试」即调用机器人
Local API 入队；成功后提示 `已入队：<分支> @<sha8>（task <id>）`，失败（分支/哈希不存在、
格式不对、机器人不可达）以红色块给出机器人返回的**原始错误**（含候选分支清单）。
可选「流水线」多选框指定只跑哪几条（默认 `auto` = 全部；选中 program baseline 时
mt/backend 自动禁用，仅保留 perf）；可选 **baseline** 下拉（来自
`GET /api/autoperf/baselines`，默认跟随顶栏当前 baseline）与**手动参数**输入框
（`--flag=v A=B …`，旗标透传给 pycc 生成、`NAME=值` 作为运行期环境变量；带参数的测试会
独立成行，不覆盖无参数基线）。
响应带回机器人返回的 `tasks:[{pipeline,task_id}]` 与 `warnings`，多流水线一次性入队时
成功提示会逐条列出。
接口：`POST /api/autoperf/submit {commit, pipelines?, baseline?, params?}`（`pipelines` 为
`"auto"` 或 `["perf","mt","backend"]` 子集；服务端转发到 `:8790/api/tasks`，含自动回调地址）。

### 生成参数（C++）

「运行配置」页「流水线配置」下方的「生成参数（C++）」卡片把私有 baseline 生成 C++ 的 pycc
参数逐行排列：层级（`flatten` / `hierarchical`）、`noinline`、逻辑深度、编译预算、分片模式
（`--cpp-split`）、PCH、分片行数/字节、分片 AST 节点。未显式保存的字段留空、以默认值作
placeholder；保存走 `PUT /api/autoperf/settings`，只记录显式字段（`cpp_params_explicit`），
写入机器人 `settings` 表，**下一条任务生效**（运行中任务不受影响）。参数只作用于生成的 C++，
Verilog 与 Verilator 参考模型不变；提测参数里的 `PYC_CPP_HIERARCHY=hierarchical` 可覆盖单次
测试的层级模式。

### API（dev 与容器共用 `server/api.ts`，零 npm 依赖）

- `GET /api/autoperf/tasks` — 任务列表 + result.json 摘要（gmCps/gmPV/MATCH/耗时，3s 缓存）+ `baseline`/`params` 与 `cppFiles`/`cppBytes` 快照统计 + `defaultBaseline`（缺省链：URL → registry default → `AUTO_PERF_DEFAULT_BASELINE` → davinci）
- `GET /api/autoperf/task?name=<dir>` — 完整 result.json + execution.log 尾部 + 文件清单
- `GET /api/autoperf/baselines` — baseline 注册表只读代理（不含私有路径），含 `default`/`auto` 与每条 baseline 的 `cases`/`pipelines`（program baseline 仅 perf）
- `GET /api/autoperf/cppfiles?task=<dir>` — 该任务的生成源码清单（只读 `cpp/index.json`，含 size/sha1）
- `GET /api/autoperf/cppdiff?base=<dir>&target=<dir>` — 文件级对比（same/changed/added/removed + 汇总）；两侧 baseline 不同返回 **409**「跨 baseline 不可比较」
- `GET /api/autoperf/cppdiff?base=<dir>&target=<dir>&path=<rel>[&offset=&limit=]` — 单文件统一 diff，**按行分页**（默认每页 1200 行、上限 3000；整份 diff 只算一次并缓存，翻页从缓存切片；返回 `totalLines/nextOffset/hasMore`，硬上限 30 万行 / 8 MB / 40 万行）
- `GET /api/autoperf/cppdiffstats?base=<dir>&target=<dir>&paths=<rel>…` — 文件列表的 `+N/−M` 行数统计（按可见页批量取；只返回计数不含 hunk，单次上限 80 个路径）
- `GET /api/autoperf/log?task=<dir>&path=<rel>&page=<N|last>&lines=<M>` — 日志分页读取（.log/.txt/.json/.csv/.rpt；页码 1 起或 `last`=末页，每页 20–500 行，按 8MB 尾部窗口计页；不带 page 参数返回全文 text）
- `GET /api/autoperf/health` — 代理机器人 `/api/health`（`AUTO_PERF_API_BASE`，默认 `127.0.0.1:8790`），透传 `counts` / `counts_by_pipeline` / `tools`
- `GET|PUT /api/autoperf/pipelines` — 代理机器人 `/api/pipelines`（GET 读 `{revision,pipelines,tools}`；PUT 带 `expected_revision` 保存 mt/backend 配置，400 校验失败 / 409 revision 冲突**原样透传**）
- `POST /api/autoperf/pipelines/probe` — 代理机器人 `/api/pipelines/probe`，检测后端工具（Vivado/Yosys）版本与可用性
- `GET|PUT /api/autoperf/settings` — 代理机器人 `/api/settings`（GET 读 `{cpp_params, cpp_params_default, cpp_params_source}`；PUT `{cpp_params:{...}}` 保存 C++ 生成参数，400 非法取值原样透传）
- `GET /api/autoperf/queue` — 排队/运行中明细（读机器人状态库；只读挂载下用临时副本读取，3s 缓存）
- `GET /api/autoperf/file|head|count?task=<name>&path=<rel>` — .mlir 读取（大文件流式，见 IR 图谱一节）
- `GET /api/autoperf/taskfiles?task=<name>` — 单任务的 pass dump 清单（IR 页按需取，列表接口只给 `fileCount`）
- `GET /api/autoperf/best?baseline=`、`GET /api/autoperf/pvcurve?baseline=`、`GET /api/autoperf/refs`、`GET /api/autoperf/count` — 最佳排名 / P/V 纪录曲线（按 baseline 取样，仅统计全 pass 任务）/ 远端分支引用 / 计数
- `POST /api/autoperf/callback` — 机器人结果回调（submit 入队时代填的 callback_url 指向本服务）
- **省流量**：轮询接口（tasks/task/log/queue/best/refs/health）均带 `ETag`，配合 `If-None-Match` 在内容未变时返回 `304`（0 字节）；>2 KB 的 JSON 与静态 JS/CSS/HTML 按 `Accept-Encoding` 做 gzip；哈希文件名走 `immutable` 一年缓存；页面隐藏时前端暂停轮询。
- 均有路径校验，禁止越出日志根目录。

## 代码对比（C++ 源码 diff）

测试任务完成 C++ 代码生成后，机器人把生成的源码（`.cpp/.hpp/.h/.hh/.inc/.c`）原样存到该任务
目录的 `cpp/` 下：`cpp/index.json`（路径 / 字节数 / SHA-1 / 存储路径）+
`cpp/files/<相对路径>`（不压缩，存原文；更早的任务为 `files/<相对路径>.gz`，读取端两者都兼容）。
没有快照的旧任务会在页面上明确提示，不参与对比。

页面（`?view=cppdiff`，支持深链 `&base=<task>&target=<task>`，`&mode=split` 直接进双栏）
占满浏览器宽度；顶部两个可搜索下拉只列**有快照**的记录（时间 · 分支 · SHA · 流水线），
左右分别为基线 / 目标，可一键交换。选中后给出文件级统计（修改 / 新增 / 删除 / 相同）
与文件表：状态、路径、**`+新增/−删除 行数`**（按当前可见页批量取），带「只看变更」开关、
状态筛选、路径过滤、分页；左栏默认较窄（约 1/4 视口），拖拽中间分隔条可调宽（双击复位、
宽度记在 localStorage），窄屏自动上下堆叠。
点文件在右侧查看 diff，可用「单栏 / 双栏」切换：单栏是统一 diff（双行号、hunk 头）；双栏是
基线/目标并排、按行配对，长行在各自半栏内换行。**超长差异增量加载**：首屏只取约 1200 行，
往下滚到接近底部自动取下一页（也可点「加载更多」），顶部汇总 +N/−M 始终是全文件口径；
代码按 C++ 词法着色（关键字 / 内建类型 / 字符串 / 数字 / 注释 / 预处理），明暗主题各一套
配色。差异由服务端 `patience` 行级算法计算并缓存，浏览器只渲染当前页，6 万行的生成文件
首屏也能秒开。

## 运行配置（三条流水线）

auto_perf 除原有 perf 流水线外新增两条：**mt**（同一 trace 在不同池宽档下跑 cycle/s
矩阵，给出最佳档与加速比）与 **backend**（Yosys 资源统计 + Vivado 综合/实现，
LUT/FF/BRAM/DSP 与 WNS/TNS）。两条都按**分支名正则**匹配是否执行，目录名分别加 `-mt` / `-backend` 后缀。

「运行配置」页的「流水线配置」卡展示三条流水线的运行/排队与最近结果，下方依次是生成参数与三个流水线区块：

- **主线（性能）** — 只读说明，perf 行为不变；
- **多线程** — 启用开关、正则多行输入（一行一条，`#` 开头为注释）、**测试命中**（用机器人
  `remote_refs` 的分支列表在浏览器本地跑 `RegExp`，非法正则就地报错、不发请求）、池宽档位
  （逗号分隔的**非负整数**，0=每核一 worker，保持输入顺序、第一档=串行基线，如 `1,0,2,4,8`）、超时秒数；
- **后端综合** — 启用开关、正则、part（默认 `xcku5p-ffva676-2-e`）、时钟 ns（默认 10）、
  directive、整体超时（默认 14400s）、Vivado 路径、license、max_threads、Yosys（路径/超时/
  Nangate45 面积开关）、仅综合开关，**检测工具**调用 probe 显示版本或错误原文。

页面顶部显示三条流水线的运行/排队计数与最近一次结果（复用 `tasks` 列表按 pipeline 过滤）。
保存走 `PUT /api/autoperf/pipelines`（带 `revision`），成功后按机器人返回刷新；
`409` 提示先「刷新」再保存，`400` 直接显示后端错误文本。

任务详情按流水线分支渲染：perf 保持逐 trace 双后端表 + P/V 走势；mt 为 `trace × 池宽`
cycle/s 矩阵（另列最佳加速比与 MATCH）+ 最佳档摘要；backend 为 Yosys 资源（总 cells、DFF、
memories、wire bits、cell 类型 Top N、可选 Nangate45 面积）与 Vivado（LUT/FF/BRAM/DSP、WNS/TNS、
报告路径）两个区块；日志分页三者一致。

## 最佳（各分支排名）

飞书机器人 `最佳`（`best` / `分支最佳`）命令的网页版，口径完全一致：

- 从机器人状态库 `remote_refs` 取**全部远端分支的当前 head SHA**；
- 每个分支取该 SHA 上**最新一次已完成测试**（pass/partial/fail/timeout）的 result.json；
- 对 rows 求算术平均：PyCircuit cycle/s（跳过 error 行）、Verilator cycle/s（跳过
  verilator_error 行）、P/V ratio；与飞书 `_average_metrics` 同算法；
- 按 **P/V ratio 从大到小**排名，未测分支置底（弱化显示）；
- 每行「查看」跳到监控台并选中对应任务（详情/日志/IR 图谱全部可继续看）。

接口：`GET /api/autoperf/best`（10s 缓存），返回 `{available,total,tested,entries[]}`。

## 本地开发

```bash
# 监控台指向工作区日志目录（容器里等价挂载为 /data/auto_perf_logs）
AUTO_PERF_LOG_DIR=/path/to/auto_perf_logs npm install && npm run dev
# dev 模式默认读取 ~/.local/state/auto-perf/state.sqlite3 提供 queue 明细（可选）

# runner 本地验证
cd auto_perf && PYTHONPATH=src python3 -m unittest discover -s tests
```

```bash
# 1a. 导出普通 IR（单文件或整个目录）
python scripts/export_ir.py <mlir目录或文件> -o graph.json

# 1b. 按 pass 导出：逐个 pass 执行 pyc-opt，dump 每步 IR（PassIRDumper 命名格式）
python scripts/run_passes.py <input.mlir> \
    -p pyc-state-optimize,pyc-eliminate-wires,pyc-fuse-comb -o pass_ir
python scripts/export_ir.py pass_ir -o graph.json

# 2. 启动界面（public/graph.json 会被加载；也可以直接拖拽 .mlir 文件到页面）
cp graph.json public/graph.json   # 若内容有更新
npm run dev
```

## Docker 部署

```bash
cp auto_perf/.env.example auto_perf/.env      # 填飞书凭据等（不入库）
cp baselines.yaml.example baselines.yaml      # 按 baseline 数据路径修改（不入库）
docker compose up -d --build                  # 监控台 :4173
docker compose -f compose.auto-perf.yaml up -d  # runner :8790
```

- 监控台镜像两阶段构建：build 阶段产出 dist；serve 阶段用 `docker/serve.mjs` + `server/api.ts`
  （零依赖纯 Node 静态 + API 服务器，无 node_modules，Node 24 原生执行 .ts）。
  `compose.yaml` 把日志目录只读挂载为 `/data/auto_perf_logs`，经 `extra_hosts: host.docker.internal`
  代理宿主机 8790 的机器人 health；资源限制 1 CPU / 128M，带 healthcheck 与日志轮转。
- runner 镜像基于 `auto_perf/Dockerfile`（Ubuntu + MLIR 19 + Verilator + Yosys + ccache +
  Vivado 运行库）；`compose.auto-perf.yaml` 挂载 `auto_perf/.env`、`baselines.yaml` 与各
  baseline 数据目录（本机路径，按需修改），共用电 ~/.local/state/auto-perf 状态库与
  auto_perf_logs 日志目录——**不要同时启动两个 runner 容器**。

## IR 图谱

pyCircuit 编译器产出的 pyc 方言 .mlir 文件是 SSA 形式的硬件 IR。
基于 [AntV G6](https://g6.antv.antgroup.com/) 按函数渲染 use-def 图：

1. **scripts/export_ir.py** — 把 .mlir 解析为 graph.json（纯 Python 正则 SSA 解析，无需 MLIR 绑定）
2. **Web 界面** — Vite + React + AntV G6

页面外壳（控制条、文件树、原文/详情面板）与监控台/最佳/运行配置共用 antd 组件与明暗主题；
IR 图谱专属配色与画布/等宽文本布局集中在 `src/graph.css`（`--ir-*` 变量按 `html[data-theme]` 切换）。

### auto_perf 任务联动

IR 图谱页顶栏任务栏每 15s 轮询任务列表（`AUTO_PERF_LOG_DIR`，默认 `/tmp/auto_perf_logs`，
容器内 `/data/auto_perf_logs`）；选中任务后自动把该任务目录下所有 `.mlir`
（主要来自 `pass_ir/`）作为 pass 时间线载入，左侧按 pass 执行层级展示文件树，
◀▶/diff 跨 IR 对比。监控台任务详情的「在 IR 图谱中查看」按钮同样跳转到这里。

## 跨 pass 查看

选中任务后左侧是**执行树**：dump 文件名按 PassIRDumper 命名解析
（`NNNN_<phase>_<NN>_<pass>__L<level>__via_<链>.mlir`），via 链为嵌套 pass 实例路径；
MLIR 的 `mlir__detail__OpToOpPassAdaptor` 包装层会被展开跳过，真实 pass 直接显示。
每个 pass 节点带 前/后/⇄diff 三个按钮。

**module 识别与筛选**：工具从每个 dump 文件头部（`pyc.base` 或首个 `func.func`）检测
所属 module，pass 名后缀 `@<module>` 显示；工具栏提供 module 下拉筛选，
树与时间线只显示所选 module 的 IR，不选显示全部。

工具栏 **pass 时间线** ◀ ▶ 逐步切换；diff 模式下新增节点 label 前缀 `+`，
消失的 SSA 值以 ghost 节点显示并计为 `−`，统计栏显示 `(+N / −M)`。

注：pyc-opt 的 `--dump-pass-ir` 在 MLIR 19 上与 `--pass-pipeline` 互斥
（setup 回调会替换文本 pipeline），所以用 run_passes.py 增量执行代替；官方入口
`pycc --dump-pass-ir=auto` 落盘的目录同样可以直接用 export_ir.py 导出。

## 界面功能

- 函数下拉选择（每个 func 一个子图）
- 布局切换（force、forceatlas2、dagre 层次 TB/LR（默认）、radial、circular、concentric、grid、fruchterman、mds）
- **透明节点旁路**：有入边的 `pyc.wire`（连线）与 `pyc.alias`（重命名）节点不显示——其全部出边改为从驱动节点发出，链式（alias→wire→驱动）一路传递到最终驱动；无入边的节点（外部输入）保留；多驱动或成环的节点保留
- 左侧文件树宽度可拖拽；右侧 IR 原文面板宽度可拖拽，悬停行高亮图中节点（悬停 wire 行会高亮其驱动节点）
- 按操作类别着色与过滤：input（绿）/ constant（灰）/ seq（红）/ comb（蓝）/ **instance 子模块实例（紫，独立成类、节点略大）** / **comb 域折叠节点（橙）** / output（黄）
- 按 SSA 名或 op 搜索过滤
- 点击节点查看 op、类型、属性与前驱/后继
- 节点可拖拽；comb（pyc.comb）分组以 G6 combo 容器展示，可折叠为聚合节点

## graph.json 结构

```json
{
  "files": {"<path>": ["@func", ...]},
  "functions": [{
    "name": "@state_retime_codegen",
    "args": [{"name": "clk", "type": "!pyc.clock"}],
    "results": [{"name": "stage0", "type": "i8"}],
    "nodes": [{"id": "%q0", "op": "pyc.reg", "kind": "seq", "type": "i8"}],
    "edges": [{"source": "%clk", "target": "%q0", "label": "op0"}]
  }]
}
```

数据流来源：pyCircuit 编译器 → pyc 方言 .mlir → graph.json / pass_ir → 本工具。
