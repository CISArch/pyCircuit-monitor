// Typed fetch helpers for the /api/v1/* endpoints (monitor/api).

/** auto_perf 的三条流水线：性能（原有）/ 多线程档位 / 后端综合。 */
export type Pipeline = "perf" | "mt" | "backend";

const PIPELINE_SUFFIX = /-([0-9a-f]{8})(?:-(mt|backend))?$/;

/** 新目录尾部带 `--<baseline>`；旧目录没有该后缀 = davinci。 */
const BASELINE_SUFFIX = /--([A-Za-z0-9_.-]+)$/;

/** 目录名 → baseline（旧目录无后缀为 davinci）。 */
export function taskBaseline(name: string): string {
  const m = BASELINE_SUFFIX.exec(name);
  return m?.[1] ?? "davinci";
}

/** 剥掉 baseline 后缀后的目录主体（旧目录原样返回）。 */
function taskBody(name: string): string {
  const m = BASELINE_SUFFIX.exec(name);
  return m ? name.slice(0, name.length - m[0].length) : name;
}

/** 目录名 → 流水线（旧目录无后缀、旧 result.json 无 pipeline 字段 = perf）。 */
export function taskPipeline(name: string): Pipeline {
  const m = PIPELINE_SUFFIX.exec(taskBody(name));
  return m?.[2] === "mt" || m?.[2] === "backend" ? m[2] : "perf";
}

/** 目录名 → sha8（先剥掉 -mt/-backend 后缀，再取尾部 8 位）。 */
export function taskSha8(name: string): string {
  const body = taskBody(name);
  const m = PIPELINE_SUFFIX.exec(body);
  return m?.[1] ?? body.slice(-8);
}

/** 队列行与任务目录的匹配键：(sha8, pipeline, baseline) —— 同一 SHA 每个 baseline 各有一条。 */
export function taskKey(sha8: string, pipeline: Pipeline, baseline = "davinci"): string {
  return sha8 + "|" + pipeline + "|" + baseline;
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
  const m = /^task-\d{8}T\d{6,}Z-(.+)-[0-9a-f]{8}(?:-(?:mt|backend))?$/.exec(taskBody(name));
  return m?.[1] ?? null;
}

/** 手动参数（提测时携带的 pycc 旗标 + 运行 env；无参数任务为 null）。 */
export interface TaskParams {
  /** 统一优化选项覆盖（键 = options.yaml 里的类别/选项名） */
  options?: TaskOptionsOverride;
  pycc_args?: string[];
  env?: Record<string, string>;
  /** 队列行携带的 baseline（result.json 的 params 不含该键） */
  baseline?: string;
}

/** 与机器人 commands.params_label 同格式：旗标在前，env 按 key 排序在后。 */
/** 派生键：由统一选项解析而来，详情里不再重复展示。 */
const DERIVED_ENV_PREFIXES = ["PYC_OPT_", "PYC_CPP_PARAMS"];

function isDerivedEnv(key: string): boolean {
  return DERIVED_ENV_PREFIXES.some((p) => key.startsWith(p));
}

export function paramsLabel(p?: TaskParams | null): string {
  if (!p) return "";
  const parts = [...(p.pycc_args ?? [])];
  for (const [cat, values] of Object.entries(p.options ?? {}).sort(([a], [b]) => a.localeCompare(b))) {
    for (const [k, v] of Object.entries(values ?? {}).sort(([a], [b]) => a.localeCompare(b))) {
      parts.push(`${cat}.${k}=${v}`);
    }
  }
  for (const [k, v] of Object.entries(p.env ?? {}).sort(([a], [b]) => a.localeCompare(b))) {
    if (!isDerivedEnv(k)) parts.push(`${k}=${v}`);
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
  gmVerilator?: number | null;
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
  /** backend：Yosys 综合总 cells */
  cells?: number | null;
  /** 提测分组键（同一次提测的三条分线共享；delivery 去分线后缀） */
  group?: string;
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
  /** Chisel/firtool Verilator 参考后端（仅并列展示，不参与一致性判断） */
  verilator_chisel_cycles_per_s?: number | null;
  verilator_chisel_simulated_cycles?: number | null;
  verilator_chisel_error?: string;
  pycircuit_to_verilator_ratio: number;
  common_metrics_match: boolean;
  /** 行级一致性分类（后端投影）：match / diff / error / timeout / unknown */
  consistency?: "match" | "diff" | "error" | "timeout" | "unknown";
  /** C++ 后端是否在预算内跑完；false 表示模拟周期只是部分运行值 */
  cpp_completed?: boolean | null;
  cpp_status?: string;
  error: string;
  verilator_error?: string;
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
  /** baseline；旧 result.json 没有该字段（按目录名 / davinci 处理） */
  baseline?: string;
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
  /** 状态库有 baseline 列时才有；旧库缺省 */
  baseline?: string | null;
  /** 提测分组键 */
  group?: string;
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
  /** program baseline 的用例 id 列表 */
  cases?: string[];
  /** 该 baseline 支持的流水线（缺省视为 perf/mt/backend） */
  pipelines?: string[];
}

export interface BaselinesPayload {
  selected: string;
  default: string;
  /** 轮询自动测试的 baseline 列表 */
  auto?: string[];
  baselines: BaselineInfo[];
}

async function getJson<T>(url: string): Promise<T | null> {
  try {
    const r = await fetch(url, { cache: "no-store" });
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

export const fetchTasks = () => getJson<{
  root: string;
  tasks: TaskSummary[];
  /** 服务端解析的缺省 baseline（URL → registry → env → davinci） */
  defaultBaseline?: string;
}>("/api/v1/tasks");
export const fetchHealth = () => getJson<Health>("/api/v1/health");
export const fetchQueue = () => getJson<Queue>("/api/v1/queue");
export const fetchBaselines = () => getJson<BaselinesPayload>("/api/v1/baselines");
export const fetchTask = (name: string) =>
  getJson<TaskDetail>("/api/v1/tasks/" + encodeURIComponent(name));
export const fetchLogPage = (task: string, path: string, page: number | "last", lines: number) =>
  getJson<LogPage>(
    "/api/v1/tasks/" + encodeURIComponent(task) + "/log?path=" + encodeURIComponent(path) +
    "&page=" + encodeURIComponent(String(page)) +
    "&lines=" + encodeURIComponent(String(lines)),
  );

/** 远端分支 + head SHA（机器人 remote_refs），流水线正则命中预览用。 */
export async function fetchRefs(): Promise<RefRow[]> {
  try {
    const r = await fetch("/api/v1/refs");
    if (!r.ok) return [];
    const d = await r.json();
    return d?.available && Array.isArray(d.branches) ? (d.branches as RefRow[]) : [];
  } catch {
    return [];
  }
}

export const fetchPipelines = () => getJson<PipelinesPayload>("/api/v1/pipelines");

export interface PullInfo {
  number: number;
  branch: string;
  sha: string;
  state: "open" | "closed";
  merged: boolean;
  title: string;
  url: string;
  createdAt: string | null;
  closedAt: string | null;
}

export interface PullsPayload {
  available: boolean;
  repo?: string;
  pulls: PullInfo[];
  fetchedAt?: string | null;
  error?: string;
}

export const fetchPulls = () => getJson<PullsPayload>("/api/v1/pulls");

export type PullIndex = Map<string, PullInfo[]>;

export function indexPulls(pulls: PullInfo[]): PullIndex {
  const index: PullIndex = new Map();
  for (const p of pulls) {
    const list = index.get(p.branch);
    if (list) list.push(p);
    else index.set(p.branch, [p]);
  }
  return index;
}

export function pickPull(
  index: PullIndex,
  branch?: string | null,
  submittedAt?: string | null,
  sha?: string | null,
): PullInfo | null {
  if (!branch) return null;
  const own = index.get(branch);
  if (!own) return null;
  let open: PullInfo | null = null;
  let closed: PullInfo | null = null;
  const at = submittedAt ? Date.parse(submittedAt) : NaN;
  const head = (sha ?? "").toLowerCase();
  for (const p of own) {
    if (p.state === "open") {
      if (!open || p.number > open.number) open = p;
      continue;
    }
    const hit = !isNaN(at)
      ? p.closedAt !== null &&
        Date.parse(p.closedAt) >= at &&
        (p.createdAt === null || Date.parse(p.createdAt) <= at)
      : head !== "" && p.sha.startsWith(head);
    if (hit && (!closed || p.number > closed.number)) closed = p;
  }
  return open ?? closed;
}

/** C++ 生成参数（私有 baseline 生成代码时透传给 pycc 的旗标）。 */
/** 统一优化选项覆盖（generate/build/run），来自提测 knobs 或控制台设置。 */
export interface TaskOptionsOverride {
  generate?: Record<string, unknown>;
  build?: Record<string, unknown>;
  run?: Record<string, unknown>;
}

export interface CppParams {
  hierarchy: "flatten" | "hierarchical";
  noinline: boolean;
  logic_depth: number;
  compile_budget: boolean;
  split: "module" | "none";
  pch: boolean;
  shard_threshold_lines: number;
  shard_threshold_bytes: number;
  shard_max_ast_nodes: number;
}

export interface EmitSettingsPayload {
  cpp_params: CppParams;
  cpp_params_default: CppParams;
  /** 控制台显式保存过的字段；其余字段以默认值作为 placeholder */
  cpp_params_explicit?: Partial<CppParams>;
  /** ui = 控制台保存过；default = 机器人环境默认值 */
  cpp_params_source: "ui" | "default";
}

export const fetchEmitSettings = () => getJson<EmitSettingsPayload>("/api/v1/settings/cpp");

/** PUT /api/v1/settings/cpp：保留机器人返回的状态码（400 非法取值）。 */
export async function saveEmitSettings(
  cppParams: Partial<CppParams>,
): Promise<{ status: number; body: any }> {
  try {
    const r = await fetch("/api/v1/settings/cpp", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cpp_params: cppParams }),
    });
    let parsed: any = null;
    try { parsed = await r.json(); } catch { /* 非 JSON 响应 */ }
    return { status: r.status, body: parsed };
  } catch (e) {
    return { status: 0, body: { ok: false, error: String(e) } };
  }
}

/** 统一优化选项（baselines/options.yaml）：单条选项的清单与各 baseline 生效值。 */
export interface OptionInfo {
  category: "generate" | "build" | "run";
  name: string;
  default: unknown;
  /** 控制台显式保存的覆盖值；null/缺失 = 未覆盖 */
  db?: unknown;
  effective: Record<string, unknown>;
}

export interface SettingsOptionsPayload {
  options: OptionInfo[];
  db: Record<string, Record<string, unknown>>;
}

export const fetchSettingsOptions = () =>
  getJson<SettingsOptionsPayload>("/api/v1/settings/options");

/** PUT /api/v1/settings/options：body 即 db（category → name → value；null 删除覆盖）。 */
export async function saveSettingsOptions(
  db: SettingsOptionsPayload["db"],
): Promise<{ status: number; body: any }> {
  try {
    const r = await fetch("/api/v1/settings/options", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(db),
    });
    let parsed: any = null;
    try { parsed = await r.json(); } catch { /* 非 JSON 响应 */ }
    return { status: r.status, body: parsed };
  } catch (e) {
    return { status: 0, body: { ok: false, error: String(e) } };
  }
}

export interface SavePipelinesBody {
  expected_revision?: string;
  pipelines: { mt: MtConfig; backend: BackendConfig };
}

/** PUT /api/v1/pipelines：保留机器人返回的状态码（400 校验 / 409 revision 冲突）。 */
export async function savePipelines(
  body: SavePipelinesBody,
): Promise<{ status: number; body: any }> {
  try {
    const r = await fetch("/api/v1/pipelines", {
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

/** POST /api/v1/pipelines/probe：检测后端工具（Vivado / Yosys）。 */
export async function probeBackend(): Promise<{ status: number; body: any }> {
  try {
    const r = await fetch("/api/v1/pipelines/probe", {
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
  // 无 result 但库里有终态（如部署重启被杀后标记 fail），按库里的状态显示。
  if (t.status === "fail" || t.status === "timeout") return t.status;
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

/** GET /api/v1/cpp/files：某条任务的快照清单；available=false 表示该任务没存快照。 */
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
  /** 该侧快照所属 baseline（旧快照按 davinci） */
  baseline?: string;
  available: boolean;
  files: number;
  bytes: number;
}

/** GET /api/v1/cpp/diff?base=&target=：两条记录的文件级对比。 */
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

/** GET /api/v1/cpp/diff?...&path=：单个文件的统一 diff（分页返回）。 */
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
  getJson<CppFilesPayload>("/api/v1/cpp/files?task=" + encodeURIComponent(task));

/** 文件级对比；非 2xx（如跨 baseline 409）时把服务端错误一并带回。 */
export async function fetchCppDiffFiles(
  base: string,
  target: string,
): Promise<{ data: CppDiffFilesPayload | null; error: string | null }> {
  try {
    const r = await fetch(
      "/api/v1/cpp/diff?base=" + encodeURIComponent(base) +
      "&target=" + encodeURIComponent(target),
    );
    const body = await r.json().catch(() => null);
    if (!r.ok) return { data: null, error: String(body?.error ?? "HTTP " + r.status) };
    return { data: body as CppDiffFilesPayload, error: null };
  } catch (e) {
    return { data: null, error: String(e) };
  }
}

export const fetchCppFileDiff = (base: string, target: string, path: string, offset = 0, limit?: number) => {
  const qs = new URLSearchParams({ base, target, path });
  if (offset > 0) qs.set("offset", String(offset));
  if (limit != null) qs.set("limit", String(limit));
  return getJson<CppFileDiff>("/api/v1/cpp/diff?" + qs.toString());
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
  return getJson<{ files: CppLineStat[] }>("/api/v1/cpp/stats?" + qs.toString());
};

/** 打包目录上传结果；upload_id 供 POST /tasks 引用。 */
export interface UploadResult {
  upload_id: string;
  name: string;
  size: number;
  sha256: string;
  file_count: number;
  tree: boolean;
}

/** 上传 zip/tar 包（XHR 以便显示进度），成功后返回 upload_id。 */
export function uploadBundle(
  file: File,
  onProgress?: (percent: number) => void,
): Promise<{ ok: boolean; data?: UploadResult; error?: string }> {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/v1/uploads");
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && onProgress) {
        onProgress(Math.round((event.loaded / event.total) * 100));
      }
    };
    xhr.onload = () => {
      let body: unknown = null;
      try { body = JSON.parse(xhr.responseText); } catch { body = null; }
      const payload = body as { error?: string } | null;
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve({ ok: true, data: body as UploadResult });
      } else {
        resolve({ ok: false, error: String(payload?.error ?? "HTTP " + xhr.status) });
      }
    };
    xhr.onerror = () => resolve({ ok: false, error: "网络错误" });
    const form = new FormData();
    form.append("file", file, file.name);
    xhr.send(form);
  });
}
