# Backend API 路由表（v1 契约）

所有路由挂载在 `/api/v1` 下，返回体沿用现有前端类型（见 `frontend/src/api.ts`），
字段名不得改动，前端只替换路径前缀。

| 方法 | 路径 | 归属 | 说明 |
|---|---|---|---|
| GET | /health | Lead | 进程、队列、状态计数 |
| GET | /queue?baseline= | Lead | pending/running 行 |
| GET | /baselines | A | 注册表 + 能力（来自 DB baselines 表） |
| GET | /tasks?baseline=&status=&branch=&pipeline=&limit=&before= | A | 列表摘要（gmCps/gmPV/matchN/params/cppFiles） |
| GET | /tasks/{id} | A | 详情：rows/cases/日志尾部/artifacts |
| GET | /tasks/{id}/cases | A | 归一化 cases |
| GET | /tasks/{id}/log?offset=&limit= | A | 按字节区间读 execution.log |
| GET | /settings/cpp | A | 生成参数（默认值来自 baseline 能力或 DB） |
| PUT | /settings/cpp | A | 保存生成参数 |
| GET | /pipelines | A | 三条流水线配置 + revision + 工具状态 |
| PUT | /pipelines | A | 保存配置（expected_revision，冲突 409） |
| POST | /pipelines/probe | A | 探测 vivado/yosys 版本 |
| GET | /refs | A | 远端分支快照 |
| GET | /stats/best?baseline= | A | 最佳排名 |
| GET | /stats/pv?baseline= | A | P/V 纪录曲线 |
| GET | /stats/count | A | 任务计数 |
| GET | /cpp/files?task= | B | 快照文件清单（读 artifacts 表，绝不遍历 files/） |
| GET | /cpp/diff?base=&target=&path=&offset=&limit= | B | 文件级清单 / 单文件 unified diff 分页 |
| GET | /cpp/stats?base=&target= | B | 行级增删统计 |
| GET | /ir/files?task= | B | pass dump 的 .mlir 清单 |
| GET | /ir/file?task=&path= | B | 单个 .mlir 内容（流式、大小上限） |
| GET | /ir/file/head?task=&path= | B | 文件头若干行 |
| GET | /tasks/{id}/artifacts?kind= | B | 产物登记（kind/rel_path/bytes/sha1） |
| POST | /uploads | Lead | multipart `file`（zip/tar）→ upload_id（校验 pyCircuit 树、防穿越/炸弹） |
| GET | /uploads/{id} | Lead | 上传元数据 |
| DELETE | /uploads/{id} | Lead | 删除上传（排队任务占用时 409） |
| POST | /tasks | Lead | 提交任务：`commit` 或 `upload_id`（二选一） |

约定：
- 路径穿越一律 403；跨 baseline 的对比 409。
- 日志与大文件按字节区间读，禁止整文件进内存。
- 错误体统一 `{"error": "<message>", "code": "<code>"}`。
