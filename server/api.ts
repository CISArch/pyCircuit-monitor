// Shared auto_perf API middleware — used by the vite dev/preview server
// (vite.config.ts) and the production server (docker/serve.mjs). Node-only
// built-ins, zero npm dependencies. All task paths are validated to stay
// under the configured log root.
//
// Endpoints under /api/autoperf/:
//   GET tasks                      task list + result.json summary (cached 3s)
//   GET task?name=<dir>            full result.json + execution.log tail + files
//   GET cppfiles?task=<dir>        generated C++ file list (cpp/index.json only)
//   GET cppdiff?base=<dir>&target=<dir>[&path=<rel>]  snapshot file list / unified diff
//   GET log?task=<dir>&path=<rel>  raw text of a .log/.txt/.json/.csv/.rpt file
//   GET health                     proxy of the auto_perf bot /api/health
//   GET|PUT pipelines              proxy of the bot /api/pipelines (perf/mt/backend)
//   GET|PUT settings               proxy of the bot /api/settings (C++ emit hierarchy)
//   POST pipelines/probe           proxy of the bot /api/pipelines/probe (tool check)
//   GET queue                      pending/running rows from the state DB (optional)
//   GET file|head|count            .mlir access for the IR graph view
import { createReadStream } from 'node:fs'
import { createHash } from 'node:crypto'
import { gzip, gunzipSync } from 'node:zlib'
import { readFile, readdir, stat, open as openFile } from 'node:fs/promises'
import { homedir } from 'node:os'
import { join, resolve, sep } from 'node:path'
import { Transform } from 'node:stream'
import { pipeline } from 'node:stream/promises'

export interface AutoPerfApiOptions {
  /** task log root (task-* dirs); default env AUTO_PERF_LOG_DIR or /tmp/auto_perf_logs */
  logRoot?: string
  /** auto_perf bot base URL for the health proxy; default env AUTO_PERF_API_BASE */
  apiBase?: string
  /** optional sqlite state DB for queue details; default env AUTO_PERF_STATE_DB */
  stateDb?: string
}

type Next = () => void
type Middleware = (req: any, res: any, next: Next) => void

function geomean(xs: number[]): number | null {
  if (!xs.length) return null
  let s = 0
  for (const x of xs) s += Math.log(x)
  return Math.exp(s / xs.length)
}

function tsFromTaskName(name: string): string | null {
  const m = /^task-(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})\d+Z-/.exec(name)
  if (!m) return null
  return `${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${m[6]}Z`
}

/** auto_perf 的三条流水线；旧任务目录无后缀、result.json 无 pipeline 字段 → perf。 */
export type Pipeline = 'perf' | 'mt' | 'backend'

/** 新目录尾部带 `--<baseline>`；旧目录没有该后缀，一律视为 davinci。 */
const BASELINE_SUFFIX = /--([A-Za-z0-9_.-]+)$/

/** 目录名尾部形态：`-<sha8>[-mt|-backend][--<baseline>]`。 */
function taskNameMeta(name: string): { sha8: string; pipeline: Pipeline; baseline: string } {
  const bm = BASELINE_SUFFIX.exec(name)
  const body = bm ? name.slice(0, name.length - bm[0].length) : name
  const m = /-([0-9a-f]{8})(?:-(mt|backend))?$/.exec(body)
  const suffix = m?.[2]
  return {
    sha8: m?.[1] ?? body.slice(-8),
    pipeline: suffix === 'mt' || suffix === 'backend' ? suffix : 'perf',
    baseline: bm?.[1] ?? 'davinci',
  }
}

function asPipeline(v: unknown): Pipeline | null {
  return v === 'perf' || v === 'mt' || v === 'backend' ? v : null
}

async function findMlirFiles(dir: string, base: string, out: string[], depth = 0): Promise<void> {
  if (depth > 4) return
  let entries: import('node:fs').Dirent[]
  try {
    entries = await readdir(dir, { withFileTypes: true })
  } catch {
    return
  }
  for (const e of entries) {
    const rel = base ? `${base}/${e.name}` : e.name
    if (e.isDirectory()) {
      // Task-root cpp/ holds the generated-source snapshot (index.json + gz);
      // it can never contain .mlir, so do not walk its ~1000 files.
      if (depth === 0 && e.name === 'cpp') continue
      await findMlirFiles(join(dir, e.name), rel, out, depth + 1)
    } else if (e.name.endsWith('.mlir')) out.push(rel)
  }
}

function summarizeResult(result: any, namePipeline: Pipeline, nameBaseline = 'davinci'): Record<string, unknown> {
  const rows: any[] = Array.isArray(result?.rows) ? result.rows : []
  const cps: number[] = []
  const pv: number[] = []
  let matchN = 0
  for (const r of rows) {
    if (typeof r?.cycles_per_s === 'number' && r.cycles_per_s > 0) cps.push(r.cycles_per_s)
    if (typeof r?.pycircuit_to_verilator_ratio === 'number' && r.pycircuit_to_verilator_ratio > 0) {
      pv.push(r.pycircuit_to_verilator_ratio)
    }
    if (r?.common_metrics_match) matchN++
  }
  const mt = result?.mt ?? null
  const backend = result?.backend ?? null
  const utilization = backend?.vivado?.utilization ?? null
  return {
    pipeline: asPipeline(result?.pipeline) ?? namePipeline,
    baseline: typeof result?.baseline === 'string' && result.baseline ? result.baseline : nameBaseline,
    status: result?.status ?? null,
    stage: result?.stage ?? null,
    error: result?.error || null,
    branch: result?.branch ?? null,
    sha: result?.sha ?? null,
    author: result?.author ?? null,
    commitUrl: result?.commit_url ?? null,
    gmCps: geomean(cps),
    gmPV: geomean(pv),
    matchN,
    rowN: rows.length,
    totalSeconds: typeof result?.total_seconds === 'number' ? result.total_seconds : null,
    compileSeconds: typeof result?.compile_seconds === 'number' ? result.compile_seconds : null,
    matrixSeconds: typeof result?.matrix_seconds === 'number' ? result.matrix_seconds : null,
    areaTop: result?.area_top ?? null,
    // 手动参数（pycc 旗标 + env；无参数任务为 null）
    params: result?.params ?? null,
    // mt：最佳线程档与加速比（列表摘要列用）
    bestSpeedup: typeof mt?.best_speedup === 'number' ? mt.best_speedup : null,
    bestThreads: typeof mt?.best_threads === 'number' ? mt.best_threads : null,
    // backend：Vivado LUT（无则列表显示「工具不可用」）
    vivadoLut: typeof utilization?.lut === 'number' ? utilization.lut : null,
  }
}

// ---- generated C++ snapshots: index + line diff ---------------------------
//
// A task's generated sources are persisted as
//   <task>/cpp/index.json + <task>/cpp/files/<rel>
// with {path, size, sha1, stored} per file, so two tasks can be compared
// without touching the (large, uncompressed) source trees.
// Files are stored verbatim (plain text); older tasks kept them gzipped.

export interface CppIndexEntry {
  path: string
  size: number
  sha1: string
}

export interface CppIndex {
  module: string | null
  generatedAt: string | null
  /** 快照所属 baseline；旧快照没有该字段 */
  baseline: string | null
  totalBytes: number
  files: CppIndexEntry[]
}

export type CppFileStatus = 'same' | 'changed' | 'added' | 'removed'

export interface DiffLine {
  t: ' ' | '+' | '-'
  s: string
  o?: number
  n?: number
}

export interface DiffHunk {
  oldStart: number
  oldLines: number
  newStart: number
  newLines: number
  lines: DiffLine[]
}

export interface LineDiff {
  additions: number
  deletions: number
  truncated: boolean
  hunks: DiffHunk[]
}

/** Coerce a parsed index.json into the shape the API relies on; null if unusable. */
function asCppIndex(raw: any): CppIndex | null {
  if (!raw || !Array.isArray(raw.files)) return null
  const files: CppIndexEntry[] = []
  for (const f of raw.files) {
    if (!f || typeof f.path !== 'string' || !f.path) continue
    files.push({ path: f.path, size: Number(f.size) || 0, sha1: String(f.sha1 ?? '') })
  }
  return {
    module: typeof raw.module === 'string' ? raw.module : null,
    generatedAt: typeof raw.generated_at === 'string' ? raw.generated_at : null,
    baseline: typeof raw.baseline === 'string' && raw.baseline ? raw.baseline : null,
    totalBytes: Number(raw.total_bytes) || files.reduce((s, f) => s + f.size, 0),
    files,
  }
}

/** Longest strictly increasing subsequence of anchor b positions (patience sort). */
function lisAnchors(pairs: Array<[number, number]>): Array<[number, number]> {
  const tails: number[] = []
  const prev = new Array<number>(pairs.length).fill(-1)
  for (let k = 0; k < pairs.length; k++) {
    const bj = pairs[k][1]
    let lo = 0
    let hi = tails.length
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      if (pairs[tails[mid]][1] < bj) lo = mid + 1
      else hi = mid
    }
    if (lo > 0) prev[k] = tails[lo - 1]
    tails[lo] = k
  }
  const out: Array<[number, number]> = []
  for (let k = tails.length ? tails[tails.length - 1] : -1; k >= 0; k = prev[k]) out.push(pairs[k])
  return out.reverse()
}

/** Lines occurring exactly once in both ranges, as an increasing set of anchors. */
function patienceAnchors(
  a: string[], b: string[], aLo: number, aHi: number, bLo: number, bHi: number,
): Array<[number, number]> {
  const bCount = new Map<string, number>()
  const bPos = new Map<string, number>()
  for (let j = bLo; j < bHi; j++) {
    const c = bCount.get(b[j])
    bCount.set(b[j], c === undefined ? 1 : c + 1)
    if (c === undefined) bPos.set(b[j], j)
  }
  const aCount = new Map<string, number>()
  for (let i = aLo; i < aHi; i++) {
    const c = aCount.get(a[i])
    aCount.set(a[i], c === undefined ? 1 : c + 1)
  }
  const pairs: Array<[number, number]> = []
  for (let i = aLo; i < aHi; i++) {
    if (aCount.get(a[i]) !== 1) continue
    const j = bPos.get(a[i])
    if (j === undefined || bCount.get(a[i]) !== 1) continue
    pairs.push([i, j])
  }
  return lisAnchors(pairs)
}

/** Patience walk: trim the common prefix/suffix, anchor on unique common lines
 *  and recurse into the gaps; a gap without anchors becomes a replace block.
 *  The depth guard keeps pathological text from exhausting the call stack. */
function patienceWalk(
  a: string[], b: string[], aLo: number, aHi: number, bLo: number, bHi: number,
  emit: (t: ' ' | '+' | '-', s: string) => void, depth = 0,
): void {
  while (aLo < aHi && bLo < bHi && a[aLo] === b[bLo]) {
    emit(' ', a[aLo])
    aLo++
    bLo++
  }
  let suffix = 0
  while (aHi - suffix > aLo && bHi - suffix > bLo && a[aHi - 1 - suffix] === b[bHi - 1 - suffix]) suffix++
  const aEnd = aHi - suffix
  const bEnd = bHi - suffix
  if (aLo === aEnd) {
    for (let j = bLo; j < bEnd; j++) emit('+', b[j])
  } else if (bLo === bEnd) {
    for (let i = aLo; i < aEnd; i++) emit('-', a[i])
  } else {
    const anchors = depth >= 200 ? [] : patienceAnchors(a, b, aLo, aEnd, bLo, bEnd)
    if (!anchors.length) {
      for (let i = aLo; i < aEnd; i++) emit('-', a[i])
      for (let j = bLo; j < bEnd; j++) emit('+', b[j])
    } else {
      let ai = aLo
      let bi = bLo
      for (const [x, y] of anchors) {
        patienceWalk(a, b, ai, x, bi, y, emit, depth + 1)
        emit(' ', a[x])
        ai = x + 1
        bi = y + 1
      }
      patienceWalk(a, b, ai, aEnd, bi, bEnd, emit, depth + 1)
    }
  }
  for (let k = 0; k < suffix; k++) emit(' ', a[aEnd + k])
}

/** Collects emitted ops into unified hunks (3 context lines, capped output).
 *  Change counts keep accumulating after the cap so the totals stay exact. */
class HunkSink {
  readonly hunks: DiffHunk[] = []
  additions = 0
  deletions = 0
  truncated = false
  private oldNo = 1
  private newNo = 1
  private cur: DiffHunk | null = null
  private oldBase = 0
  private newBase = 0
  private trail = 0
  private pending: DiffLine[] = []
  private out = 0
  private stopped = false
  private readonly maxOut: number
  private readonly context: number

  constructor(maxOut: number, context: number) {
    this.maxOut = maxOut
    this.context = context
  }

  push(t: ' ' | '+' | '-', s: string): void {
    if (t === ' ') {
      const op: DiffLine = { t: ' ', s, o: this.oldNo++, n: this.newNo++ }
      if (this.stopped) return
      if (this.cur) {
        this.cur.lines.push(op)
        this.trail++
        if (this.trail > this.context) {
          // enough context after the last change: park this line for the next hunk
          this.cur.lines.pop()
          this.trail--
          this.close()
          this.pending = [op]
        }
      } else {
        this.pending.push(op)
        if (this.pending.length > this.context) this.pending.shift()
      }
      return
    }
    if (t === '+') this.additions++
    else this.deletions++
    if (this.stopped) return
    if (!this.cur) {
      this.oldBase = this.pending.length ? (this.pending[0].o as number) : this.oldNo
      this.newBase = this.pending.length ? (this.pending[0].n as number) : this.newNo
      this.cur = { oldStart: 0, oldLines: 0, newStart: 0, newLines: 0, lines: [] }
      for (const l of this.pending) this.cur.lines.push(l)
    }
    this.pending = []
    this.trail = 0
    this.cur.lines.push(t === '+' ? { t: '+', s, n: this.newNo++ } : { t: '-', s, o: this.oldNo++ })
    if (this.out + this.cur.lines.length >= this.maxOut) {
      this.stopped = true
      this.truncated = true
      this.close()
    }
  }

  finish(): void {
    this.close()
  }

  private close(): void {
    const cur = this.cur
    this.cur = null
    this.trail = 0
    if (!cur || !cur.lines.length) return
    let oldStart = 0
    let newStart = 0
    let oldLines = 0
    let newLines = 0
    let seenOld = false
    let seenNew = false
    for (const l of cur.lines) {
      if (l.o !== undefined) {
        oldLines++
        if (!seenOld) { oldStart = l.o; seenOld = true }
      }
      if (l.n !== undefined) {
        newLines++
        if (!seenNew) { newStart = l.n; seenNew = true }
      }
    }
    // a hunk with no lines on one side is a pure insertion/deletion: report the
    // position before it, as diff(1) does (-0,0 at the top of a file)
    cur.oldStart = seenOld ? oldStart : Math.max(0, this.oldBase - 1)
    cur.newStart = seenNew ? newStart : Math.max(0, this.newBase - 1)
    cur.oldLines = oldLines
    cur.newLines = newLines
    this.hunks.push(cur)
    this.out += cur.lines.length
  }
}

const CPP_DIFF_MAX_TEXT = 8 * 1024 * 1024
const CPP_DIFF_MAX_LINES = 400_000
const CPP_DIFF_CONTEXT = 3
const CPP_DIFF_MAX_OUT = 4000
const CPP_STORED_MAX = 32 * 1024 * 1024
// 单文件 diff 分页：一次最多算这么多行，客户端滚到底再取下一页
const CPP_DIFF_FULL_MAX = 300_000
const CPP_DIFF_PAGE_DEFAULT = 1200
const CPP_DIFF_PAGE_MAX = 3000

/** Unified line diff over two line arrays (no trailing newline required). */
export function diffLines(
  a: string[], b: string[], maxOut = CPP_DIFF_MAX_OUT, context = CPP_DIFF_CONTEXT,
): LineDiff {
  const sink = new HunkSink(maxOut, context)
  patienceWalk(a, b, 0, a.length, 0, b.length, (t, s) => sink.push(t, s))
  sink.finish()
  return { additions: sink.additions, deletions: sink.deletions, truncated: sink.truncated, hunks: sink.hunks }
}

/** Split source text into lines (CRLF stripped) and cap the line count. */
function splitSourceLines(text: string): { lines: string[]; truncated: boolean } {
  if (!text) return { lines: [], truncated: false }
  const lines = text.split('\n')
  if (lines[lines.length - 1] === '') lines.pop()
  for (let i = 0; i < lines.length; i++) {
    if (lines[i].endsWith('\r')) lines[i] = lines[i].slice(0, -1)
  }
  if (lines.length > CPP_DIFF_MAX_LINES) {
    return { lines: lines.slice(0, CPP_DIFF_MAX_LINES), truncated: true }
  }
  return { lines, truncated: false }
}

/** Read one stored source (plain text; legacy tasks gzipped), bounded by the index size and a hard byte cap. */
async function readStoredSource(
  dir: string, entry: CppIndexEntry,
): Promise<{ text: string; truncated: boolean }> {
  const filesDir = resolve(dir, 'cpp', 'files')
  const guard = (full: string): string => {
    if (!full.startsWith(filesDir + sep)) throw new Error('invalid path')
    return full
  }
  const plain = guard(resolve(filesDir, entry.path))
  const gz = guard(resolve(filesDir, entry.path + '.gz'))
  const pst = await stat(plain).catch(() => null)
  const legacy = !pst?.isFile()
  if (legacy) {
    const gst = await stat(gz).catch(() => null)
    if (!gst?.isFile()) throw new Error('stored file missing')
    if (gst.size > CPP_STORED_MAX) throw new Error('stored file too large')
  } else if (pst!.size > CPP_STORED_MAX) {
    throw new Error('stored file too large')
  }
  if (entry.size > CPP_DIFF_MAX_TEXT) throw new Error('file too large to diff')
  const buf = await readFile(legacy ? gz : plain)
  if (legacy) {
    const out = gunzipSync(buf, { maxOutputLength: CPP_DIFF_MAX_TEXT + 1 })
    if (out.length > CPP_DIFF_MAX_TEXT) {
      return { text: out.subarray(0, CPP_DIFF_MAX_TEXT).toString('utf-8'), truncated: true }
    }
    return { text: out.toString('utf-8'), truncated: false }
  }
  if (buf.length > CPP_DIFF_MAX_TEXT) {
    return { text: buf.subarray(0, CPP_DIFF_MAX_TEXT).toString('utf-8'), truncated: true }
  }
  return { text: buf.toString('utf-8'), truncated: false }
}

/** Read the last ~64KB of a file and return its final `maxLines` lines. */
/** 读取请求体（兼容 vite connect 与原生 http 两种情况）。 */
function readBody(req: any, limit = 1 << 20): Promise<string> {
  return new Promise((resolve, reject) => {
    if (typeof req.body === 'string') return resolve(req.body)
    if (req.body && typeof req.body === 'object') return resolve(JSON.stringify(req.body))
    let size = 0
    const chunks: Buffer[] = []
    req.on('data', (c: Buffer) => {
      size += c.length
      if (size > limit) {
        reject(new Error('请求体过大'))
        req.destroy()
        return
      }
      chunks.push(c)
    })
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf-8')))
    req.on('error', reject)
  })
}

/** 回调落点：优先用 AUTO_PERF_CALLBACK_URL，否则按请求 Host 推断。 */
function callbackUrlFor(req: any): string {
  const configured = process.env.AUTO_PERF_CALLBACK_URL
  if (configured) return configured
  const host = req?.headers?.host ?? '127.0.0.1:4173'
  return `http://${host}/api/autoperf/callback`
}

export function autoPerfApi(opts: AutoPerfApiOptions = {}): Middleware {
  const logRoot = resolve(opts.logRoot ?? process.env.AUTO_PERF_LOG_DIR ?? '/tmp/auto_perf_logs')
  const apiBase = (
    opts.apiBase ?? process.env.AUTO_PERF_API_BASE ?? 'http://127.0.0.1:8790'
  ).replace(/\/$/, '')
  const stateDbRaw =
    opts.stateDb ?? process.env.AUTO_PERF_STATE_DB ?? '~/.local/state/auto-perf/state.sqlite3'
  const stateDb = stateDbRaw.startsWith('~')
    ? join(homedir(), stateDbRaw.slice(1))
    : stateDbRaw

  /** 带 ETag 的 JSON 响应：内容未变时回 304（浏览器不重复下载），
   *  较大响应体按需 gzip——按流量计费的链路上省量最明显。 */
  const json = (res: any, code: number, body: unknown, req?: any) => {
    const payload = JSON.stringify(body)
    const etag = '"' + createHash('sha1').update(payload).digest('base64url').slice(0, 20) + '"'
    res.setHeader('ETag', etag)
    res.setHeader('Cache-Control', 'no-cache')
    res.setHeader('Vary', 'Accept-Encoding')
    if (req?.headers?.['if-none-match'] === etag) {
      res.statusCode = 304
      res.end()
      return
    }
    const accepts = String(req?.headers?.['accept-encoding'] ?? '').includes('gzip')
    if (req && accepts && payload.length > 2048) {
      gzip(payload, (err: any, buf: Buffer) => {
        res.statusCode = code
        res.setHeader('Content-Type', 'application/json; charset=utf-8')
        if (err) { res.end(payload); return }
        res.setHeader('Content-Encoding', 'gzip')
        res.end(buf)
      })
      return
    }
    res.statusCode = code
    res.setHeader('Content-Type', 'application/json; charset=utf-8')
    res.end(payload)
  }

  /** Resolve a (task, rel path) pair under the log root; null on escape. */
  const safePath = (task: string, file: string): string | null => {
    const base = resolve(logRoot, task)
    const full = resolve(base, file)
    if (!full.startsWith(logRoot + sep)) return null
    if (full !== base && !full.startsWith(base + sep)) return null
    return full
  }

  // ---- generated C++ snapshots --------------------------------------------
  // one small index.json per task; cached by mtime so list views stay cheap
  const cppIndexCache = new Map<string, { mtimeMs: number; index: CppIndex | null }>()

  async function readCppIndex(name: string, dir: string): Promise<CppIndex | null> {
    const file = join(dir, 'cpp', 'index.json')
    const st = await stat(file).catch(() => null)
    if (!st?.isFile()) return null
    const hit = cppIndexCache.get(name)
    if (hit && hit.mtimeMs === st.mtimeMs) return hit.index
    let index: CppIndex | null = null
    try {
      index = asCppIndex(JSON.parse(await readFile(file, 'utf-8')))
    } catch {
      index = null
    }
    if (cppIndexCache.size >= 256) cppIndexCache.delete(cppIndexCache.keys().next().value as string)
    cppIndexCache.set(name, { mtimeMs: st.mtimeMs, index })
    return index
  }

  /** 任务 baseline：cpp/index.json 优先，其次 result.json，最后目录后缀。 */
  async function taskBaselineOf(name: string, dir: string, index: CppIndex | null): Promise<string> {
    if (index?.baseline) return index.baseline
    try {
      const raw = JSON.parse(await readFile(join(dir, 'result.json'), 'utf-8'))
      if (typeof raw?.baseline === 'string' && raw.baseline) return raw.baseline
    } catch {
      /* 没有 result.json 时按目录名判定 */
    }
    return taskNameMeta(name).baseline
  }

  // computed per-file diffs, so paging through a huge diff does not recompute
  // the whole patience walk per page; snapshots are immutable, entries are LRU.
  const cppDiffCache = new Map<string, {
    additions: number
    deletions: number
    truncated: boolean
    hunks: DiffHunk[]
    flat: Array<{ h: number; line: DiffLine }>
    hunkStart: number[]
  }>()
  const CPP_DIFF_CACHE_MAX = 2

  // per-file line-count stats for the file list: snapshots are immutable, so a
  // pair+path stays valid forever; the cache keeps paging back/forth instant.
  const cppStatCache = new Map<string, { additions: number; deletions: number }>()

  // ---- caches -------------------------------------------------------------
  const TASKS_TTL_MS = 3000
  let tasksCache: { at: number; body: any } | null = null
  let tasksInflight: Promise<any> | null = null

  async function computeTasks(): Promise<any> {
    const tasks: any[] = []
    let entries: string[] = []
    try {
      entries = await readdir(logRoot)
    } catch {
      /* root missing */
    }
    for (const name of entries.filter((e) => e.startsWith('task-')).sort().reverse()) {
      const dir = join(logRoot, name)
      const st = await stat(dir).catch(() => null)
      if (!st?.isDirectory()) continue
      // 列表只给数量：完整清单（每任务数百条）由 /task 按需取
      const files: string[] = []
      await findMlirFiles(dir, '', files)
      const meta = taskNameMeta(name)
      const task: any = {
        name,
        mtime: st.mtimeMs,
        ts: tsFromTaskName(name),
        fileCount: files.length,
        pipeline: meta.pipeline,
        baseline: meta.baseline,
        sha8: meta.sha8,
      }
      const resultFile = join(dir, 'result.json')
      const rstat = await stat(resultFile).catch(() => null)
      if (rstat?.isFile()) {
        try {
          const parsed = JSON.parse(await readFile(resultFile, 'utf-8'))
          Object.assign(task, { hasResult: true }, summarizeResult(parsed, meta.pipeline, meta.baseline))
        } catch {
          task.hasResult = false
        }
      }
      if (!task.hasResult) {
        // no result.json yet: expose log freshness so the UI can show a
        // live-updating running task
        const lg = await stat(join(dir, 'execution.log')).catch(() => null)
        task.hasResult = false
        task.logSize = lg?.size ?? 0
        task.logMtime = lg?.mtimeMs ?? null
      }
      const cpp = await readCppIndex(name, dir)
      task.cppFiles = cpp?.files.length ?? 0
      task.cppBytes = cpp?.totalBytes ?? 0
      tasks.push(task)
    }
    return { root: logRoot, tasks }
  }

  function getTasks(): Promise<any> {
    const now = Date.now()
    if (tasksCache && now - tasksCache.at < TASKS_TTL_MS) return Promise.resolve(tasksCache.body)
    if (tasksInflight) return tasksInflight
    tasksInflight = computeTasks()
      .then((body) => {
        tasksCache = { at: Date.now(), body }
        return body
      })
      .finally(() => {
        tasksInflight = null
      })
    return tasksInflight
  }

  const HEALTH_TTL_MS = 3000
  let healthCache: { at: number; body: any } | null = null

  async function computeHealth(): Promise<any> {
    try {
      const ac = new AbortController()
      const timer = setTimeout(() => ac.abort(), 2500)
      try {
        const r = await fetch(`${apiBase}/api/health`, { signal: ac.signal })
        if (!r.ok) return { ok: false, error: 'bot HTTP ' + r.status }
        const d = (await r.json()) as any
        // 三条流水线：计数按流水线拆分 + 工具可用性（Vivado/Yosys）一并透传
        return {
          ok: true,
          counts: d.counts ?? {},
          counts_by_pipeline: d.counts_by_pipeline ?? {},
          tools: d.tools ?? {},
        }
      } finally {
        clearTimeout(timer)
      }
    } catch (e: any) {
      return { ok: false, error: String(e?.cause?.code ?? e?.message ?? e) }
    }
  }

  function getHealth(): Promise<any> {
    const now = Date.now()
    if (healthCache && now - healthCache.at < HEALTH_TTL_MS) return Promise.resolve(healthCache.body)
    const p = computeHealth().then((body) => {
      healthCache = { at: Date.now(), body }
      return body
    })
    return p
  }

  // The bot's state DB is a WAL database on a read-only mount: opening it
  // in place succeeds but the first prepare() fails (SQLite wants to create
  // -shm). Copy db + sidecars to a writable temp dir (≈15ms for 23MB) and
  // read the copy.
  async function withStateDb<T>(fn: (db: any) => T): Promise<T> {
    const { DatabaseSync } = await import('node:sqlite')
    const { mkdir, copyFile, rm } = await import('node:fs/promises')
    const { tmpdir } = await import('node:os')
    const dir = join(tmpdir(), 'pycircuit-monitor-state')
    await mkdir(dir, { recursive: true })
    const copy = join(dir, 'state.sqlite3')
    await copyFile(stateDb, copy)
    for (const suffix of ['-wal', '-shm']) {
      try {
        await copyFile(stateDb + suffix, copy + suffix)
      } catch {
        await rm(copy + suffix, { force: true })
      }
    }
    const db = new DatabaseSync(copy, { timeout: 2000 } as any)
    try {
      return fn(db)
    } finally {
      db.close()
    }
  }

  async function readQueueRows(): Promise<any> {
    return withStateDb((db) => {
      // 三条流水线后状态库多出 pipeline 列；旧库没有该列时退回原查询
      const cols = (db.prepare('PRAGMA table_info(tasks)').all() as any[]).map((c) => c.name)
      const pipelineCol = cols.includes('pipeline') ? ', pipeline' : ''
      const baselineCol = cols.includes('baseline') ? ', baseline' : ''
      // 手动参数单独存 task_params 表；旧库没有该表时不 join
      const tables = (db.prepare("SELECT name FROM sqlite_master WHERE type='table'").all() as any[])
        .map((r) => String(r.name))
      const joinParams = tables.includes('task_params')
        ? ' LEFT JOIN task_params p ON p.delivery_id = t.delivery_id'
        : ''
      const paramsCol = joinParams ? ", p.params_json" : ''
      const rows = db
        .prepare(
          `SELECT t.delivery_id, t.branch, t.sha, t.status, t.created_at, t.started_at${pipelineCol}${baselineCol}${paramsCol}
           FROM tasks t${joinParams}
           WHERE t.status IN ('pending','running') ORDER BY t.id`,
        )
        .all() as any[]
      return rows.map((r) => {
        if (!r.params_json) return r
        try { r.params = JSON.parse(r.params_json) } catch { /* ignore */ }
        delete r.params_json
        return r
      })
    })
  }

  async function computeQueue(): Promise<any> {
    const file = await stat(stateDb).catch(() => null)
    if (!file?.isFile()) return { available: false, stateDb }
    try {
      return { available: true, rows: await readQueueRows() }
    } catch (e: any) {
      // transient inconsistency between db and -wal copies: retry once
      try {
        await new Promise((r) => setTimeout(r, 120))
        return { available: true, rows: await readQueueRows() }
      } catch (e2: any) {
        return { available: false, stateDb, error: String(e2?.message ?? e2) }
      }
    }
  }

  // 远端分支名 + head SHA（机器人轮询 GitHub 写入 remote_refs），供输入框补全
  let refsCache: { at: number; body: any } | null = null
  async function computeRefs(): Promise<any> {
    const file = await stat(stateDb).catch(() => null)
    if (!file?.isFile()) return { available: false, branches: [] }
    try {
      const rows = await withStateDb((db) =>
        db.prepare('SELECT branch, sha FROM remote_refs ORDER BY branch').all(),
      )
      return { available: true, branches: rows }
    } catch (e: any) {
      return { available: false, branches: [], error: String(e?.message ?? e) }
    }
  }
  function getRefs(): Promise<any> {
    const now = Date.now()
    if (refsCache && now - refsCache.at < 30000) return Promise.resolve(refsCache.body)
    return computeRefs().then((body) => { refsCache = { at: Date.now(), body }; return body })
  }

  // ---- /best: the Feishu bot's 最佳 view ----------------------------------
  // For every remote branch at its current head SHA, take the newest finished
  // task at that exact SHA and average its rows (arithmetic mean, same as
  // feishu._average_metrics), sorted by P/V ratio desc; untested branches last.
  const BEST_TTL_MS = 10000
  const bestCache = new Map<string, { at: number; body: any }>()
  const bestInflight = new Map<string, Promise<any>>()

  async function computeBest(baseline: string): Promise<any> {
    const file = await stat(stateDb).catch(() => null)
    if (!file?.isFile()) return { available: false, stateDb, baseline }
    return withStateDb((db) => {
      const refs = db.prepare('SELECT branch, sha FROM remote_refs ORDER BY branch').all() as any[]
      const pick = db.prepare(
        `SELECT id, status, finished_at, started_at, result_json FROM tasks
         WHERE branch = ? AND sha = ? AND status IN ('pass','partial','fail','timeout')
         ORDER BY id DESC LIMIT 20`,
      )
      // 同一 SHA 可能同时有 perf/mt/backend 三个任务；P/V 排名只取该 baseline 的 perf 那条
      const pickPerf = (branch: string, sha: string): { rec: any; result: any } | null => {
        for (const rec of pick.all(branch, sha) as any[]) {
          let result: any = null
          try { result = JSON.parse(rec.result_json) } catch { /* ignore */ }
          if ((asPipeline(result?.pipeline) ?? 'perf') !== 'perf') continue
          if ((typeof result?.baseline === 'string' ? result.baseline : 'davinci') !== baseline) continue
          return { rec, result }
        }
        return null
      }
      const mean = (rows: any[], key: string, skip?: string): number | null => {
        const vals: number[] = []
        for (const r of rows) {
          if (skip && r?.[skip]) continue
          const v = r?.[key]
          if (typeof v === 'number' && isFinite(v)) vals.push(v)
        }
        return vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null
      }
      const entries = refs.map((ref: any) => {
        const hit = pickPerf(ref.branch, ref.sha)
        if (!hit) return { branch: ref.branch, sha: ref.sha, tested: false }
        const rec = hit.rec
        const result = hit.result
        const tr = Array.isArray(result?.rows) ? result.rows : []
        const anyDiff = tr.some((r: any) => r && r.common_metrics_match === false)
        return {
          branch: ref.branch,
          sha: ref.sha,
          tested: true,
          status: rec.status,
          finishedAt: rec.finished_at,
          startedAt: rec.started_at,
          pycircuit: mean(tr, 'cycles_per_s', 'error'),
          verilator: mean(tr, 'verilator_cycles_per_s', 'verilator_error'),
          ratio: mean(tr, 'pycircuit_to_verilator_ratio'),
          matchN: tr.filter((r: any) => r?.common_metrics_match === true).length,
          rowN: tr.length,
          mismatch: anyDiff,
          totalSeconds: typeof result?.total_seconds === 'number' ? result.total_seconds : null,
          taskDir: String(result?.local_log_dir ?? '').split('/').pop() || null,
        }
      })
      const rank = (e: any) =>
        e.tested ? (e.ratio == null ? Number.MAX_SAFE_INTEGER - 1 : -e.ratio) : Number.MAX_SAFE_INTEGER
      entries.sort((a: any, b: any) => rank(a) - rank(b) || String(a.branch).localeCompare(String(b.branch)))
      return {
        available: true,
        baseline,
        generatedAt: new Date().toISOString(),
        total: entries.length,
        tested: entries.filter((e: any) => e.tested).length,
        entries,
      }
    })
  }

  function getBest(baseline: string): Promise<any> {
    const now = Date.now()
    const hit = bestCache.get(baseline)
    if (hit && now - hit.at < BEST_TTL_MS) return Promise.resolve(hit.body)
    const inflight = bestInflight.get(baseline)
    if (inflight) return inflight
    const p = computeBest(baseline)
      .then((body) => { bestCache.set(baseline, { at: Date.now(), body }); return body })
      .finally(() => { bestInflight.delete(baseline) })
    bestInflight.set(baseline, p)
    return p
  }

  const QUEUE_TTL_MS = 3000
  let queueCache: { at: number; body: any } | null = null
  let queueInflight: Promise<any> | null = null

  function getQueue(): Promise<any> {
    const now = Date.now()
    if (queueCache && now - queueCache.at < QUEUE_TTL_MS) return Promise.resolve(queueCache.body)
    if (queueInflight) return queueInflight
    queueInflight = computeQueue()
      .then((body) => { queueCache = { at: Date.now(), body }; return body })
      .finally(() => { queueInflight = null })
    return queueInflight
  }

  // ---- baseline registry（runner /api/baselines，缓存 60s） ----------------
  const BASELINES_TTL_MS = 60000
  let baselinesCache: { at: number; body: any } | null = null
  let baselinesInflight: Promise<any> | null = null

  async function computeBaselines(): Promise<any> {
    try {
      const ac = new AbortController()
      const timer = setTimeout(() => ac.abort(), 3000)
      try {
        const r = await fetch(`${apiBase}/api/baselines`, { signal: ac.signal })
        if (!r.ok) return null
        return await r.json()
      } finally {
        clearTimeout(timer)
      }
    } catch {
      return null
    }
  }

  function getBaselines(): Promise<any> {
    const now = Date.now()
    if (baselinesCache && now - baselinesCache.at < BASELINES_TTL_MS) {
      return Promise.resolve(baselinesCache.body)
    }
    if (baselinesInflight) return baselinesInflight
    baselinesInflight = computeBaselines()
      .then((body) => { baselinesCache = { at: Date.now(), body }; return body })
      .finally(() => { baselinesInflight = null })
    return baselinesInflight
  }

  /** baseline 缺省链：URL ?baseline= → registry default → env → davinci。 */
  async function defaultBaseline(url: URL): Promise<string> {
    const asked = (url.searchParams.get('baseline') ?? '').trim()
    if (asked) return asked
    const registry = await getBaselines()
    const regDefault = typeof registry?.default === 'string' ? registry.default.trim() : ''
    if (regDefault) return regDefault
    const envDefault = String(process.env.AUTO_PERF_DEFAULT_BASELINE ?? '').trim()
    return envDefault || 'davinci'
  }

  return function autoPerfHandler(req: any, res: any, next: Next): void {
    const url = new URL(req.url ?? '/', 'http://localhost')
    if (!url.pathname.startsWith('/api/autoperf/')) return next()

    if (url.pathname === '/api/autoperf/tasks') {
      void (async () => {
        const [body, defaultId] = await Promise.all([getTasks(), defaultBaseline(url)])
        json(res, 200, { ...body, defaultBaseline: defaultId }, req)
      })()
      return
    }

    if (url.pathname === '/api/autoperf/health') {
      void getHealth().then((body) => json(res, 200, body, req))
      return
    }

    // Baseline registry: read-only proxy of the runner's /api/baselines.
    if (url.pathname === '/api/autoperf/baselines' && req.method === 'GET') {
      void (async () => {
        const ac = new AbortController()
        const timer = setTimeout(() => ac.abort(), 10000)
        try {
          const r = await fetch(`${apiBase}/api/baselines`, { signal: ac.signal })
          const text = await r.text()
          res.statusCode = r.status
          res.setHeader('Content-Type', 'application/json; charset=utf-8')
          res.setHeader('Cache-Control', 'no-store')
          res.end(text || '{}')
        } catch (e: any) {
          const msg = e?.name === 'AbortError' ? '机器人响应超时（10s）' : String(e?.cause?.code ?? e?.message ?? e)
          json(res, 502, { ok: false, error: msg })
        } finally {
          clearTimeout(timer)
        }
      })()
      return
    }

    // 生成参数：C++ 发射层级模式（flatten / hierarchical），GET 读取 / PUT 保存；
    // 透传机器人状态码（400 非法取值）。
    if (url.pathname === '/api/autoperf/settings') {
      const method = String(req.method ?? 'GET').toUpperCase()
      if (method !== 'GET' && method !== 'PUT') {
        return json(res, 405, { ok: false, error: 'settings 只支持 GET/PUT' })
      }
      void (async () => {
        let body: string | undefined
        if (method === 'PUT') {
          try {
            body = await readBody(req)
          } catch {
            return json(res, 400, { ok: false, error: '请求体过大' })
          }
        }
        const ac = new AbortController()
        const timer = setTimeout(() => ac.abort(), 20000)
        try {
          const r = await fetch(`${apiBase}/api/settings`, {
            method,
            headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
            body,
            signal: ac.signal,
          })
          const text = await r.text()
          res.statusCode = r.status
          res.setHeader('Content-Type', 'application/json; charset=utf-8')
          res.setHeader('Cache-Control', 'no-store')
          res.end(text || '{}')
        } catch (e: any) {
          const msg = e?.name === 'AbortError' ? '机器人响应超时（20s）' : String(e?.cause?.code ?? e?.message ?? e)
          json(res, 502, { ok: false, error: msg })
        } finally {
          clearTimeout(timer)
        }
      })()
      return
    }

    // 流水线配置：GET 读取 / PUT 保存 / POST probe 检测工具。
    // 完全透传机器人的状态码与响应体（400 校验失败、409 revision 冲突都原样给前端）。
    if (url.pathname === '/api/autoperf/pipelines' || url.pathname === '/api/autoperf/pipelines/probe') {
      const probe = url.pathname.endsWith('/probe')
      const method = String(req.method ?? 'GET').toUpperCase()
      if (probe && method !== 'POST') return json(res, 405, { ok: false, error: 'probe 需要 POST' })
      if (!probe && method !== 'GET' && method !== 'PUT') {
        return json(res, 405, { ok: false, error: 'pipelines 只支持 GET/PUT' })
      }
      void (async () => {
        let body: string | undefined
        if (method === 'PUT' || method === 'POST') {
          try {
            body = await readBody(req)
          } catch {
            return json(res, 400, { ok: false, error: '请求体过大' })
          }
        }
        const ac = new AbortController()
        const timer = setTimeout(() => ac.abort(), 20000)
        try {
          const r = await fetch(`${apiBase}/api/pipelines${probe ? '/probe' : ''}`, {
            method,
            headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
            body,
            signal: ac.signal,
          })
          const text = await r.text()
          res.statusCode = r.status
          res.setHeader('Content-Type', 'application/json; charset=utf-8')
          res.setHeader('Cache-Control', 'no-store')
          res.end(text || '{}')
        } catch (e: any) {
          const msg = e?.name === 'AbortError' ? '机器人响应超时（20s）' : String(e?.cause?.code ?? e?.message ?? e)
          json(res, 502, { ok: false, error: msg })
        } finally {
          clearTimeout(timer)
        }
      })()
      return
    }

    if (url.pathname === '/api/autoperf/queue') {
      void getQueue().then((body) => json(res, 200, body, req))
      return
    }

    if (url.pathname === '/api/autoperf/refs') {
      void getRefs().then((body) => json(res, 200, body, req))
      return
    }

    // 手动提测：转发机器人 Local API（POST /api/tasks + commit [+ pipelines]），错误原样透传
    if (url.pathname === '/api/autoperf/submit' && req.method === 'POST') {
      void (async () => {
        let commit = ''
        let pipelines: unknown
        let baseline = ''
        let params: unknown
        try {
          const raw = await readBody(req)
          const body = JSON.parse(raw || '{}')
          commit = String(body?.commit ?? '').trim()
          pipelines = body?.pipelines
          baseline = String(body?.baseline ?? '').trim()
          params = body?.params
        } catch {
          json(res, 400, { ok: false, error: '请求体不是合法 JSON' })
          return
        }
        if (!commit) {
          json(res, 400, { ok: false, error: '请输入分支名或至少 7 位 commit SHA' })
          return
        }
        // pipelines 缺省 = "auto"（全部流水线）；显式给出时只接受 auto 或
        // ["perf","mt","backend"] 的子集，其余原样交给机器人校验。
        if (pipelines !== undefined && pipelines !== 'auto') {
          if (!Array.isArray(pipelines) || pipelines.some((p) => !asPipeline(p))) {
            json(res, 400, { ok: false, error: 'pipelines 只接受 "auto" 或 ["perf","mt","backend"] 的子集' })
            return
          }
        }
        // 手动参数：与飞书手动指令同语法 —— 空格分隔的 `-旗标[=值]` / `NAME=值`
        // 字符串，或 {pycc_args, env} 对象；原样转发，由机器人侧校验。
        if (params !== undefined && params !== null && params !== '') {
          const okParams = (typeof params === 'string' && params.trim().length > 0) ||
            (typeof params === 'object' && !Array.isArray(params))
          if (!okParams) {
            json(res, 400, { ok: false, error: 'params 需为参数字符串（pycc 旗标 / NAME=值，空格分隔）或 {pycc_args, env} 对象' })
            return
          }
        }
        // registry 约束：program baseline 只支持其 pipelines（如仅 perf）
        if (Array.isArray(pipelines) && pipelines.length) {
          const registry = await getBaselines()
          const chosen = baseline ||
            (typeof registry?.default === 'string' ? registry.default.trim() : '') ||
            String(process.env.AUTO_PERF_DEFAULT_BASELINE ?? '').trim() || 'davinci'
          const spec = Array.isArray(registry?.baselines)
            ? registry.baselines.find((b: any) => b?.id === chosen)
            : null
          const allowed: Pipeline[] | null = Array.isArray(spec?.pipelines)
            ? spec.pipelines.map((p: unknown) => asPipeline(p)).filter((p: Pipeline | null): p is Pipeline => p !== null)
            : null
          if (allowed && allowed.length) {
            const bad = (pipelines as Pipeline[]).filter((p) => !allowed.includes(p))
            if (bad.length) {
              const label = spec?.mode === 'program' ? 'program baseline' : 'baseline'
              json(res, 200, {
                ok: false,
                error: `${chosen} ${label} 只支持 ${allowed.join(' / ')} 流水线`,
              })
              return
            }
          }
        }
        const callback = callbackUrlFor(req)
        const ac = new AbortController()
        const timer = setTimeout(() => ac.abort(), 25000)
        try {
          const r = await fetch(`${apiBase}/api/tasks`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              commit,
              callback_url: callback,
              ...(pipelines !== undefined ? { pipelines } : {}),
              ...(baseline ? { baseline } : {}),
              ...(params !== undefined && params !== null && params !== '' ? { params } : {}),
            }),
            signal: ac.signal,
          })
          const text = await r.text()
          let payload: any = null
          try { payload = JSON.parse(text) } catch { /* not json */ }
          if (!r.ok) {
            json(res, 200, { ok: false, error: payload?.error ?? `机器人返回 HTTP ${r.status}` })
            return
          }
          refsCache = null // 入队后刷新补全列表
          json(res, 200, {
            ok: true,
            taskId: payload?.task_id ?? null,
            branch: payload?.branch ?? commit,
            sha: payload?.sha ?? null,
            tasks: payload?.tasks ?? null,
            warnings: payload?.warnings ?? [],
            params: payload?.params ?? null,
          })
        } catch (e: any) {
          const msg = e?.name === 'AbortError' ? '机器人响应超时（25s）' : String(e?.message ?? e)
          json(res, 200, { ok: false, error: msg })
        } finally {
          clearTimeout(timer)
        }
      })()
      return
    }

    // 机器人完成回调落点（我们以轮询为主，这里只确认收到）
    if (url.pathname === '/api/autoperf/callback' && req.method === 'POST') {
      void readBody(req).finally(() => json(res, 200, { ok: true }))
      return
    }

    // 历史最高 P/V 纪录曲线：仅全 pass 任务，按测试时间排序，只保留刷新最高值的点（阶跃）
    if (url.pathname === '/api/autoperf/pvcurve') {
      void (async () => {
        const baseline = await defaultBaseline(url)
        const body: any = await getTasks()
        const rows = (body.tasks ?? [])
          // 只统计当前 baseline；缺失 baseline 的旧数据按 davinci 处理
          .filter((t: any) => (t.baseline ?? 'davinci') === baseline)
          // P/V 是 perf 流水线的指标；mt 的基线行虽同结构，但不进 P/V 纪录曲线
          .filter((t: any) => (t.pipeline ?? 'perf') === 'perf')
          // partial/fail/timeout 的 P/V 不代表完整跑分，不进纪录曲线
          .filter((t: any) => t.status === 'pass')
          .filter((t: any) => t.hasResult && typeof t.gmPV === 'number' && t.ts)
          .sort((a: any, b: any) => Date.parse(a.ts) - Date.parse(b.ts))
        const points: any[] = []
        let best = -Infinity
        for (const t of rows) {
          if (t.gmPV <= best) continue
          best = t.gmPV
          points.push({ ts: t.ts, pv: t.gmPV, branch: t.branch ?? '', sha: t.sha ?? '', task: t.name })
        }
        return { total: rows.length, points, baseline }
      })()
        .then((body) => json(res, 200, body, req))
        .catch((e) => json(res, 200, { total: 0, points: [], error: String(e?.message ?? e) }))
      return
    }

    if (url.pathname === '/api/autoperf/best') {
      void defaultBaseline(url)
        .then((baseline) => getBest(baseline))
        .then((body) => json(res, 200, body, req))
        .catch((e) => json(res, 200, { available: false, error: String(e?.message ?? e) }))
      return
    }

    // 单个任务的 pass dump 文件清单（IR 图谱页按需取，避免列表接口带 6MB）
    if (url.pathname === '/api/autoperf/taskfiles') {
      const name = url.searchParams.get('task') ?? ''
      const dir = safePath(name, '')
      if (!dir) return json(res, 403, { error: 'path escapes log root' })
      void (async () => {
        const st = await stat(dir).catch(() => null)
        if (!st?.isDirectory()) return json(res, 404, { error: 'unknown task' })
        const files: string[] = []
        await findMlirFiles(dir, '', files)
        json(res, 200, { files }, req)
      })()
      return
    }

    // 生成 C++ 快照的文件清单（只读 cpp/index.json，绝不遍历 files/）
    if (url.pathname === '/api/autoperf/cppfiles') {
      const name = url.searchParams.get('task') ?? ''
      const dir = safePath(name, '')
      if (!dir) return json(res, 403, { error: 'path escapes log root' })
      void (async () => {
        const st = await stat(dir).catch(() => null)
        if (!st?.isDirectory()) return json(res, 404, { error: 'unknown task' })
        const index = await readCppIndex(name, dir)
        json(res, 200, {
          available: !!index,
          task: name,
          ...(index?.module ? { module: index.module } : {}),
          ...(index?.generatedAt ? { generatedAt: index.generatedAt } : {}),
          totalBytes: index?.totalBytes ?? 0,
          files: index?.files ?? [],
        }, req)
      })()
      return
    }

    // 两个任务的快照对比：不带 path 给文件级状态，带 path 给单个文件的逐行 diff
    if (url.pathname === '/api/autoperf/cppdiff') {
      const baseName = url.searchParams.get('base') ?? ''
      const targetName = url.searchParams.get('target') ?? ''
      const rel = url.searchParams.get('path')
      const offsetRaw = Number(url.searchParams.get('offset'))
      const limitRaw = Number(url.searchParams.get('limit'))
      const offset = Number.isFinite(offsetRaw) ? Math.max(0, Math.floor(offsetRaw)) : 0
      const limit = Number.isFinite(limitRaw) && limitRaw > 0
        ? Math.min(CPP_DIFF_PAGE_MAX, Math.floor(limitRaw))
        : CPP_DIFF_PAGE_DEFAULT
      const baseDir = safePath(baseName, '')
      const targetDir = safePath(targetName, '')
      if (!baseDir || !targetDir) return json(res, 403, { error: 'path escapes log root' })
      void (async () => {
        const [baseSt, targetSt] = await Promise.all([
          stat(baseDir).catch(() => null),
          stat(targetDir).catch(() => null),
        ])
        if (!baseSt?.isDirectory() || !targetSt?.isDirectory()) {
          return json(res, 404, { error: 'unknown task' })
        }
        const [baseIndex, targetIndex] = await Promise.all([
          readCppIndex(baseName, baseDir),
          readCppIndex(targetName, targetDir),
        ])
        const [baseBaseline, targetBaseline] = await Promise.all([
          taskBaselineOf(baseName, baseDir, baseIndex),
          taskBaselineOf(targetName, targetDir, targetIndex),
        ])
        if (baseBaseline !== targetBaseline) {
          return json(res, 409, { error: `跨 baseline 不可比较：${baseBaseline} vs ${targetBaseline}` })
        }
        const side = (task: string, index: CppIndex | null, baseline: string) => ({
          task,
          baseline,
          available: !!index,
          files: index?.files.length ?? 0,
          bytes: index?.totalBytes ?? 0,
        })
        const statusOf = (a?: CppIndexEntry, b?: CppIndexEntry): CppFileStatus =>
          !a ? 'added' : !b ? 'removed' : a.sha1 && a.sha1 === b.sha1 ? 'same' : 'changed'

        if (rel === null || rel === '') {
          const baseFiles = new Map((baseIndex?.files ?? []).map((f) => [f.path, f]))
          const targetFiles = new Map((targetIndex?.files ?? []).map((f) => [f.path, f]))
          const paths = [...new Set([...baseFiles.keys(), ...targetFiles.keys()])].sort()
          const summary: Record<CppFileStatus, number> = { same: 0, changed: 0, added: 0, removed: 0 }
          const files = paths.map((p) => {
            const a = baseFiles.get(p)
            const b = targetFiles.get(p)
            const status = statusOf(a, b)
            summary[status]++
            return { path: p, status, baseSize: a?.size ?? 0, targetSize: b?.size ?? 0 }
          })
          return json(res, 200, {
            base: side(baseName, baseIndex, baseBaseline),
            target: side(targetName, targetIndex, targetBaseline),
            files,
            summary,
          }, req)
        }

        const a = baseIndex?.files.find((f) => f.path === rel)
        const b = targetIndex?.files.find((f) => f.path === rel)
        if (!a && !b) return json(res, 404, { error: 'path not in index' })
        const status = statusOf(a, b)
        if (status === 'same') {
          return json(res, 200, {
            path: rel, status, baseSize: a?.size ?? 0, targetSize: b?.size ?? 0,
            additions: 0, deletions: 0, truncated: false,
            totalLines: 0, offset: 0, limit, nextOffset: 0, hasMore: false, hunks: [],
          }, req)
        }
        try {
          // 整份 diff 只算一次并缓存（快照不可变），翻页从缓存切片
          const cacheKey = baseName + '\u0000' + targetName + '\u0000' + rel
          let entry = cppDiffCache.get(cacheKey)
          if (!entry) {
            const [left, right] = await Promise.all([
              a ? readStoredSource(baseDir, a) : Promise.resolve({ text: '', truncated: false }),
              b ? readStoredSource(targetDir, b) : Promise.resolve({ text: '', truncated: false }),
            ])
            const leftLines = splitSourceLines(left.text)
            const rightLines = splitSourceLines(right.text)
            const diff = diffLines(leftLines.lines, rightLines.lines, CPP_DIFF_FULL_MAX)
            const flat: Array<{ h: number; line: DiffLine }> = []
            const hunkStart: number[] = []
            for (let hi = 0; hi < diff.hunks.length; hi++) {
              hunkStart.push(flat.length)
              for (const line of diff.hunks[hi].lines) flat.push({ h: hi, line })
            }
            entry = {
              additions: diff.additions,
              deletions: diff.deletions,
              truncated: left.truncated || right.truncated || leftLines.truncated || rightLines.truncated || diff.truncated,
              hunks: diff.hunks,
              flat,
              hunkStart,
            }
            while (cppDiffCache.size >= CPP_DIFF_CACHE_MAX) {
              cppDiffCache.delete(cppDiffCache.keys().next().value as string)
            }
            cppDiffCache.set(cacheKey, entry)
          }
          const totalLines = entry.flat.length
          const start = Math.min(offset, totalLines)
          let end = Math.min(totalLines, start + limit)
          // 尽量在上下文行处切页，避免把一个增删块拆到两页
          if (end < totalLines && entry.flat[end - 1] && entry.flat[end]
            && entry.flat[end].h === entry.flat[end - 1].h && entry.flat[end].line.t !== ' ') {
            const stop = Math.min(totalLines, end + limit)
            let k = end
            while (k < stop && entry.flat[k].line.t !== ' ') k++
            if (k < stop) end = k
          }
          const hunks: DiffHunk[] = []
          for (let i = start; i < end;) {
            const hi = entry.flat[i].h
            let j = i + 1
            while (j < end && entry.flat[j].h === hi) j++
            const src = entry.hunks[hi]
            const whole = i === entry.hunkStart[hi] && j === entry.hunkStart[hi] + src.lines.length
            if (whole) {
              hunks.push(src)
            } else {
              let oldStart = src.oldStart
              let newStart = src.newStart
              for (let k = entry.hunkStart[hi]; k < i; k++) {
                if (entry.flat[k].line.o !== undefined) oldStart++
                if (entry.flat[k].line.n !== undefined) newStart++
              }
              let oldLines = 0
              let newLines = 0
              for (let k = i; k < j; k++) {
                if (entry.flat[k].line.o !== undefined) oldLines++
                if (entry.flat[k].line.n !== undefined) newLines++
              }
              hunks.push({
                oldStart: oldLines ? oldStart : Math.max(0, oldStart - 1),
                oldLines,
                newStart: newLines ? newStart : Math.max(0, newStart - 1),
                newLines,
                lines: entry.flat.slice(i, j).map((x) => x.line),
              })
            }
            i = j
          }
          return json(res, 200, {
            path: rel,
            status,
            baseSize: a?.size ?? 0,
            targetSize: b?.size ?? 0,
            additions: entry.additions,
            deletions: entry.deletions,
            truncated: entry.truncated,
            totalLines,
            offset: start,
            limit,
            nextOffset: end,
            hasMore: end < totalLines,
            hunks,
          }, req)
        } catch (e: any) {
          const msg = String(e?.message ?? e)
          const code = msg.includes('too large') ? 413 : msg.includes('missing') ? 404 : msg.includes('invalid') ? 403 : 400
          return json(res, code, { error: msg })
        }
      })()
      return
    }

    // 文件列表的「行数变化」列：只统计 +/- 行数，不返回 hunk（按可见页批量取）
    if (url.pathname === '/api/autoperf/cppdiffstats') {
      const baseName = url.searchParams.get('base') ?? ''
      const targetName = url.searchParams.get('target') ?? ''
      const paths = [...new Set(url.searchParams.getAll('paths'))].slice(0, 80)
      const baseDir = safePath(baseName, '')
      const targetDir = safePath(targetName, '')
      if (!baseDir || !targetDir) return json(res, 403, { error: 'path escapes log root' })
      void (async () => {
        const [baseSt, targetSt] = await Promise.all([
          stat(baseDir).catch(() => null),
          stat(targetDir).catch(() => null),
        ])
        if (!baseSt?.isDirectory() || !targetSt?.isDirectory()) {
          return json(res, 404, { error: 'unknown task' })
        }
        const [baseIndex, targetIndex] = await Promise.all([
          readCppIndex(baseName, baseDir),
          readCppIndex(targetName, targetDir),
        ])
        const [baseBaseline, targetBaseline] = await Promise.all([
          taskBaselineOf(baseName, baseDir, baseIndex),
          taskBaselineOf(targetName, targetDir, targetIndex),
        ])
        if (baseBaseline !== targetBaseline) {
          return json(res, 409, { error: `跨 baseline 不可比较：${baseBaseline} vs ${targetBaseline}` })
        }
        const baseFiles = new Map((baseIndex?.files ?? []).map((f) => [f.path, f]))
        const targetFiles = new Map((targetIndex?.files ?? []).map((f) => [f.path, f]))
        const files: any[] = []
        for (const rel of paths) {
          const a = baseFiles.get(rel)
          const b = targetFiles.get(rel)
          if (!a && !b) { files.push({ path: rel, error: 'not in snapshot' }); continue }
          if (a && b && a.sha1 && a.sha1 === b.sha1) {
            files.push({ path: rel, status: 'same', additions: 0, deletions: 0 })
            continue
          }
          const key = baseName + '\u0000' + targetName + '\u0000' + rel
          const cached = cppStatCache.get(key)
          if (cached) { files.push({ path: rel, ...cached }); continue }
          try {
            const [left, right] = await Promise.all([
              a ? readStoredSource(baseDir, a) : Promise.resolve({ text: '', truncated: false }),
              b ? readStoredSource(targetDir, b) : Promise.resolve({ text: '', truncated: false }),
            ])
            // maxOut=1：只统计行数，不保留 hunk，内存与返回体积都很小
            const diff = diffLines(
              splitSourceLines(left.text).lines,
              splitSourceLines(right.text).lines,
              1,
            )
            const stats = { additions: diff.additions, deletions: diff.deletions }
            if (cppStatCache.size >= 5000) {
              cppStatCache.delete(cppStatCache.keys().next().value as string)
            }
            cppStatCache.set(key, stats)
            files.push({ path: rel, ...stats })
          } catch (e: any) {
            files.push({ path: rel, error: String(e?.message ?? e) })
          }
        }
        json(res, 200, { files }, req)
      })()
      return
    }

    if (url.pathname === '/api/autoperf/task') {
      const name = url.searchParams.get('name') ?? ''
      const dir = safePath(name, '')
      if (!dir) return json(res, 403, { error: 'path escapes log root' })
      void (async () => {
        const st = await stat(dir).catch(() => null)
        if (!st?.isDirectory()) return json(res, 404, { error: 'unknown task' })
        const files: string[] = []
        await findMlirFiles(dir, '', files)
        let entries: string[] = []
        try {
          entries = (await readdir(dir)).filter((e) => e !== 'pass_ir')
        } catch {
          /* ignore */
        }
        let result: any = null
        try {
          result = JSON.parse(await readFile(join(dir, 'result.json'), 'utf-8'))
        } catch {
          /* not finished yet */
        }
        const lg = await stat(join(dir, 'execution.log')).catch(() => null)
        const cpp = await readCppIndex(name, dir)
        json(res, 200, {
          name,
          ts: tsFromTaskName(name),
          result,
          summary: result ? summarizeResult(result, taskNameMeta(name).pipeline, taskNameMeta(name).baseline) : null,
          logSize: lg?.size ?? 0,
          logMtime: lg?.mtimeMs ?? null,
          fileCount: files.length,
          cppFiles: cpp?.files.length ?? 0,
          cppBytes: cpp?.totalBytes ?? 0,
          entries,
        }, req)
      })()
      return
    }

    if (url.pathname === '/api/autoperf/log') {
      const task = url.searchParams.get('task') ?? ''
      const file = url.searchParams.get('path') ?? ''
      const full = safePath(task, file)
      if (!full) return json(res, 403, { error: 'path escapes log root' })
      if (!/\.(log|txt|json|jsonl|csv|rpt)$/.test(full)) {
        return json(res, 400, { error: 'only .log/.txt/.json/.jsonl/.csv/.rpt files' })
      }
      const CAP = 8 * 1024 * 1024
      const pageRaw = url.searchParams.get('page')
      const pageSize = Math.min(Math.max(Number(url.searchParams.get('lines')) || 100, 20), 500)
      void (async () => {
        try {
          const st = await stat(full)
          if (!st.isFile()) return json(res, 404, { error: 'not a file' })
          const fh = await openFile(full, 'r')
          try {
            const len = Math.min(CAP, st.size)
            const buf = Buffer.alloc(len)
            const { bytesRead } = await fh.read(buf, 0, len, st.size - len)
            const text = buf.subarray(0, bytesRead).toString('utf-8')
            const truncated = st.size > CAP
            if (pageRaw !== null) {
              // paginated mode: page is 1-based, or "last" for the newest page;
              // pages are counted over the (up to 8MB) tail window
              const all = text.length ? text.split('\n') : []
              if (all.length > 1 && all[all.length - 1] === '') all.pop()
              const totalPages = Math.max(1, Math.ceil(all.length / pageSize))
              const page =
                pageRaw === 'last' ? totalPages : Math.min(Math.max(Number(pageRaw) || 1, 1), totalPages)
              const start = (page - 1) * pageSize
              return json(res, 200, {
                path: file,
                size: st.size,
                truncated,
                totalLines: all.length,
                totalPages,
                page,
                pageSize,
                startLine: start + 1,
                lines: all.slice(start, start + pageSize),
              }, req)
            }
            // legacy full-text mode
            return json(res, 200, { path: file, size: st.size, truncated, text })
          } finally {
            await fh.close()
          }
        } catch (e) {
          json(res, 404, { error: String(e) })
        }
      })()
      return
    }

    if (url.pathname === '/api/autoperf/count') {
      // pre-fetch estimate: SSA-def count + largest single function, streamed
      // server-side so the client can skip oversized dumps without downloading
      const task = url.searchParams.get('task') ?? ''
      const file = url.searchParams.get('path') ?? ''
      const full = safePath(task, file)
      if (!full) return json(res, 403, { error: 'path escapes log root' })
      if (!full.endsWith('.mlir')) return json(res, 400, { error: 'only .mlir files' })
      void (async () => {
        try {
          const st = await stat(full)
          let ops = 0, cur = 0, maxOps = 0, maxFunc: string | null = null, curFunc: string | null = null, rem = '', combDepth = 0
          const braces = (line: string) => (line.match(/\{/g) || []).length - (line.match(/\}/g) || []).length
          const onLine = (line: string) => {
            if (combDepth > 0) { combDepth += braces(line); return } // comb region: whole comb = 1 node (rendered collapsed)
            const f = /func\.func\s+@([\w.$-]+)/.exec(line)
            if (f) {
              if (curFunc && cur > maxOps) { maxOps = cur; maxFunc = curFunc }
              curFunc = f[1]; cur = 0
            } else if (/^\s*%[\w.$-]+(:\d+)?\s*=\s*pyc\.comb\b/.test(line)) {
              cur++; ops++; combDepth = braces(line)
            } else if (/^\s*%[\w.$-]+(:\d+)?\s*=/.test(line) && !/^\s*%[\w.$-]+(:\d+)?\s*=\s*pyc\.(wire|alias)\b/.test(line)) { cur++; ops++ }
          }
          for await (const chunk of createReadStream(full, 'utf8')) {
            const lines = (rem + chunk).split('\n')
            rem = lines.pop() ?? ''
            for (const line of lines) onLine(line)
          }
          if (rem) onLine(rem)
          if (curFunc && cur > maxOps) { maxOps = cur; maxFunc = curFunc }
          json(res, 200, { bytes: st.size, ops, maxOps, maxFunc })
        } catch (e) {
          json(res, 404, { error: String(e) })
        }
      })()
      return
    }

    if (url.pathname === '/api/autoperf/file' || url.pathname === '/api/autoperf/head') {
      const task = url.searchParams.get('task') ?? ''
      const file = url.searchParams.get('path') ?? ''
      const full = safePath(task, file)
      if (!full) return json(res, 403, { error: 'path escapes log root' })
      if (!full.endsWith('.mlir')) return json(res, 400, { error: 'only .mlir files' })
      if (url.pathname === '/api/autoperf/head') {
        // read only the first N bytes (module-name detection needs just the head)
        const n = Math.min(Math.max(Number(url.searchParams.get('n')) || 1200, 1), 4096)
        openFile(full, 'r').then(async (fh) => {
          try {
            const buf = Buffer.alloc(n)
            const { bytesRead } = await fh.read(buf, 0, n, 0)
            json(res, 200, { path: file, text: buf.subarray(0, bytesRead).toString('utf-8') })
          } finally { await fh.close() }
        }).catch((e) => json(res, 404, { error: String(e) }))
        return
      }
      // Stream the {"path":...,"text":"..."} body instead of readFile+JSON.stringify:
      // a 60MB pass-IR dump buffered as a JS string plus its JSON copy peaks far
      // above the 128M container cap and OOM-kills the server.
      stat(full)
        .then(() => {
          const dec = new TextDecoder()
          const escRe = /["\\\x00-\x1f]/g
          const esc = (s: string) => s.replace(escRe, (c) => JSON.stringify(c).slice(1, -1))
          const encoder = new Transform({
            transform(chunk: any, _enc: any, cb: (err: any, v?: any) => void) {
              cb(null, esc(dec.decode(chunk, { stream: true })))
            },
            flush(cb: (err: any, v?: any) => void) {
              cb(null, esc(dec.decode()) + '"}')
            },
          })
          res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' })
          res.write('{"path":' + JSON.stringify(file) + ',"text":"')
          pipeline(createReadStream(full), encoder as any, res).catch(() => {
            res.destroy() // headers already sent; truncate so the client fails fast
          })
        })
        .catch((e) => json(res, 404, { error: String(e) }))
      return
    }

    json(res, 404, { error: 'not found' })
  }
}
