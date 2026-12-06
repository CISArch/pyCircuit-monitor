// 代码对比：任选两条任务记录，比对各自生成的 C++ 源码（文件清单 + 统一 diff）。
import {
  Alert, Button, Card, Empty, Input, Segmented, Select, Space, Spin, Switch, Table, Tag, Tooltip,
  Typography,
} from "antd";
import { SwapOutlined } from "@ant-design/icons";
import type { ColumnsType } from "antd/es/table";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Ref, UIEvent } from "react";
import { tokenizeCpp } from "./cppHighlight";
import "./cppdiff.css";
import {
  fetchCppDiffFiles, fetchCppDiffStats, fetchCppFileDiff, fetchTasks, fmtNum, fmtTime,
  taskBaseline, taskBranch, taskPipeline, taskSha8, type CppDiffFile, type CppDiffFilesPayload,
  type CppDiffHunk, type CppDiffLine, type CppFileDiff, type CppFileStatus, type CppLineStat,
  type Pipeline, type TaskSummary,
} from "./api";

const FILE_STATUS: Record<CppFileStatus, { label: string; color: string }> = {
  changed: { label: "修改", color: "gold" },
  added: { label: "新增", color: "green" },
  removed: { label: "删除", color: "red" },
  same: { label: "相同", color: "default" },
};

const PIPELINE_LABEL: Record<Pipeline, string> = { perf: "性能", mt: "多线程", backend: "后端" };

type StatusFilter = "all" | CppFileStatus;

function fmtBytes(n: number | null | undefined): string {
  if (n == null || !isFinite(n)) return "—";
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
  return (n / 1024 / 1024).toFixed(2) + " MB";
}

/** 文件列表列：行数变化由 stats（按可见页批量取）填充。 */
function fileColumns(stats: Map<string, CppLineStat>): ColumnsType<CppDiffFile> {
  return [
    {
      title: "状态", dataIndex: "status", width: 60,
      render: (s: CppFileStatus) => {
        const m = FILE_STATUS[s] ?? FILE_STATUS.changed;
        return <Tag color={m.color} variant="outlined" style={{ marginInlineEnd: 0 }}>{m.label}</Tag>;
      },
    },
    {
      title: "文件", dataIndex: "path", ellipsis: true,
      render: (p: string) => (
        <Tooltip title={p}><span className="cppdiff-path">{p}</span></Tooltip>
      ),
    },
    {
      title: "行数变化", key: "lines", width: 108, align: "right",
      render: (_: unknown, r: CppDiffFile) => {
        if (r.status === "same") return <span style={{ opacity: 0.4 }}>—</span>;
        const s = stats.get(r.path);
        if (!s) return <span style={{ opacity: 0.45 }}>…</span>;
        if (s.error) {
          return <Tooltip title={s.error}><span style={{ opacity: 0.45 }}>—</span></Tooltip>;
        }
        return (
          <Tooltip title={"新增 " + fmtNum(s.additions) + " 行 / 删除 " + fmtNum(s.deletions) + " 行"}>
            <span className="cppdiff-stat">
              <span className="add">+{fmtNum(s.additions)}</span>
              <span className="del">−{fmtNum(s.deletions)}</span>
            </span>
          </Tooltip>
        );
      },
    },
  ];
}

/** 单行 C++ 词法着色；普通片段直接输出文本，只有着色片段才包 span。 */
function CodeLine({ text }: { text: string }) {
  if (!text) return <> </>;
  return (
    <>
      {tokenizeCpp(text).map((t, i) =>
        t.kind === "plain"
          ? t.text
          : <span key={i} className={"tok-" + t.kind}>{t.text}</span>,
      )}
    </>
  );
}

/** 滚动容器触底回调：距底部 240px 内加载下一页。 */
function onDiffScroll(
  ev: UIEvent<HTMLDivElement>,
  hasMore: boolean,
  loadingMore: boolean,
  onLoadMore: () => void,
) {
  const el = ev.currentTarget;
  if (!hasMore || loadingMore) return;
  if (el.scrollTop + el.clientHeight >= el.scrollHeight - 240) onLoadMore();
}

/** 单栏 diff 尾部：加载中 / 加载更多按钮 / 已显示全部。 */
function DiffFooter({
  hasMore, loadingMore, shown, total, onLoadMore, footRef,
}: {
  hasMore: boolean; loadingMore: boolean; shown: number; total: number;
  onLoadMore: () => void; footRef: Ref<HTMLDivElement>;
}) {
  return (
    <div className="cppdiff-more" ref={footRef}>
      {loadingMore ? (
        <Space size={8}><Spin size="small" /><span>加载中…</span></Space>
      ) : hasMore ? (
        <Button size="small" onClick={onLoadMore}>
          加载更多（已显示 {fmtNum(shown)} / {fmtNum(total)} 行）
        </Button>
      ) : (
        total > 0 && <span>已显示全部 {fmtNum(total)} 行</span>
      )}
    </div>
  );
}

/** 单栏（统一）diff：hunk 头 + 双行号 + 增减着色；滚到底部增量加载。 */
function DiffView({
  hunks, hasMore, loadingMore, shown, total, onLoadMore,
}: {
  hunks: CppDiffHunk[]; hasMore: boolean; loadingMore: boolean;
  shown: number; total: number; onLoadMore: () => void;
}) {
  const footRef = useRef<HTMLDivElement>(null);
  return (
    <div className="cppdiff-code" onScroll={(ev) => onDiffScroll(ev, hasMore, loadingMore, onLoadMore)}>
      {hunks.map((h, hi) => (
        <div className="cppdiff-hunk" key={hi}>
          <div className="cppdiff-hunkhead">
            {"@@ -" + h.oldStart + "," + h.oldLines + " +" + h.newStart + "," + h.newLines + " @@"}
          </div>
          {h.lines.map((line, i) => (
            <div
              key={i}
              className={"cppdiff-line" + (line.t === "+" ? " add" : line.t === "-" ? " del" : "")}
            >
              <span className="ln">{line.o ?? ""}</span>
              <span className="ln">{line.n ?? ""}</span>
              <span className="sg">{line.t === " " ? "" : line.t}</span>
              <span className="tx"><CodeLine text={line.s} /></span>
            </div>
          ))}
        </div>
      ))}
      <DiffFooter hasMore={hasMore} loadingMore={loadingMore} shown={shown} total={total} onLoadMore={onLoadMore} footRef={footRef} />
    </div>
  );
}

type SplitCell = { no: number; text: string; t: " " | "-" | "+" };
type SplitRow = { head: string } | { left: SplitCell | null; right: SplitCell | null };

/** 把 hunk 序列折成左右成对的行：上下文两侧同文；替换块按「先删后加」配对。 */
function splitRows(hunks: CppDiffHunk[]): SplitRow[] {
  const rows: SplitRow[] = [];
  for (const h of hunks) {
    rows.push({
      head: "@@ -" + h.oldStart + "," + h.oldLines + " +" + h.newStart + "," + h.newLines + " @@",
    });
    let i = 0;
    while (i < h.lines.length) {
      const line = h.lines[i];
      if (line.t === " ") {
        rows.push({
          left: { no: line.o ?? 0, text: line.s, t: " " },
          right: { no: line.n ?? 0, text: line.s, t: " " },
        });
        i++;
        continue;
      }
      const dels: CppDiffLine[] = [];
      const adds: CppDiffLine[] = [];
      while (i < h.lines.length && h.lines[i].t === "-") { dels.push(h.lines[i]); i++; }
      while (i < h.lines.length && h.lines[i].t === "+") { adds.push(h.lines[i]); i++; }
      if (!dels.length && !adds.length) { i++; continue; }
      const count = Math.max(dels.length, adds.length);
      for (let k = 0; k < count; k++) {
        rows.push({
          left: dels[k] ? { no: dels[k].o ?? 0, text: dels[k].s, t: "-" } : null,
          right: adds[k] ? { no: adds[k].n ?? 0, text: adds[k].s, t: "+" } : null,
        });
      }
    }
  }
  return rows;
}

/** 双栏（并排）diff：左基线、右目标，行按 hunk 对齐；滚到底部增量加载。 */
function SplitDiff({
  hunks, hasMore, loadingMore, shown, total, onLoadMore,
}: {
  hunks: CppDiffHunk[]; hasMore: boolean; loadingMore: boolean;
  shown: number; total: number; onLoadMore: () => void;
}) {
  const rows = useMemo(() => splitRows(hunks), [hunks]);
  const footRef = useRef<HTMLDivElement>(null);
  return (
    <div className="cppdiff-code cppdiff-code-split" onScroll={(ev) => onDiffScroll(ev, hasMore, loadingMore, onLoadMore)}>
      {rows.map((row, i) => (
        "head" in row ? (
          <div className="cppdiff-hunkhead" key={i}>{row.head}</div>
        ) : (
          <div className="cppdiff-srow" key={i}>
            <div className={"cppdiff-scell" + (row.left?.t === "-" ? " del" : "")}>
              <span className="ln">{row.left?.no ?? ""}</span>
              <span className="sg">{row.left?.t === "-" ? "-" : ""}</span>
              <span className="tx"><CodeLine text={row.left?.text ?? ""} /></span>
            </div>
            <div className={"cppdiff-scell" + (row.right?.t === "+" ? " add" : "")}>
              <span className="ln">{row.right?.no ?? ""}</span>
              <span className="sg">{row.right?.t === "+" ? "+" : ""}</span>
              <span className="tx"><CodeLine text={row.right?.text ?? ""} /></span>
            </div>
          </div>
        )
      ))}
      <DiffFooter hasMore={hasMore} loadingMore={loadingMore} shown={shown} total={total} onLoadMore={onLoadMore} footRef={footRef} />
    </div>
  );
}

export default function CppDiff(props: { baseline: string }) {
  const { baseline } = props;
  const [tasks, setTasks] = useState<TaskSummary[]>([]);
  const [tasksLoading, setTasksLoading] = useState(true);
  const [tasksErr, setTasksErr] = useState(false);
  const [nonce, setNonce] = useState(0);

  const [base, setBase] = useState(() => new URLSearchParams(location.search).get("base") ?? "");
  const [target, setTarget] = useState(() => new URLSearchParams(location.search).get("target") ?? "");

  const [diff, setDiff] = useState<CppDiffFilesPayload | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffErr, setDiffErr] = useState(false);
  /** 服务端拒绝原因（如跨 baseline 的 409） */
  const [diffErrText, setDiffErrText] = useState<string | null>(null);

  const [selPath, setSelPath] = useState<string | null>(null);
  const [patch, setPatch] = useState<CppFileDiff | null>(null);
  const [patchLoading, setPatchLoading] = useState(false);
  const [patchErr, setPatchErr] = useState(false);
  /** 已累积的 hunk（增量加载）与分页游标。 */
  const [hunks, setHunks] = useState<CppDiffHunk[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [nextOffset, setNextOffset] = useState(0);
  const [totalLines, setTotalLines] = useState(0);
  const [loadingMore, setLoadingMore] = useState(false);

  const [onlyChanged, setOnlyChanged] = useState(true);
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [pathFilter, setPathFilter] = useState("");
  const [filePage, setFilePage] = useState(1);
  const [filePageSize, setFilePageSize] = useState(15);

  /** diff 展示模式：单栏（统一）/ 双栏（并排）；支持 ?mode=split 深链。 */
  const [mode, setMode] = useState<"unified" | "split">(
    () => (new URLSearchParams(location.search).get("mode") === "split" ? "split" : "unified"),
  );
  /** 左侧文件列表宽度（可拖拽，双击复位），默认约 1/4 视口。 */
  const [leftWidth, setLeftWidth] = useState(() => {
    const saved = Number(localStorage.getItem("cppdiff.leftWidth"));
    if (saved >= 240) return saved;
    return Math.min(420, Math.max(300, Math.round((window.innerWidth || 1600) * 0.24)));
  });
  const [dragging, setDragging] = useState(false);
  const dragRef = useRef<{ x: number; w: number } | null>(null);
  /** 可见页文件的行数统计；按可见页批量拉取，翻页复用。 */
  const [lineStats, setLineStats] = useState<Map<string, CppLineStat>>(new Map());
  const statReqRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    localStorage.setItem("cppdiff.leftWidth", String(Math.round(leftWidth)));
  }, [leftWidth]);

  /** 深链 / 分享：选择变化同步回 URL（?view=cppdiff&base=…&target=…）。 */
  const syncUrl = useCallback((b: string, t: string) => {
    const p = new URLSearchParams(location.search);
    p.set("view", "cppdiff");
    if (b) p.set("base", b); else p.delete("base");
    if (t) p.set("target", t); else p.delete("target");
    history.replaceState(null, "", location.pathname + "?" + p.toString());
  }, []);

  const pick = useCallback((which: "base" | "target", v: string | undefined) => {
    const next = v ?? "";
    if (which === "base") { setBase(next); syncUrl(next, target); }
    else { setTarget(next); syncUrl(base, next); }
  }, [base, target, syncUrl]);

  const swap = useCallback(() => {
    setBase(target);
    setTarget(base);
    syncUrl(target, base);
  }, [base, target, syncUrl]);

  useEffect(() => {
    let alive = true;
    setTasksLoading(true);
    void fetchTasks().then((d) => {
      if (!alive) return;
      if (d) { setTasks(d.tasks); setTasksErr(false); }
      else setTasksErr(true);
      setTasksLoading(false);
    });
    return () => { alive = false; };
  }, [nonce]);

  // 只列当前 baseline 且含 C++ 快照的记录；新的在前。
  const taskOptions = useMemo(() => {
    const tms = (t: TaskSummary) => (t.ts ? Date.parse(t.ts) : t.mtime) || 0;
    return tasks
      .filter((t) => !t.queued && (t.cppFiles ?? 0) > 0)
      .filter((t) => (t.baseline ?? taskBaseline(t.name)) === baseline)
      .sort((a, b) => tms(b) - tms(a))
      .map((t) => {
        const branch = t.branch ?? taskBranch(t.name) ?? "—";
        const sha = (t.sha ?? t.sha8 ?? taskSha8(t.name)).slice(0, 8);
        const pipe = PIPELINE_LABEL[(t.pipeline ?? taskPipeline(t.name)) as Pipeline] ?? "性能";
        const bl = t.baseline ?? taskBaseline(t.name);
        return {
          value: t.name,
          label: fmtTime(t.ts, t.mtime) + " · " + branch + " · " + sha + " · " + pipe + " · " + bl,
        };
      });
  }, [tasks, baseline]);

  const taskById = useMemo(() => new Map(tasks.map((t) => [t.name, t])), [tasks]);

  useEffect(() => {
    if (!base || !target || base === target) {
      setDiff(null); setDiffErr(false); setDiffLoading(false);
      return;
    }
    let alive = true;
    setDiffLoading(true);
    setDiffErr(false);
    setDiffErrText(null);
    setPatch(null);
    setPatchErr(false);
    setLineStats(new Map());
    statReqRef.current = new Set();
    void fetchCppDiffFiles(base, target).then((res) => {
      if (!alive) return;
      const d = res.data;
      setDiff(d);
      setDiffErr(!d);
      setDiffErrText(res.error);
      setDiffLoading(false);
      if (d) {
        setSelPath((prev) => {
          if (prev && d.files.some((f) => f.path === prev)) return prev;
          return (d.files.find((f) => f.status !== "same") ?? d.files[0])?.path ?? null;
        });
      } else {
        setSelPath(null);
      }
    });
    return () => { alive = false; };
  }, [base, target, nonce]);

  useEffect(() => {
    if (!base || !target || base === target || !selPath) {
      setPatch(null); setPatchErr(false); setPatchLoading(false);
      setHunks([]); setHasMore(false); setNextOffset(0); setTotalLines(0);
      return;
    }
    let alive = true;
    setPatchLoading(true);
    setPatchErr(false);
    setPatch(null);
    setHunks([]);
    setHasMore(false);
    setNextOffset(0);
    setTotalLines(0);
    void fetchCppFileDiff(base, target, selPath).then((d) => {
      if (!alive) return;
      setPatch(d);
      setPatchErr(!d);
      setPatchLoading(false);
      if (d) {
        setHunks(d.hunks);
        setHasMore(d.hasMore ?? false);
        setNextOffset(d.nextOffset ?? 0);
        setTotalLines(d.totalLines ?? 0);
      }
    });
    return () => { alive = false; };
  }, [base, target, selPath, nonce]);

  /** 滚到底部 / 点按钮：取下一页 hunk 并追加。 */
  const loadMore = useCallback(() => {
    if (!base || !target || !selPath || !hasMore || loadingMore) return;
    setLoadingMore(true);
    void fetchCppFileDiff(base, target, selPath, nextOffset).then((d) => {
      if (d) {
        setHunks((prev) => [...prev, ...d.hunks]);
        setHasMore(d.hasMore ?? false);
        setNextOffset(d.nextOffset ?? nextOffset);
      } else {
        setHasMore(false);
      }
      setLoadingMore(false);
    });
  }, [base, target, selPath, hasMore, loadingMore, nextOffset]);

  /** 已累积的可见行数（hunk 头不算）。 */
  const shownLines = useMemo(
    () => hunks.reduce((n, h) => n + h.lines.length, 0),
    [hunks],
  );

  useEffect(() => { setFilePage(1); }, [onlyChanged, statusFilter, pathFilter, diff]);

  const fileRows = useMemo(() => {
    const list = (diff?.files ?? []).filter((f) => !onlyChanged || f.status !== "same");
    const q = pathFilter.trim().toLowerCase();
    return list.filter((f) =>
      (statusFilter === "all" || f.status === statusFilter) &&
      (!q || f.path.toLowerCase().includes(q)),
    );
  }, [diff, onlyChanged, statusFilter, pathFilter]);

  const pageFileRows = useMemo(
    () => fileRows.slice((filePage - 1) * filePageSize, filePage * filePageSize),
    [fileRows, filePage, filePageSize],
  );

  // 「行数变化」按当前可见页批量取（15 条约百毫秒），翻页复用已取结果。
  useEffect(() => {
    if (!base || !target || base === target || diffLoading) return;
    const need = pageFileRows
      .filter((r) => r.status !== "same" && !statReqRef.current.has(r.path))
      .map((r) => r.path);
    if (!need.length) return;
    for (const path of need) statReqRef.current.add(path);
    let alive = true;
    void (async () => {
      for (let i = 0; i < need.length; i += 40) {
        const batch = need.slice(i, i + 40);
        const d = await fetchCppDiffStats(base, target, batch);
        if (!alive) return;
        if (!d?.files) {
          for (const path of batch) statReqRef.current.delete(path);
          continue;
        }
        setLineStats((prev) => {
          const next = new Map(prev);
          for (const s of d.files) next.set(s.path, s);
          return next;
        });
      }
    })();
    return () => { alive = false; };
  }, [base, target, diffLoading, pageFileRows]);

  const columns = useMemo(() => fileColumns(lineStats), [lineStats]);

  const statusOptions = useMemo(() => {
    const s = diff?.summary;
    const changed = s?.changed ?? 0;
    const added = s?.added ?? 0;
    const removed = s?.removed ?? 0;
    const same = s?.same ?? 0;
    const opts = [
      { value: "all", label: "全部 " + (changed + added + removed + (onlyChanged ? 0 : same)) },
      { value: "changed", label: "修改 " + changed },
      { value: "added", label: "新增 " + added },
      { value: "removed", label: "删除 " + removed },
    ];
    if (!onlyChanged) opts.push({ value: "same", label: "相同 " + same });
    return opts;
  }, [diff, onlyChanged]);

  const selFile = useMemo(
    () => diff?.files.find((f) => f.path === selPath) ?? null,
    [diff, selPath],
  );

  const anySnapshot = useMemo(() => tasks.some((t) => (t.cppFiles ?? 0) > 0), [tasks]);
  const noSnapshot = useMemo(() => {
    if (!anySnapshot) return [] as string[];
    return [base, target].filter(Boolean).filter((n) => {
      const t = taskById.get(n);
      return t != null && (t.cppFiles ?? 0) <= 0;
    });
  }, [anySnapshot, base, target, taskById]);

  const missingSide = diff
    ? (!diff.base.available ? "基线" : !diff.target.available ? "目标" : null)
    : null;

  const selectProps = {
    size: "small" as const,
    showSearch: true,
    allowClear: true,
    optionFilterProp: "label",
    loading: tasksLoading,
    options: taskOptions,
    style: { width: 380 },
  };

  return (
    <Space orientation="vertical" size={12} style={{ width: "100%" }}>
      <Card
        size="small"
        title={
          <Space size={10} wrap>
            <span>代码对比</span>
            <Typography.Text type="secondary" style={{ fontSize: 12, fontWeight: 400 }}>
              选择两条记录，比对各自生成的 C++ 源码
            </Typography.Text>
          </Space>
        }
        extra={<Button size="small" onClick={() => setNonce((n) => n + 1)}>刷新</Button>}
      >
        <Space size={8} wrap>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>基线</Typography.Text>
          <Select
            {...selectProps}
            value={base || undefined}
            placeholder={tasksLoading ? "加载任务列表…" : "选择基线记录…"}
            onChange={(v) => pick("base", v)}
          />
          <Tooltip title="交换基线与目标">
            <Button size="small" icon={<SwapOutlined />} onClick={swap} disabled={!base && !target} />
          </Tooltip>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>目标</Typography.Text>
          <Select
            {...selectProps}
            value={target || undefined}
            placeholder={tasksLoading ? "加载任务列表…" : "选择目标记录…"}
            onChange={(v) => pick("target", v)}
          />
        </Space>
        {diff && (
          <Space size={[6, 4]} wrap style={{ marginTop: 10 }}>
            <Tag color="gold" variant="outlined">修改 {diff.summary.changed ?? 0}</Tag>
            <Tag color="green" variant="outlined">新增 {diff.summary.added ?? 0}</Tag>
            <Tag color="red" variant="outlined">删除 {diff.summary.removed ?? 0}</Tag>
            <Tag variant="outlined">相同 {diff.summary.same ?? 0}</Tag>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {fmtNum(diff.files.length)} 个文件 · 基线 {fmtBytes(diff.base.bytes)} / 目标 {fmtBytes(diff.target.bytes)}
            </Typography.Text>
          </Space>
        )}
      </Card>

      {tasksErr && (
        <Alert
          type="error" showIcon message="加载任务列表失败"
          description="无法连接监控服务，请稍后点「刷新」重试。"
        />
      )}
      {!tasksLoading && !tasksErr && taskOptions.length === 0 && (
        <Alert
          type="info" showIcon message="还没有包含 C++ 快照的记录"
          description="任务跑完并保存生成的 C++ 源码后，这里才会出现可选记录。"
        />
      )}
      {noSnapshot.length > 0 && (
        <Alert
          type="warning" showIcon message={noSnapshot.join(" / ") + " 没有 C++ 快照"}
          description="该任务目录里没有 cpp/index.json，无法参与对比。"
        />
      )}

      {!base || !target ? (
        <Card size="small">
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="先选基线记录和目标记录" />
        </Card>
      ) : base === target ? (
        <Card size="small">
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="基线与目标不能是同一条记录" />
        </Card>
      ) : diffLoading ? (
        <Card size="small">
          <div style={{ padding: 40, textAlign: "center" }}><Spin /></div>
        </Card>
      ) : diffErr ? (
        <Alert
          type="error" showIcon message="读取差异失败"
          description={diffErrText ?? "差异接口未返回数据（接口未部署或记录缺失），可点「刷新」重试。"}
        />
      ) : diff && missingSide ? (
        <Alert
          type="warning" showIcon message={missingSide + "记录没有 C++ 快照"}
          description="缺少 cpp/index.json，无法生成差异。"
        />
      ) : diff ? (
        <div className="cppdiff-body">
          <Card
            className="cppdiff-files"
            style={{ width: leftWidth }}
            size="small"
            title={
              <Space size={8}>
                <span>文件列表</span>
                <Typography.Text type="secondary" style={{ fontSize: 12, fontWeight: 400 }}>
                  {fileRows.length}/{diff.files.length}
                </Typography.Text>
              </Space>
            }
            extra={
              <Space size={6}>
                <Switch
                  size="small"
                  checked={onlyChanged}
                  onChange={(on) => {
                    setOnlyChanged(on);
                    if (on && statusFilter === "same") setStatusFilter("all");
                  }}
                />
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>只看变更</Typography.Text>
              </Space>
            }
          >
            <Space size={8} wrap style={{ marginBottom: 8 }}>
              <Segmented
                size="small"
                value={statusFilter}
                options={statusOptions}
                onChange={(v) => setStatusFilter(String(v) as StatusFilter)}
              />
              <Input
                size="small" allowClear placeholder="按路径过滤…" style={{ width: 150 }}
                value={pathFilter}
                onChange={(e) => setPathFilter(e.target.value)}
              />
            </Space>
            <Table
              size="small"
              rowKey="path"
              dataSource={fileRows}
              columns={columns}
              pagination={{
                current: filePage,
                pageSize: filePageSize,
                total: fileRows.length,
                size: "small",
                position: ["bottomRight"],
                showSizeChanger: true,
                pageSizeOptions: [15, 30, 50, 100],
                showTotal: (t, r) => "共 " + t + " 条 · " + r[0] + "–" + r[1],
                onChange: (p, ps) => {
                  if (ps !== filePageSize) { setFilePageSize(ps); setFilePage(1); }
                  else setFilePage(p);
                },
              }}
              onRow={(r) => ({ onClick: () => setSelPath(r.path) })}
              rowClassName={(r) => (r.path === selPath ? "row-selected" : "")}
              locale={{ emptyText: <Empty description="没有匹配的文件" /> }}
            />
          </Card>

          <div
            className={"cppdiff-divider" + (dragging ? " dragging" : "")}
            title="拖动调整左侧宽度（双击复位）"
            onPointerDown={(ev) => {
              ev.preventDefault();
              ev.currentTarget.setPointerCapture(ev.pointerId);
              dragRef.current = { x: ev.clientX, w: leftWidth };
              setDragging(true);
            }}
            onPointerMove={(ev) => {
              const d = dragRef.current;
              if (!d) return;
              const max = Math.max(320, Math.min(window.innerWidth - 480, 1000));
              setLeftWidth(Math.min(Math.max(240, d.w + ev.clientX - d.x), max));
            }}
            onPointerUp={(ev) => {
              if (!dragRef.current) return;
              dragRef.current = null;
              setDragging(false);
              ev.currentTarget.releasePointerCapture(ev.pointerId);
            }}
            onDoubleClick={() => {
              localStorage.removeItem("cppdiff.leftWidth");
              setLeftWidth(Math.min(420, Math.max(300, Math.round(window.innerWidth * 0.24))));
            }}
          />

          <Card
            className="cppdiff-pane"
            size="small"
            title={selFile ? (
              <Space size={8} wrap>
                <Tag
                  color={FILE_STATUS[selFile.status]?.color ?? "default"}
                  variant="outlined" style={{ marginInlineEnd: 0 }}
                >
                  {FILE_STATUS[selFile.status]?.label ?? selFile.status}
                </Tag>
                <span className="cppdiff-path-strong">{selFile.path}</span>
              </Space>
            ) : "差异"}
            extra={patch && !patchErr ? (
              <Space size={10} wrap>
                <Segmented
                  size="small"
                  value={mode}
                  onChange={(v) => setMode(v as "unified" | "split")}
                  options={[{ label: "单栏", value: "unified" }, { label: "双栏", value: "split" }]}
                />
                <Typography.Text type="success" style={{ fontSize: 12 }}>+{fmtNum(patch.additions)}</Typography.Text>
                <Typography.Text type="danger" style={{ fontSize: 12 }}>−{fmtNum(patch.deletions)}</Typography.Text>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {fmtBytes(selFile?.baseSize)} → {fmtBytes(selFile?.targetSize)}
                </Typography.Text>
              </Space>
            ) : null}
          >
            {patchLoading ? (
              <div style={{ padding: 40, textAlign: "center" }}><Spin /></div>
            ) : patchErr ? (
              <Alert
                type="error" showIcon message="读取该文件的差异失败"
                description="接口未部署，或该文件不在快照清单里。"
              />
            ) : !patch ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="从左侧文件列表选一个文件" />
            ) : hunks.length === 0 ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="两侧内容相同（无差异）" />
            ) : (
              <>
                {mode === "split" ? (
                  <SplitDiff
                    hunks={hunks} hasMore={hasMore} loadingMore={loadingMore}
                    shown={shownLines} total={totalLines} onLoadMore={loadMore}
                  />
                ) : (
                  <DiffView
                    hunks={hunks} hasMore={hasMore} loadingMore={loadingMore}
                    shown={shownLines} total={totalLines} onLoadMore={loadMore}
                  />
                )}
                {patch.truncated && (
                  <Alert
                    type="warning" showIcon style={{ marginTop: 8 }}
                    message={"差异过长已截断（累计 +" + fmtNum(patch.additions) + " / −" + fmtNum(patch.deletions) + " 行）"}
                    description="只显示前若干行；完整差异请下载快照文件后本地比对。"
                  />
                )}
              </>
            )}
          </Card>
        </div>
      ) : null}
    </Space>
  );
}
