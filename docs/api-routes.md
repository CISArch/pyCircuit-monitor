# Backend API 路由表（v1 契约）

所有路由挂载在 `/api/v1` 下，返回体沿用现有前端类型（见 `frontend/src/api.ts`），
字段名不得改动，前端只替换路径前缀。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | /health | 进程、队列、状态计数 |
| GET | /queue?baseline= | pending/running 行 |
| GET | /baselines | 注册表 + 能力（来自 DB baselines 表） |
| GET | /tasks?baseline=&status=&branch=&pipeline=&limit=&before= | 列表摘要（gmCps/gmPV/matchN/params/cppFiles） |
| GET | /tasks/{id} | 详情：rows/cases/日志尾部/artifacts |
| GET | /tasks/{id}/cases | 归一化 cases |
| GET | /tasks/{id}/log?offset=&limit= | 按字节区间读 execution.log |
| GET | /settings/cpp | 生成参数（默认值来自 baseline 能力或 DB） |
| PUT | /settings/cpp | 保存生成参数 |
| GET | /pipelines | 三条流水线配置 + revision + 工具状态 |
| PUT | /pipelines | 保存配置（expected_revision，冲突 409） |
| POST | /pipelines/probe | 探测 vivado/yosys 版本 |
| GET | /refs | 远端分支快照 |
| GET | /pulls | GitHub PR 列表（number/branch/sha/state/merged/title/url/createdAt/closedAt；进程内缓存 5 分钟，GitHub 不可达时 `available=false`） |
| GET | /stats/best?baseline= | 最佳排名 |
| GET | /stats/pv?baseline= | P/V 纪录曲线 |
| GET | /stats/count | 任务计数 |
| GET | /cpp/files?task= | 快照文件清单（读 artifacts 表，绝不遍历 files/） |
| GET | /cpp/diff?base=&target=&path=&offset=&limit= | 文件级清单 / 单文件 unified diff 分页 |
| GET | /cpp/stats?base=&target= | 行级增删统计 |
| GET | /ir/files?task= | pass dump 的 .mlir 清单 |
| GET | /ir/file?task=&path= | 单个 .mlir 内容（流式、大小上限） |
| GET | /ir/file/head?task=&path= | 文件头若干行 |
| GET | /tasks/{id}/artifacts?kind= | 产物登记（kind/rel_path/bytes/sha1） |
| POST | /uploads | multipart `file`（zip/tar）→ upload_id（校验 pyCircuit 树、防穿越/炸弹） |
| GET | /uploads/{id} | 上传元数据 |
| DELETE | /uploads/{id} | 删除上传（排队任务占用时 409） |
| POST | /tasks | 提交任务：`commit` 或 `upload_id`（二选一） |

约定：
- 路径穿越一律 403；跨 baseline 的对比 409。
- 日志与大文件按字节区间读，禁止整文件进内存。
- 错误体统一 `{"error": "<message>", "code": "<code>"}`。
