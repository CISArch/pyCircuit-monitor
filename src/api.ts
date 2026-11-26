// Typed fetch helpers for the /api/autoperf/* endpoints (server/api.ts).

/** auto_perf 的三条流水线：性能（原有）/ 多线程档位 / 后端综合。 */
export type Pipeline = "perf" | "mt" | "backend";

const PIPELINE_SUFFIX = /-([0-9a-f]{8})(?:-(mt|backend))?$/;

/** 目录名 → 流水线（旧目录无后缀、旧 result.json 无 pipeline 字段 = perf）。 */
export function taskPipeline(name: string): Pipeline {
  const m = PIPELINE_SUFFIX.exec(name);
  return m?.[2] === "mt" || m?.[2] === "backend" ? m[2] : "perf";
}

/** 目录名 → sha8（先剥掉 -mt/-backend 后缀，再取尾部 8 位）。 */
export function taskSha8(name: string): string {
  const m = PIPELINE_SUFFIX.exec(name);
  return m?.[1] ?? name.slice(-8);
}

/** 队列行与任务目录的匹配键：(sha8, pipeline) —— 同一 SHA 会有 3 条任务。 */
export function taskKey(sha8: string, pipeline: Pipeline): string {
  return sha8 + "|" + pipeline;
}

/** 目录名内嵌的 UTC 创建时刻（task-YYYYMMDDTHHMMSS[f]Z-…），毫秒；用于把队列行对齐到具体目录。 */
export function taskDirTime(name: string): number {
  const m = /^task-(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(\d+)?Z/.exec(name);
  if (!m) return NaN;
  const ms = m[7] ? Number((m[7] + "000").slice(0, 3)) : 0;
  return Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6], ms);
}

/** 目录名 → 分支名（task-<ts>-<branch>-<sha8>[-mt|-backend]）；无 result.json 时用它回填分支。 */
export function taskBranch(name: string): string | null {
  const m = /^task-\d{8}T\d{6,}Z-(.+)-[0-9a-f]{8}(?:-(?:mt|backend))?$/.exec(name);
  return m?.[1] ?? null;
}

/** 手动参数（提测时携带的 pycc 旗标 + 运行 env；无参数任务为 null）。 */
export interface TaskParams {
  pycc_args?: string[];
  env?: Record<string, string>;
}

/** 与机器人 commands.params_label 同格式：旗标在前，env 按 key 排序在后。 */
export function paramsLabel(p?: TaskParams | null): string {
  if (!p) return "";
  const parts = [...(p.pycc_args ?? [])];
  for (const [k, v] of Object.entries(p.env ?? {}).sort(([a], [b]) => a.localeCompare(b))) {
    parts.push(`${k}=${v}`);
  }
  return parts.join(" ");
}

export interface TaskSummary {
  name: string;
  mtime: number;
  ts: string | null;
  fileCount?: number;
  files?: string[];
  hasResult: boolean;
  status?: string | null;
  stage?: string | null;
  error?: string | null;
  branch?: string | null;
  sha?: string | null;
  author?: string | null;
  commitUrl?: string | null;
  gmCps?: number | null;
  gmPV?: number | null;
  matchN?: number;
  rowN?: number;
  totalSeconds?: number | null;
  compileSeconds?: number | null;
  matrixSeconds?: number | null;
  areaTop?: string | null;
  logSize?: number;
  logMtime?: number | null;
  /** 流水线（服务端按目录名 / result.json 判定；旧数据为 perf） */
  pipeline?: Pipeline;
  /** baseline id（旧数据为 davinci） */
  baseline?: string;
  /** 目录名里的 sha8（服务端已剥掉 -mt/-backend 后缀） */
  sha8?: string;
  /** mt：最佳线程档加速比 */
  bestSpeedup?: number | null;
  bestThreads?: number | null;
  /** backend：Vivado LUT 利用数（无则列表显示「工具不可用」） */
  vivadoLut?: number | null;
  /** 提测时携带的手动参数（pycc 旗标 + env） */
  params?: TaskParams | null;
  /** 合成行：仍在机器人队列里、尚无 task 目录 */
  queued?: boolean;
  /** 该任务生成代码快照的文件数（无快照缺省/0） */
  cppFiles?: number;
  /** 快照内源码总字节数（无快照缺省/0） */
  cppBytes?: number;
}

export interface ResultRow {
  variant: string;
  trace_name: string;
  record_count: number;
  simulated_cycles: number;
  verilator_simulated_cycles: number;
  sim_wall_time_s: number;
  cycles_per_s: number;
  verilator_cycles_per_s: number;
  verilator_sim_wall_time_s: number;
  pycircuit_to_verilator_ratio: number;
  common_metrics_match: boolean;
  error: string;
}

/** mt 流水线的一条 trace × 线程档结果。 */
export interface MtRow {
  trace_name: string;
  threads: number;
  cycles_per_s: number;
  baseline_cycles_per_s: number;
  speedup: number;
  verilator_cycles_per_s?: number;
  common_metrics_match: boolean;
  mismatched_metrics?: string[];
  error?: string;
  error_detail?: string;
}

export interface MtRun {
  threads: number;
  status?: string;
  matrix_seconds?: number;
  rows: MtRow[];
}

export interface MtInfo {
  threads: number[];
  baseline_threads: number;
  best_threads: number | null;
  best_speedup: number | null;
  runs: MtRun[];
}

export interface YosysStat {
  num_cells?: number;
  num_wire_bits?: number;
  cells_by_type?: Record<string, number>;
  dff?: number;
  memories?: number;
}

export interface YosysArea {
  status?: string;
  chip_area?: number;
  cells?: number;
  seconds?: number;
}

export interface YosysInfo {
  status: string;
  seconds?: number;
  stat?: YosysStat | null;
  area?: YosysArea | null;
  reports?: string[];
  error?: string;
}

export interface VivadoUtilization {
  lut?: number;
  lut_pct?: number;
  ff?: number;
  bram?: number;
  dsp?: number;
}

export interface VivadoTiming {
  wns_ns?: number;
  tns_ns?: number;
  whs_ns?: number;
  ths_ns?: number;
}

export interface VivadoInfo {
  status: string;
  seconds?: number;
  utilization?: VivadoUtilization;
  timing?: VivadoTiming;
  reports?: string[];
  error?: string;
  stage?: string;
}

export interface BackendInfo {
  tool_versions?: Record<string, string>;
  part?: string;
  clock_ns?: number;
  top?: string;
  directive?: string;
  synth_only?: boolean;
  yosys?: YosysInfo;
  vivado?: VivadoInfo;
}

export interface TaskResult {
  status: string;
  stage: string;
  error: string;
  branch: string;
  sha: string;
  author: string;
  commit_url: string;
  total_seconds: number;
  compile_seconds: number;
  matrix_seconds: number;
  rows: ResultRow[];
  log_tail: string;
  area_top?: string;
  local_log_dir?: string;
  /** 流水线；旧 result.json 没有该字段（按目录名 / perf 处理） */
  pipeline?: Pipeline;
  /** mt 流水线结果（pipeline === "mt" 时存在） */
  mt?: MtInfo;
  /** backend 流水线结果（pipeline === "backend" 时存在） */
  backend?: BackendInfo;
  /** 提测时携带的手动参数（pycc 旗标 + env；旧任务/无参数任务没有该字段） */
  params?: TaskParams;
}

export interface TaskDetail {
  name: string;
  ts: string | null;
  result: TaskResult | null;
  summary: Record<string, unknown> | null;

  logSize: number;
  logMtime: number | null;
  fileCount?: number;
  files?: string[];
  entries: string[];
}

/** 机器人检测到的外部工具（Vivado / Yosys）状态。 */
export interface ToolStatus {
  available?: boolean;
  version?: string | null;
  checked_at?: string | null;
  error?: string | null;
}

export interface Tools {
  backend?: ToolStatus;
}

export interface Health {
  ok: boolean;
  counts?: Record<string, number>;
  /** 按流水线拆分的计数：counts_by_pipeline.perf.running 等 */
  counts_by_pipeline?: Partial<Record<Pipeline, Record<string, number>>>;
  tools?: Tools;
  error?: string;
}

export interface QueueRow {
  delivery_id: string;
  branch: string;
  sha: string;
  status: string;
  created_at: string;
  started_at: string | null;
  /** 状态库有 pipeline 列时才有；旧库缺省 */
  pipeline?: Pipeline | null;
  /** 手动参数（状态库有 task_params 表时才有；旧库缺省） */
  params?: TaskParams | null;
}

export interface BestEntry {
  branch: string;
  sha: string;
  tested: boolean;
  status?: string;
  finishedAt?: string | null;
  startedAt?: string | null;
  pycircuit?: number | null;
  verilator?: number | null;
  ratio?: number | null;
  matchN?: number;
  rowN?: number;
  mismatch?: boolean;
  totalSeconds?: number | null;
  taskDir?: string | null;
}

export interface Queue {
  available: boolean;
  rows?: QueueRow[];
  error?: string;
}

/** 流水线配置（机器人 /api/pipelines）。perf 是主线，只读说明。 */
export interface MtConfig {
  enabled: boolean;
  patterns: string[];
  threads: number[];
  timeout_s: number;
}

export interface BackendConfig {
  enabled: boolean;
  patterns: string[];
  part: string;
  clock_ns: number;
  top: string;
  directive: string;
  timeout_s: number;
  max_threads?: number;
  vivado_bin?: string;
  license_file?: string;
  yosys_bin?: string;
  yosys_timeout_s?: number;
  yosys_area?: boolean;
  yosys_area_timeout_s?: number;
  synth_only?: boolean;
}

export interface PipelinesPayload {
  revision: string;
  pipelines: { perf?: Record<string, unknown>; mt: MtConfig; backend: BackendConfig };
  tools?: Tools;
}

export interface RefRow {
  branch: string;
  sha: string;
}

export interface BaselineInfo {
  id: string;
  adapter: string;
  visibility: "private" | "public";
  mode: "trace-matrix" | "program";
  top: string;
  description: string;
  available: boolean;
  supports_trace_matrix: boolean;
}

export interface BaselinesPayload {
  selected: string;
  default: string;
  baselines: BaselineInfo[];
}

async function getJson<T>(url: string): Promise<T | null> {
  try {
    const r = await fetch(url);
    if (!r.ok) return null;
    return (await r.json()) as T;
  } catch {
    return null;
  }
}

export interface LogPage {
  path: string;
  size: number;
  truncated: boolean;
  totalLines: number;
  totalPages: number;
  page: number;
  pageSize: number;
  startLine: number;
  lines: string[];
}

export const fetchTasks = () => getJson<{ root: string; tasks: TaskSummary[] }>("/api/autoperf/tasks");
export const fetchHealth = () => getJson<Health>("/api/autoperf/health");
export const fetchQueue = () => getJson<Queue>("/api/autoperf/queue");
export const fetchBaselines = () => getJson<BaselinesPayload>("/api/autoperf/baselines");
export const fetchTask = (name: string) =>
  getJson<TaskDetail>("/api/autoperf/task?name=" + encodeURIComponent(name));
export const fetchLogPage = (task: string, path: string, page: number | "last", lines: number) =>
  getJson<LogPage>(
    "/api/autoperf/log?task=" + encodeURIComponent(task) +
    "&path=" + encodeURIComponent(path) +
    "&page=" + encodeURIComponent(String(page)) +
    "&lines=" + encodeURIComponent(String(lines)),
  );

/** 远端分支 + head SHA（机器人 remote_refs），流水线正则命中预览用。 */
export async function fetchRefs(): Promise<RefRow[]> {
  try {
    const r = await fetch("/api/autoperf/refs");
    if (!r.ok) return [];
    const d = await r.json();
    return d?.available && Array.isArray(d.branches) ? (d.branches as RefRow[]) : [];
  } catch {
    return [];
  }
}

export const fetchPipelines = () => getJson<PipelinesPayload>("/api/autoperf/pipelines");

export interface SavePipelinesBody {
  expected_revision?: string;
  pipelines: { mt: MtConfig; backend: BackendConfig };
}

/** PUT /api/autoperf/pipelines：保留机器人返回的状态码（400 校验 / 409 revision 冲突）。 */
export async function savePipelines(
  body: SavePipelinesBody,
): Promise<{ status: number; body: any }> {
  try {
    const r = await fetch("/api/autoperf/pipelines", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    let parsed: any = null;
    try { parsed = await r.json(); } catch { /* 非 JSON 响应 */ }
    return { status: r.status, body: parsed };
  } catch (e) {
    return { status: 0, body: { ok: false, error: String(e) } };
  }
}

/** POST /api/autoperf/pipelines/probe：检测后端工具（Vivado / Yosys）。 */
export async function probeBackend(): Promise<{ status: number; body: any }> {
  try {
    const r = await fetch("/api/autoperf/pipelines/probe", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pipeline: "backend" }),
    });
    let parsed: any = null;
    try { parsed = await r.json(); } catch { /* 非 JSON 响应 */ }
    return { status: r.status, body: parsed };
  } catch (e) {
    return { status: 0, body: { ok: false, error: String(e) } };
  }
}

/** 展示状态：无 result.json 的目录，若机器人队列里对应那条运行中则视为 running，否则 interrupted。 */
export type DisplayStatus = "pass" | "partial" | "fail" | "timeout" | "running" | "interrupted" | "queued";

export function displayStatus(
  t: TaskSummary,
  health: Health | null,
  newestNoResult: string | null,
  runningNames?: Set<string> | null,
): DisplayStatus {
  if (t.hasResult && t.status) return t.status as DisplayStatus;
  // 队列可用时（runningNames 是 Set，可能为空）它就是权威答案：只有队列里那条
  // running 行对齐到的目录算在跑，其余无 result 的目录一律 interrupted。
  // 同一 SHA 会被重复测多次（多份 task-* 目录），只按 (sha8, pipeline) 匹配会把
  // 该 SHA 的所有历史目录一起点亮成「运行中」——必须按目录名精确命中。
  if (runningNames) {
    return runningNames.has(t.name) ? "running" : "interrupted";
  }
  // 队列不可用时的旧回退：全局 running 计数 + 「最新一个无结果目录」启发式
  const running = health?.ok ? (health.counts?.running ?? 0) > 0 : undefined;
  if (running === true && newestNoResult === t.name) return "running";
  if (running === undefined && newestNoResult === t.name && Date.now() - (t.logMtime ?? t.mtime) < 120_000) {
    // bot health unknown: fall back to log freshness (log updated in the last 2 min)
    return "running";
  }
  return "interrupted";
}

export const fmtNum = (n: number | null | undefined, digits = 0): string =>
  n == null || !isFinite(n) ? "—" : n.toLocaleString("en-US", { maximumFractionDigits: digits });

export const fmtDur = (s: number | null | undefined): string => {
  if (s == null || !isFinite(s)) return "—";
  if (s < 90) return s.toFixed(0) + "s";
  const m = Math.floor(s / 60);
  if (m < 90) return m + "m" + String(Math.round(s % 60)).padStart(2, "0") + "s";
  return (s / 3600).toFixed(1) + "h";
};

/** 统一时间展示（任务/排队同一格式：11/20 10:09:12） */
export function fmtTime(ts: string | null, mtime?: number): string {
  const ms = ts ? Date.parse(ts) : mtime ?? NaN;
  if (isNaN(ms)) return "—";
  return new Date(ms).toLocaleString("zh-CN", {
    month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
  });
}

/** 一条生成 C++ 源码快照的条目（<task>/cpp/index.json 里的一条记录）。 */
export interface CppFileEntry {
  path: string;
  size: number;
  sha1: string;
}

/** GET /api/autoperf/cppfiles：某条任务的快照清单；available=false 表示该任务没存快照。 */
export interface CppFilesPayload {
  available: boolean;
  task: string;
  module?: string;
  generatedAt?: string;
  totalBytes: number;
  files: CppFileEntry[];
}

export type CppFileStatus = "same" | "changed" | "added" | "removed";

export interface CppDiffFile {
  path: string;
  status: CppFileStatus;
  baseSize: number;
  targetSize: number;
}

export interface CppDiffSide {
  task: string;
  available: boolean;
  files: number;
  bytes: number;
}

/** GET /api/autoperf/cppdiff?base=&target=：两条记录的文件级对比。 */
export interface CppDiffFilesPayload {
  base: CppDiffSide;
  target: CppDiffSide;
  files: CppDiffFile[];
  summary: Record<CppFileStatus, number>;
}

export interface CppDiffLine {
  /** " " 上下文 / "+" 新增 / "-" 删除 */
  t: " " | "+" | "-";
  s: string;
  /** 基线侧行号（上下文行与删除行有） */
  o?: number;
  /** 目标侧行号（上下文行与新增行有） */
  n?: number;
}

export interface CppDiffHunk {
  oldStart: number;
  oldLines: number;
  newStart: number;
  newLines: number;
  lines: CppDiffLine[];
}

/** GET /api/autoperf/cppdiff?...&path=：单个文件的统一 diff（分页返回）。 */
export interface CppFileDiff {
  path: string;
  status: CppFileStatus;
  baseSize: number;
  targetSize: number;
  /** 全文件的 +/- 行数（与分页无关） */
  additions: number;
  deletions: number;
  /** 差异行超过服务端硬上限时为 true（只算前若干行） */
  truncated: boolean;
  /** 本页可见行总数（上下文+增删，跨全部 hunk） */
  totalLines?: number;
  offset?: number;
  limit?: number;
  /** 下一页起点；hasMore=false 时等于 totalLines */
  nextOffset?: number;
  hasMore?: boolean;
  hunks: CppDiffHunk[];
}

export const fetchCppFiles = (task: string) =>
  getJson<CppFilesPayload>("/api/autoperf/cppfiles?task=" + encodeURIComponent(task));

export const fetchCppDiffFiles = (base: string, target: string) =>
  getJson<CppDiffFilesPayload>(
    "/api/autoperf/cppdiff?base=" + encodeURIComponent(base) +
    "&target=" + encodeURIComponent(target),
  );

export const fetchCppFileDiff = (base: string, target: string, path: string, offset = 0, limit?: number) => {
  const qs = new URLSearchParams({ base, target, path });
  if (offset > 0) qs.set("offset", String(offset));
  if (limit != null) qs.set("limit", String(limit));
  return getJson<CppFileDiff>("/api/autoperf/cppdiff?" + qs.toString());
};

/** 文件列表的「行数变化」：批量取若干文件的 +/- 行数，不返回 hunk。 */
export interface CppLineStat {
  path: string;
  status?: CppFileStatus;
  additions: number;
  deletions: number;
  error?: string;
}

export const fetchCppDiffStats = (base: string, target: string, paths: string[]) => {
  const qs = new URLSearchParams({ base, target });
  for (const p of paths) qs.append("paths", p);
  return getJson<{ files: CppLineStat[] }>("/api/autoperf/cppdiffstats?" + qs.toString());
};
