import { Alert, AutoComplete, Button, Card, Empty, Input, Progress, Segmented, Select, Space, Table, Tooltip, Typography, Upload, theme } from "antd";
import { UploadOutlined } from "@ant-design/icons";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ColumnsType } from "antd/es/table";
import SubmissionDetail, { StatusTag } from "./SubmissionDetail";
import { fmtCells, fmtMtBest, groupSubmissions, type Submission } from "./submission";
import {
  displayStatus, fetchBaselines, fetchHealth, fetchPulls, fetchQueue, fetchTasks,
  fmtNum, fmtTime, taskBaseline, taskBranch, taskDirTime, taskPipeline, taskSha8,
  indexPulls, pickPull, uploadBundle,
  type BaselineInfo, type DisplayStatus, type Health, type Pipeline, type PullIndex, type PullInfo, type Queue, type QueueRow,
  type TaskSummary, type UploadResult,
} from "./api";

const RUN_MATCH_WINDOW_MS = 15 * 60_000;
const PULLS_REFRESH_MS = 5 * 60_000;

function pullStateLabel(pr: PullInfo): string {
  return pr.state === "open" ? "open" : pr.merged ? "merged" : "closed";
}

const PULL_ENDS = (
  <>
    <circle cx={4} cy={3.5} r={1.6} />
    <circle cx={4} cy={12.5} r={1.6} />
    <circle cx={12} cy={12.5} r={1.6} />
  </>
);

function PullGlyph({ pr }: { pr: PullInfo }) {
  const { token } = theme.useToken();
  const color = pr.state === "open" ? token.colorSuccess : pr.merged ? token.purple6 : token.colorError;
  return (
    <svg
      width={13} height={13} viewBox="0 0 16 16" fill="none" stroke={color}
      strokeWidth={1.3} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"
      style={{ display: "inline-flex", flex: "none", verticalAlign: "-0.15em" }}
    >
      {pr.state === "open" ? (
        <>
          {PULL_ENDS}
          <path d="M4 5.1V10.9" />
          <path d="M12 10.9V5.5C12 4.4 11.1 3.5 10 3.5H8.2" />
          <path d="M9.6 1.9L8 3.5L9.6 5.1" />
        </>
      ) : pr.merged ? (
        <>
          <circle cx="4.5" cy="3.5" r="1.6" />
          <circle cx="4.5" cy="12.5" r="1.6" />
          <circle cx="11.5" cy="8" r="1.6" />
          <path d="M4.5 5.1V10.9M4.5 5.1C4.5 7 6.5 8 9.9 8" />
        </>
      ) : (
        <>
          {PULL_ENDS}
          <path d="M4 5.1V10.9M12 10.9V7.1M10.4 1.9L13.6 5.1M13.6 1.9L10.4 5.1" />
        </>
      )}
    </svg>
  );
}

function BranchName({ name, pr }: { name: string; pr?: PullInfo | null }) {
  if (!pr) return <Typography.Text strong style={{ fontSize: 12.5 }}>{name}</Typography.Text>;
  return (
    <Typography.Text strong style={{ fontSize: 12.5 }}>
      {name}
      <Typography.Link
        href={pr.url}
        target="_blank"
        rel="noopener noreferrer"
        style={{ fontSize: 12.5 }}
        onClick={(e) => e.stopPropagation()}
      >
        (#{pr.number})
        <span style={{ marginLeft: 4 }}><PullGlyph pr={pr} /></span>
      </Typography.Link>
    </Typography.Text>
  );
}

function BranchCell({ s, index }: { s: Submission; index: PullIndex }) {
  const pr = pickPull(index, s.branch, s.submittedAt, s.sha);
  const tip = pr
    ? `#${pr.number} · ${pullStateLabel(pr)} · ${pr.title}`
    : s.label && s.label !== s.branch
      ? s.label
      : undefined;
  return (
    <Tooltip title={tip}>
      <BranchName name={s.branch ?? s.label ?? s.key} pr={pr} />
    </Tooltip>
  );
}

export default function Dashboard(props: {
  onOpenGraph: (task?: string) => void;
  openTask?: string | null;
  onOpenCppDiff?: (task: string) => void;
  baseline: string;
}) {
  const { onOpenGraph, openTask, onOpenCppDiff, baseline } = props;
  const [tasks, setTasks] = useState<TaskSummary[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [health, setHealth] = useState<Health | null>(null);
  const [queue, setQueue] = useState<Queue | null>(null);
  const [selectedSub, setSelectedSub] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState("all");
  const [branchFilter, setBranchFilter] = useState("");
  const [histPage, setHistPage] = useState(1);
  const [histPageSize, setHistPageSize] = useState(10);
  const [submitText, setSubmitText] = useState("");
  const [submitPipelines, setSubmitPipelines] = useState<Pipeline[]>([]);
  const [baselines, setBaselines] = useState<BaselineInfo[]>([]);
  const [submitParams, setSubmitParams] = useState<string>("");
  const [submitBusy, setSubmitBusy] = useState(false);
  const [submitMsg, setSubmitMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [submitWarnings, setSubmitWarnings] = useState<string[]>([]);
  const [submitMode, setSubmitMode] = useState<"commit" | "upload">("commit");
  const [uploadInfo, setUploadInfo] = useState<UploadResult | null>(null);
  const [uploadBusy, setUploadBusy] = useState(false);
  const [uploadPct, setUploadPct] = useState(0);
  const [branches, setBranches] = useState<{ value: string; sha: string }[]>([]);
  const [pulls, setPulls] = useState<PullInfo[]>([]);
  const autoPickedRef = useRef(false);

  const refresh = useCallback(async () => {
    const [t, h] = await Promise.all([fetchTasks(), fetchHealth()]);
    if (t) { setTasks(t.tasks); setLoaded(true); }
    setHealth(h ?? { ok: false, error: "无法连接后端" });
  }, []);

  useEffect(() => {
    void fetchBaselines().then((b) => setBaselines(b?.baselines ?? []));
  }, []);

  const submitSpec = useMemo(
    () => baselines.find((b) => b.id === baseline) ?? null,
    [baselines, baseline],
  );
  const submitPipelinesAllowed = submitSpec?.pipelines ?? null;
  const mtAllowed = !submitPipelinesAllowed || submitPipelinesAllowed.includes("mt");
  useEffect(() => {
    if (!mtAllowed) setSubmitPipelines((prev) => prev.filter((p) => p === "perf"));
  }, [mtAllowed]);

  useEffect(() => {
    void refresh();
    const t1 = setInterval(() => { if (!document.hidden) void refresh(); }, 10000);
    const t2 = setInterval(
      () => { if (!document.hidden) void fetchHealth().then((h) => setHealth(h ?? { ok: false, error: "无法连接后端" })); },
      5000,
    );
    const t3 = setInterval(() => { if (!document.hidden) void fetchQueue().then((q) => q && setQueue(q)); }, 10000);
    void fetchQueue().then((q) => q && setQueue(q));
    return () => { clearInterval(t1); clearInterval(t2); clearInterval(t3); };
  }, [refresh]);

  useEffect(() => {
    (async () => {
      try {
        const r = await fetch("/api/v1/refs");
        if (!r.ok) return;
        const d = await r.json();
        if (d?.available) {
          setBranches((d.branches as { branch: string; sha: string }[]).map((b) => ({ value: b.branch, sha: b.sha })));
        }
      } catch { /* ignore */ }
    })();
  }, []);

  useEffect(() => {
    const load = () => { void fetchPulls().then((p) => setPulls(p?.available ? p.pulls : [])); };
    load();
    const t = setInterval(() => { if (!document.hidden) load(); }, PULLS_REFRESH_MS);
    return () => clearInterval(t);
  }, []);

  const pullIndex = useMemo(() => indexPulls(pulls), [pulls]);

  const newestNoResult = useMemo(() => tasks.find((t) => !t.hasResult)?.name ?? null, [tasks]);

  const queueMatches = useMemo(() => {
    const out = new Map<string, QueueRow>();
    if (!queue?.available) return out;
    const taken = new Set<string>();
    for (const r of queue.rows ?? []) {
      if (r.status !== "running") continue;
      const group = r.group ?? "";
      if (group) {
        // 队列行与任务摘要共享 group 键，精确匹配（重启重跑不失配）
        const byGroup = tasks.filter(
          (t) => !t.hasResult && !taken.has(t.name) && (t.group ?? "") === group,
        );
        if (byGroup.length > 0) {
          taken.add(byGroup[0].name);
          out.set(byGroup[0].name, r);
          continue;
        }
        continue;
      }
      // 旧数据回退：无 group 键时按 sha8 + 目录时刻窗匹配
      if (!r.started_at) continue;
      const sha8 = (r.sha ?? "").slice(0, 8);
      const start = Date.parse(r.started_at);
      let best: { name: string; d: number } | null = null;
      for (const t of tasks) {
        if (t.hasResult || taken.has(t.name)) continue;
        if ((t.group ?? "") === group) continue;
        if ((t.sha8 ?? taskSha8(t.name)) !== sha8) continue;
        if ((t.pipeline ?? taskPipeline(t.name)) !== (r.pipeline ?? "perf")) continue;
        if ((t.baseline ?? taskBaseline(t.name)) !== (r.baseline ?? r.params?.baseline ?? "davinci")) continue;
        const d = Math.abs(taskDirTime(t.name) - start);
        if (!isFinite(d) || d > RUN_MATCH_WINDOW_MS) continue;
        if (!best || d < best.d) best = { name: t.name, d };
      }
      if (best) { taken.add(best.name); out.set(best.name, r); }
    }
    return out;
  }, [queue, tasks]);

  const tableRows = useMemo(() => {
    const queued: TaskSummary[] = (queue?.available ? queue.rows ?? [] : [])
      .filter((r) => r.status === "pending")
      .map((r) => ({
        name: "queue:" + (r.group ?? r.delivery_id), mtime: Date.parse(r.created_at) || 0, ts: r.created_at,
        files: [], hasResult: false, branch: r.branch, sha: r.sha,
        pipeline: r.pipeline ?? undefined, params: r.params ?? undefined, queued: true,
        group: r.group ?? r.delivery_id,
        baseline: r.baseline ?? r.params?.baseline ?? "davinci",
      }));
    const started = tasks.map((t) => ({
      ...t,
      pipeline: t.pipeline ?? taskPipeline(t.name),
      baseline: t.baseline ?? taskBaseline(t.name),
      queued: false,
      branch: t.branch ?? taskBranch(t.name) ?? queueMatches.get(t.name)?.branch,
      sha: t.sha ?? queueMatches.get(t.name)?.sha ?? t.sha8 ?? taskSha8(t.name),
    }));
    return [...queued, ...started];
  }, [tasks, queue, queueMatches]);

  const submissions = useMemo(
    () => groupSubmissions(
      tableRows
        .filter((t) => !baseline || (t.baseline ?? taskBaseline(t.name)) === baseline)
        .map((t) => ({ ...t, st: (t.queued ? "queued" : displayStatus(t, health, newestNoResult, runningNamesOf(queueMatches))) as DisplayStatus })),
    ),
    [tableRows, baseline, health, newestNoResult, queueMatches],
  );

  function runningNamesOf(matches: Map<string, QueueRow>) {
    return queue?.available
      ? new Set([...matches].filter(([, r]) => r.status === "running").map(([name]) => name))
      : new Set<string>();
  }

  const dataSource = useMemo(() => {
    const q = branchFilter.trim().toLowerCase();
    return submissions
      .filter((s) => {
        if (statusFilter !== "all" && s.status !== statusFilter) return false;
        if (!q) return true;
        const pr = pickPull(pullIndex, s.branch, s.submittedAt, s.sha);
        return ((s.branch ?? "") + " " + (s.label ?? "") + " " + s.key + " " + (s.sha ?? "") + " #" + (pr?.number ?? "")).toLowerCase().includes(q);
      });
  }, [submissions, statusFilter, branchFilter, pullIndex]);

  const strike = (
    <Typography.Text type="secondary" delete style={{ opacity: 0.5 }}>---</Typography.Text>
  );

  const columns: ColumnsType<Submission> = [
    {
      title: "分支", width: 200, ellipsis: true,
      render: (_: unknown, s: Submission) => <BranchCell s={s} index={pullIndex} />,
    },
    {
      title: "commit id", width: 100,
      render: (_: unknown, s: Submission) => (
        <Typography.Text code style={{ fontSize: 12 }}>{(s.sha ?? "").slice(0, 8) || "—"}</Typography.Text>
      ),
    },
    { title: "状态", dataIndex: "status", width: 96, render: (st: DisplayStatus) => <StatusTag s={st} /> },
    {
      title: "提测时间", width: 128,
      render: (_: unknown, s: Submission) => <span title={s.key}>{fmtTime(s.submittedAt)}</span>,
    },
    {
      title: "P/V", width: 90, align: "right",
      render: (_: unknown, s: Submission) => s.perf
        ? (s.perf.task.gmPV != null ? s.perf.task.gmPV.toFixed(3) : "—")
        : strike,
    },
    {
      title: "cycle/s 几何均值", width: 130, align: "right",
      render: (_: unknown, s: Submission) => s.perf
        ? (s.perf.task.gmCps != null ? fmtNum(s.perf.task.gmCps) : "—")
        : strike,
    },
    {
      title: "多线程最佳", width: 120, align: "right",
      render: (_: unknown, s: Submission) => {
        if (!s.mt) return strike;
        return fmtMtBest(s.mt.task.bestSpeedup, s.mt.task.bestThreads) ?? strike;
      },
    },
    {
      title: "后端 cells", width: 100, align: "right",
      render: (_: unknown, s: Submission) => s.backend
        ? fmtCells(s.backend.task.cells)
        : strike,
    },
    {
      title: "", width: 70,
      render: (_: unknown, s: Submission) => s.perf && (s.perf.task.fileCount ?? 0) > 0
        ? (
          <Button
            size="small"
            onClick={(e) => { e.stopPropagation(); onOpenGraph(s.perf?.task.name); }}
          >
            图谱
          </Button>
        )
        : null,
    },
  ];

  const selSub = useMemo(
    () => submissions.find((s) => s.key === selectedSub) ?? null,
    [submissions, selectedSub],
  );

  const runningSub = useMemo(
    () => submissions.find((s) => s.status === "running") ?? null,
    [submissions],
  );

  useEffect(() => {
    if (autoPickedRef.current || selectedSub || !runningSub) return;
    autoPickedRef.current = true;
    setSelectedSub(runningSub.key);
  }, [runningSub, selectedSub]);

  useEffect(() => {
    if (!openTask) return;
    const hit = submissions.find((s) => s.lines.some((l) => l.task.name === openTask));
    if (hit) setSelectedSub(hit.key);
  }, [openTask, submissions]);

  const doSubmit = useCallback(async () => {
    const commit = submitText.trim();
    if (!commit || submitBusy) return;
    setSubmitBusy(true);
    setSubmitMsg(null);
    setSubmitWarnings([]);
    try {
      const r = await fetch("/api/v1/tasks", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          commit,
          ...(submitPipelines.length ? { pipelines: submitPipelines } : {}),
          ...(baseline ? { baseline } : {}),
          ...(submitParams.trim() ? { params: submitParams.trim() } : {}),
        }),
      });
      const d = await r.json();
      if (d?.ok) {
        const queued: unknown[] = Array.isArray(d.tasks) ? d.tasks : [];
        setSubmitMsg({ ok: true, text: "已入队：" + String(d.branch ?? commit) + "（" + queued.length + " 条分线）" });
        setSubmitWarnings(Array.isArray(d.warnings) ? d.warnings.map((w: unknown) => String(w)) : []);
        setSubmitText("");
        setSubmitParams("");
        void refresh();
        void fetchQueue().then((q) => q && setQueue(q));
      } else {
        setSubmitMsg({ ok: false, text: String(d?.error ?? "提交失败") });
      }
    } catch (e) {
      setSubmitMsg({ ok: false, text: "提交失败：" + String(e) });
    } finally {
      setSubmitBusy(false);
    }
  }, [submitText, submitPipelines, baseline, submitParams, submitBusy, refresh]);

  const doUpload = useCallback(async (file: File) => {
    setUploadBusy(true);
    setUploadPct(0);
    setUploadInfo(null);
    setSubmitMsg(null);
    const result = await uploadBundle(file, setUploadPct);
    setUploadBusy(false);
    if (result.ok && result.data) setUploadInfo(result.data);
    else setSubmitMsg({ ok: false, text: "上传失败：" + (result.error ?? "未知错误") });
  }, []);

  const doUploadSubmit = useCallback(async () => {
    if (!uploadInfo || submitBusy) return;
    setSubmitBusy(true);
    setSubmitMsg(null);
    setSubmitWarnings([]);
    try {
      const r = await fetch("/api/v1/tasks", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          upload_id: uploadInfo.upload_id,
          ...(submitPipelines.length ? { pipelines: submitPipelines } : {}),
          ...(baseline ? { baseline } : {}),
          ...(submitParams.trim() ? { params: submitParams.trim() } : {}),
        }),
      });
      const d = await r.json();
      if (d?.ok) {
        setSubmitMsg({ ok: true, text: "已入队：" + String(d.branch ?? "upload") + "（" + (Array.isArray(d.tasks) ? d.tasks.length : 0) + " 条分线）" });
        setUploadInfo(null);
        void refresh();
        void fetchQueue().then((q) => q && setQueue(q));
      } else {
        setSubmitMsg({ ok: false, text: String(d?.error ?? "提交失败") });
      }
    } catch (e) {
      setSubmitMsg({ ok: false, text: "提交失败：" + String(e) });
    } finally {
      setSubmitBusy(false);
    }
  }, [uploadInfo, submitPipelines, baseline, submitParams, submitBusy, refresh]);

  return (
    <Space direction="vertical" size={12} style={{ width: "100%" }}>
      <Card size="small" title="手动提测">
        <Space size={8} wrap>
          <Segmented
            size="small"
            value={submitMode}
            onChange={(v) => { setSubmitMode(v as "commit" | "upload"); setSubmitMsg(null); }}
            options={[{ value: "commit", label: "分支 / SHA" }, { value: "upload", label: "上传目录" }]}
          />
          {submitMode === "commit" ? (
          <AutoComplete
            value={submitText}
            options={branches.map((b) => ({ value: b.value, label: b.value }))}
            style={{ width: 340 }}
            onChange={(v) => { setSubmitText(v); setSubmitMsg(null); }}
            filterOption={(input, option) => String(option?.value ?? "").toLowerCase().includes(input.toLowerCase())}
          >
            <Input.Search
              allowClear
              placeholder="分支名，或 ≥7 位 commit SHA"
              enterButton="提交测试"
              loading={submitBusy}
              disabled={submitBusy}
              onSearch={() => void doSubmit()}
            />
          </AutoComplete>
          ) : (
            <>
              <Upload
                accept=".zip,.tar,.tar.gz,.tgz"
                showUploadList={false}
                beforeUpload={(file) => { void doUpload(file as File); return false; }}
              >
                <Button icon={<UploadOutlined />} loading={uploadBusy}>选择压缩包</Button>
              </Upload>
              {uploadBusy && <Progress percent={uploadPct} size="small" style={{ width: 150 }} />}
              {uploadInfo && (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {uploadInfo.name} · {(uploadInfo.size / 1024 / 1024).toFixed(1)} MB
                </Typography.Text>
              )}
              <Button type="primary" size="small" disabled={!uploadInfo || uploadBusy} loading={submitBusy} onClick={() => void doUploadSubmit()}>
                开始提测
              </Button>
            </>
          )}
          <Tooltip
            title={
              !mtAllowed
                ? `${baseline} 为 program baseline，仅支持 ${(submitPipelinesAllowed ?? ["perf"]).join(" / ")}`
                : undefined
            }
          >
            <Select
              mode="multiple" allowClear style={{ minWidth: 170 }}
              placeholder="流水线：默认 auto"
              value={submitPipelines}
              onChange={(v) => setSubmitPipelines(v as Pipeline[])}
              options={[
                { value: "perf", label: "性能" },
                { value: "mt", label: "多线程", disabled: !mtAllowed },
                { value: "backend", label: "后端", disabled: !mtAllowed },
              ]}
            />
          </Tooltip>
          <Tooltip title="手动参数（选填）：与飞书手动指令同语法。`-旗标[=值]` 透传给 pycc 生成，`NAME=值` 作为运行期环境变量；空格分隔多个。">
            <Input
              allowClear style={{ width: 260 }}
              placeholder="参数（选填）：--flag=v A=B …"
              value={submitParams}
              onChange={(e) => { setSubmitParams(e.target.value); setSubmitMsg(null); }}
              onPressEnter={() => void doSubmit()}
            />
          </Tooltip>
          {submitMsg?.ok && <Typography.Text type="success">✓ {submitMsg.text}</Typography.Text>}
        </Space>
        {submitMsg && !submitMsg.ok && (
          <Alert type="error" showIcon style={{ marginBottom: 10, whiteSpace: "pre-wrap" }}
            message="提交失败" description={submitMsg.text} closable onClose={() => setSubmitMsg(null)} />
        )}
        {submitWarnings.length > 0 && (
          <Alert type="warning" showIcon style={{ marginBottom: 10, whiteSpace: "pre-wrap" }}
            message="警告" description={submitWarnings.join("\n")} closable onClose={() => setSubmitWarnings([])} />
        )}
        {runningSub && (
          <Alert
            type="info" showIcon style={{ marginBottom: 10 }}
            message={
              <Space size={10} wrap>
                <StatusTag s="running" />
                <BranchName name={runningSub.branch ?? runningSub.key} pr={pickPull(pullIndex, runningSub.branch, runningSub.submittedAt, runningSub.sha)} />
                <Typography.Text type="secondary">
                  {runningSub.lines.map((l) => l.pipeline).join(" / ")} 运行中
                </Typography.Text>
                <Button type="link" size="small" onClick={() => setSelectedSub(runningSub.key)}>查看 →</Button>
              </Space>
            }
          />
        )}
      </Card>

      <Card
        size="small"
        title={
          <Space size={8} wrap>
            <span>测试历史</span>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>一次提测一行 · 三条分线同行聚合</Typography.Text>
          </Space>
        }
        extra={
          <Space size={8} wrap>
            <Select
              size="small" value={statusFilter}
              onChange={(v) => { setStatusFilter(v as string); }}
              style={{ width: 116 }}
              options={[
                { value: "all", label: "全部状态" }, { value: "pass", label: "PASS" },
                { value: "partial", label: "PARTIAL" }, { value: "fail", label: "FAIL" },
                { value: "timeout", label: "TIMEOUT" }, { value: "running", label: "运行中" },
              ]}
            />
            <Input
              size="small" allowClear placeholder="按分支 / SHA / 提测名过滤…" style={{ width: 220 }}
              value={branchFilter}
              onChange={(e) => { setBranchFilter(e.target.value); }}
            />
          </Space>
        }
      >
        <Table
          size="small"
          rowKey="key"
          columns={columns}
          dataSource={dataSource}
          loading={!loaded}
          pagination={{
            current: histPage,
            pageSize: histPageSize,
            total: dataSource.length,
            size: "small",
            position: ["bottomRight"],
            showSizeChanger: true,
            pageSizeOptions: [10, 20, 50, 100],
            showTotal: (total, range) => `共 ${total} 条 · ${range[0]}–${range[1]}`,
            onChange: (p, ps) => { setHistPage(ps !== histPageSize ? 1 : p); setHistPageSize(ps); },
          }}
          onRow={(s) => ({
            onClick: () => setSelectedSub(s.key),
            style: { cursor: "pointer" },
          })}
          rowClassName={(s) => (s.key === selectedSub ? "row-selected" : "")}
          locale={{ emptyText: <Empty description="没有匹配的提测" /> }}
        />
      </Card>

      {selSub && (
        <SubmissionDetail
          submission={selSub}
          tasks={tasks}
          onOpenGraph={onOpenGraph}
          onOpenCppDiff={onOpenCppDiff}
          onClose={() => setSelectedSub(null)}
        />
      )}
    </Space>
  );
}
