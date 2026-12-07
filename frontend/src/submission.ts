import type { DisplayStatus, Pipeline, TaskSummary } from "./api";

/** 一次提测中的一条分线（流水线任务）。 */
export interface SubmissionLine {
  pipeline: Pipeline;
  task: TaskSummary & { st: DisplayStatus };
}

/** 一次提测：同 delivery 的三条分线聚合为一行。 */
export interface Submission {
  key: string;
  branch: string | null;
  sha: string | null;
  label: string | null;
  submittedAt: string | null;
  status: DisplayStatus;
  lines: SubmissionLine[];
  perf?: SubmissionLine;
  mt?: SubmissionLine;
  backend?: SubmissionLine;
}

/** delivery_id 去掉分线后缀（:mt / :backend）即提测分组键。 */
export function submissionGroupOf(nameOrDelivery: string): string {
  const base = nameOrDelivery.startsWith("queue:") ? nameOrDelivery.slice(6) : nameOrDelivery;
  return base.replace(/:(mt|backend)$/, "");
}

export function groupOfTask(t: TaskSummary): string {
  const withGroup = t as unknown as { group?: string };
  return withGroup.group ?? submissionGroupOf(t.name);
}

/** 聚合规则：未完成→运行中；任一超时→TIMEOUT；全 pass→PASS；全败→FAIL；其余→PARTIAL。 */
export function aggregateStatus(statuses: DisplayStatus[]): DisplayStatus {
  if (statuses.length === 0) return "interrupted";
  if (statuses.some((s) => s === "running" || s === "queued")) return "running";
  if (statuses.some((s) => s === "timeout")) return "timeout";
  if (statuses.every((s) => s === "pass")) return "pass";
  if (statuses.every((s) => s === "fail")) return "fail";
  if (statuses.every((s) => s === "interrupted")) return "interrupted";
  return "partial";
}

const LINE_ORDER: Pipeline[] = ["perf", "mt", "backend"];

/** 把任务摘要（含每行展示状态）按提测分组；同一分线取最新一条。 */
export function groupSubmissions(
  rows: (TaskSummary & { st: DisplayStatus })[],
): Submission[] {
  const map = new Map<string, Submission>();
  for (const task of rows) {
    const key = groupOfTask(task);
    const pipeline: Pipeline = task.pipeline ?? "perf";
    const line: SubmissionLine = { pipeline, task };
    let sub = map.get(key);
    if (!sub) {
      sub = {
        key,
        branch: task.branch ?? null,
        sha: task.sha ?? null,
        label: task.branch ?? null,
        submittedAt: task.ts ?? null,
        status: task.st,
        lines: [],
      };
      map.set(key, sub);
    }
    sub.lines.push(line);
    if (pipeline === "perf") sub.perf = line;
    else if (pipeline === "mt") sub.mt = line;
    else sub.backend = line;
    if (task.ts && (!sub.submittedAt || task.ts < sub.submittedAt)) sub.submittedAt = task.ts;
    if (!sub.branch && task.branch) sub.branch = task.branch;
    if (!sub.sha && task.sha) sub.sha = task.sha;
  }
  const list = [...map.values()];
  const rank = (s: DisplayStatus) => (s === "running" ? 0 : s === "queued" ? 0 : 1);
  for (const sub of list) {
    sub.lines.sort((a, b) => LINE_ORDER.indexOf(a.pipeline) - LINE_ORDER.indexOf(b.pipeline));
    sub.status = aggregateStatus(sub.lines.map((l) => l.task.st));
  }
  list.sort(
    (a, b) =>
      rank(a.status) - rank(b.status) ||
      Date.parse(b.submittedAt ?? "") - Date.parse(a.submittedAt ?? ""),
  );
  return list;
}

/** cells 数量格式化：≥1e6 → M，≥1e3 → K。 */
export function fmtCells(n: number | null | undefined): string {
  if (n == null) return "---";
  if (n >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
  if (n >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, "") + "K";
  return String(n);
}

/** 多线程最佳优化：4.00x@4线程。 */
export function fmtMtBest(
  speedup: number | null | undefined,
  threads: number | null | undefined,
): string | null {
  if (speedup == null) return null;
  return speedup.toFixed(2) + "x@" + (threads ?? "?") + "线程";
}

