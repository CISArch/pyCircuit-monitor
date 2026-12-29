import { Alert, Button, Card, Descriptions, Pagination, Space, Table, Tabs, Tag, Tooltip, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import PVChart, { type SparkPoint } from "./PVChart";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchTask, fetchLogPage, fmtDur, fmtNum, taskBaseline,
  type BackendInfo, type LogPage, type MtInfo, type MtRow, type ResultRow, type TaskDetail, type TaskParams, type TaskResult, type TaskSummary,
} from "./api";
import type { DisplayStatus, Pipeline } from "./api";
import type { Submission } from "./submission";

export const STATUS_META: Record<DisplayStatus, { label: string; color: string }> = {
  pass: { label: "PASS", color: "success" },
  partial: { label: "PARTIAL", color: "warning" },
  fail: { label: "FAIL", color: "error" },
  timeout: { label: "TIMEOUT", color: "purple" },
  running: { label: "运行中", color: "processing" },
  queued: { label: "排队", color: "gold" },
  interrupted: { label: "已中断", color: "default" },
};

export const PIPELINE_META: Record<Pipeline, { label: string; color: string; desc: string }> = {
  perf: { label: "性能", color: "blue", desc: "性能主线：双后端吞吐矩阵" },
  mt: { label: "多线程", color: "cyan", desc: "多线程：不同实例池宽档的 cycle/s scaling" },
  backend: { label: "后端", color: "geekblue", desc: "后端综合：Yosys 资源 + Vivado PPA" },
};

export const StatusTag = ({ s }: { s: DisplayStatus }) => {
  const m = STATUS_META[s] ?? STATUS_META.interrupted;
  return <Tag color={m.color} variant="outlined" style={{ marginInlineEnd: 0 }}>{m.label}</Tag>;
};

export const PipelineTag = ({ p }: { p?: Pipeline | null }) => {
  if (!p) return <Tag variant="outlined" style={{ marginInlineEnd: 0 }}>—</Tag>;
  const m = PIPELINE_META[p] ?? PIPELINE_META.perf;
  return <Tag color={m.color} variant="outlined" style={{ marginInlineEnd: 0 }}>{m.label}</Tag>;
};

const mtTierLabel = (t: number | null | undefined) =>
  t == null ? "—" : t === 0 ? "auto" : `${t}`;

/** 行级一致性徽章：预算耗尽超时单独显示 TIMEOUT，不与功能失败混用 ERROR。 */
function ConsistencyTag({ row }: { row: ResultRow }) {
  const kind = row.consistency ?? (row.common_metrics_match ? "match" : row.error ? "error" : "diff");
  if (kind === "match") return <Tag color="success" variant="outlined">MATCH</Tag>;
  if (kind === "timeout") {
    return (
      <Tooltip title={`${row.error || row.verilator_error || "budget exhausted"}：后端未在预算内跑完，未比较 cycles`}>
        <Tag color="warning" variant="outlined">TIMEOUT</Tag>
      </Tooltip>
    );
  }
  if (kind === "diff") return <Tag variant="outlined">DIFF</Tag>;
  return (
    <Tooltip title={String(row.error || row.verilator_error || "")}>
      <Tag color="error" variant="outlined">ERROR</Tag>
    </Tooltip>
  );
}

function runStatusTag(s?: string | null) {
  const map: Record<string, { label: string; color: string }> = {
    pass: { label: "PASS", color: "success" },
    fail: { label: "FAIL", color: "error" },
    timeout: { label: "TIMEOUT", color: "purple" },
    disabled: { label: "未启用", color: "default" },
    "tool-unavailable": { label: "工具不可用", color: "warning" },
    "unsupported-template": { label: "模板不支持", color: "warning" },
  };
  const m = map[s ?? ""] ?? { label: s || "—", color: "default" };
  return <Tag color={m.color} variant="outlined" style={{ marginInlineEnd: 0 }}>{m.label}</Tag>;
}


function ReportList({ paths }: { paths?: string[] }) {
  if (!paths?.length) return null;
  return (
    <div style={{ marginTop: 8 }}>
      <div><Typography.Text type="secondary" style={{ fontSize: 12 }}>报告</Typography.Text></div>
      {paths.map((p) => (
        <div key={p}><Typography.Text code style={{ fontSize: 11.5 }}>{p}</Typography.Text></div>
      ))}
    </div>
  );
}

type MtTableRow = {
  trace_name: string;
  byThread: Map<number, MtRow>;
  bestSpeedup: number | null;
  bestThreads: number | null;
  match: boolean;
  mismatch?: MtRow;
};

function MtSection({ mt }: { mt?: MtInfo }) {
  const threads = useMemo(() => {
    const declared = (mt?.threads ?? []).filter((n) => typeof n === "number");
    if (declared.length) return declared;
    const seen = new Set<number>();
    for (const run of mt?.runs ?? []) for (const r of run.rows ?? []) seen.add(r.threads ?? run.threads);
    return [...seen].sort((a, b) => a - b);
  }, [mt]);

  const rows = useMemo<MtTableRow[]>(() => {
    const map = new Map<string, Map<number, MtRow>>();
    for (const run of mt?.runs ?? []) {
      for (const r of run.rows ?? []) {
        const t = typeof r.threads === "number" ? r.threads : run.threads;
        let byThread = map.get(r.trace_name);
        if (!byThread) {
          byThread = new Map();
          map.set(r.trace_name, byThread);
        }
        byThread.set(t, r);
      }
    }
    return [...map.entries()]
      .map(([trace_name, byThread]) => {
        const all = [...byThread.values()];
        let best: MtRow | null = null;
        for (const r of all) if (!best || (r.speedup ?? 0) > (best.speedup ?? 0)) best = r;
        return {
          trace_name,
          byThread,
          bestSpeedup: best?.speedup ?? null,
          bestThreads: best?.threads ?? null,
          match: all.length > 0 && all.every((r) => r.common_metrics_match),
          mismatch: all.find((r) => !r.common_metrics_match),
        };
      })
      .sort((a, b) => a.trace_name.localeCompare(b.trace_name));
  }, [mt]);

  if (!mt) {
    return <Alert type="warning" showIcon message="该任务没有 mt 结果块（result.json 缺少 mt 字段）" />;
  }

  const columns: ColumnsType<MtTableRow> = [
    { title: "用例 / trace", dataIndex: "trace_name", ellipsis: true, render: (v: string) => v.replace(/\.pto\.trace$/, "") },
    ...threads.map((t) => ({
      title: mtTierLabel(t),
      key: `t${t}`,
      width: 112,
      align: "right" as const,
      render: (_: unknown, r: MtTableRow) => {
        const row = r.byThread.get(t);
        if (!row) return <span style={{ opacity: 0.4 }}>—</span>;
        const text = row.cycles_per_s > 0 ? fmtNum(row.cycles_per_s) : row.error ? "ERROR" : "—";
        return <Tooltip title={row.error || undefined}>{text}</Tooltip>;
      },
    })),
    {
      title: "最佳加速比", width: 120, align: "right",
      render: (_: unknown, r: MtTableRow) => (r.bestSpeedup != null
        ? (
          <Tooltip title={`最佳池宽档 ${mtTierLabel(r.bestThreads)}`}>
            <Typography.Text strong>{r.bestSpeedup.toFixed(2)}×</Typography.Text>
          </Tooltip>
        )
        : "—"),
    },
    {
      title: "MATCH", width: 96, align: "center",
      render: (_: unknown, r: MtTableRow) => (r.match
        ? <Tag color="success" variant="outlined">MATCH</Tag>
        : (
          <Tooltip title={r.mismatch?.error || (r.mismatch?.mismatched_metrics ?? []).join(", ")}>
            <Tag color="error" variant="outlined">{r.mismatch?.error ? "ERROR" : "DIFF"}</Tag>
          </Tooltip>
        )),
    },
  ];

  return (
    <>
      <Descriptions size="small" column={4} bordered style={{ marginBottom: 12 }}
        items={[
          { key: "base", label: "基线档", children: `串行（池宽 ${mtTierLabel(mt.baseline_threads)}）` },
          { key: "best", label: "最佳档", children: mtTierLabel(mt.best_threads) },
          { key: "speedup", label: "最佳加速比", children: mt.best_speedup != null ? `${mt.best_speedup.toFixed(2)}×` : "—" },
          {
            key: "threads", label: "池宽档位",
            children: threads.length ? threads.map((t) => mtTierLabel(t)).join(" / ") : "—",
          },
        ]}
      />
      {mt.best_speedup != null && (
        <Alert
          type="success" showIcon style={{ marginBottom: 12 }}
          message={`最佳池宽档 ${mtTierLabel(mt.best_threads)} · 加速比 ${mt.best_speedup.toFixed(2)}×（几何平均，相对串行基线）`}
        />
      )}
      <Space size={[6, 4]} wrap style={{ marginBottom: 8 }}>
        <Typography.Text strong style={{ fontSize: 12.5 }}>trace × 池宽档</Typography.Text>
        {(mt.runs ?? []).map((run) => (
          <Tooltip
            key={run.threads}
            title={`状态 ${run.status ?? "—"}${run.matrix_seconds != null ? ` · 矩阵 ${fmtDur(run.matrix_seconds)}` : ""}`}
          >
            <Tag
              variant="outlined"
              color={run.status === "pass" ? "success" : run.status === "fail" ? "error" : undefined}
            >
              {mtTierLabel(run.threads)}{run.matrix_seconds != null ? ` · ${fmtDur(run.matrix_seconds)}` : ""}
            </Tag>
          </Tooltip>
        ))}
      </Space>
      <Table
        size="small" rowKey="trace_name" style={{ marginBottom: 12 }}
        dataSource={rows}
        columns={columns}
        pagination={{ pageSize: 10, size: "small", position: ["bottomRight"], showSizeChanger: true, pageSizeOptions: [10, 20, 34] }}
      />
    </>
  );
}

function BackendSection({ info, result }: { info?: BackendInfo; result: TaskResult }) {
  const yosys = info?.yosys;
  const vivado = info?.vivado;
  const area = yosys?.area ?? null;
  const cellRows = useMemo(() => {
    const cells = yosys?.stat?.cells_by_type ?? {};
    const total = Object.values(cells).reduce((a, b) => a + (b || 0), 0);
    return Object.entries(cells)
      .map(([type, count]) => ({ type, count, pct: total > 0 ? (count / total) * 100 : null }))
      .sort((a, b) => b.count - a.count);
  }, [yosys]);
  const topCells = cellRows.slice(0, 10);
  const cellColumns: ColumnsType<{ type: string; count: number; pct: number | null }> = [
    { title: "类型", dataIndex: "type", ellipsis: true },
    { title: "数量", dataIndex: "count", align: "right", width: 110, render: (v: number) => fmtNum(v) },
    { title: "占比", dataIndex: "pct", align: "right", width: 90, render: (v: number | null) => (v != null ? v.toFixed(1) + "%" : "—") },
  ];

  return (
    <Space orientation="vertical" size={12} style={{ width: "100%" }}>
      {result.stage === "tool-unavailable" && (
        <Alert
          type="warning" showIcon
          message="后端工具不可用（Vivado / Yosys 未找到或不可执行）"
          description={result.error || undefined}
        />
      )}
      <Descriptions size="small" column={4} bordered
        items={[
          {
            key: "tv", label: "工具版本",
            children: `Yosys ${info?.tool_versions?.yosys ?? "—"} · Vivado ${info?.tool_versions?.vivado ?? "—"}`,
          },
          { key: "part", label: "part", children: info?.part ?? "—" },
          { key: "clock", label: "时钟", children: info?.clock_ns != null ? `${info.clock_ns} ns` : "—" },
          { key: "top", label: "top", children: info?.top ?? "—" },
          { key: "dir", label: "directive", children: info?.directive ?? "—" },
          { key: "synth", label: "仅综合", children: info?.synth_only ? "是" : "否" },
        ]}
      />

      <Card
        size="small"
        title={
          <Space size={8}>
            <span>Yosys 资源</span>
            {runStatusTag(yosys?.status)}
            {yosys?.seconds != null && (
              <Typography.Text type="secondary" style={{ fontSize: 12, fontWeight: 400 }}>
                {fmtDur(yosys.seconds)}
              </Typography.Text>
            )}
          </Space>
        }
      >
        {yosys ? (
          <>
            <Descriptions size="small" column={4} bordered
              items={[
                { key: "cells", label: "总 cells", children: fmtNum(yosys.stat?.num_cells) },
                { key: "dff", label: "DFF", children: fmtNum(yosys.stat?.dff) },
                { key: "mem", label: "memories", children: fmtNum(yosys.stat?.memories) },
                { key: "bits", label: "wire bits", children: fmtNum(yosys.stat?.num_wire_bits) },
              ]}
            />
            {area && (
              <Descriptions size="small" column={4} bordered style={{ marginTop: 8 }}
                items={[
                  { key: "ast", label: "面积状态", children: runStatusTag(area.status) },
                  {
                    key: "chip", label: "chip_area",
                    children: area.chip_area != null ? `${fmtNum(area.chip_area, 1)} μm²` : "—",
                  },
                  { key: "acells", label: "面积 cells", children: fmtNum(area.cells) },
                  { key: "asec", label: "面积耗时", children: fmtDur(area.seconds ?? null) },
                ]}
              />
            )}
            {topCells.length > 0 && (
              <div style={{ marginTop: 10 }}>
                <Typography.Text strong style={{ fontSize: 12.5 }}>cell 类型 Top {topCells.length}</Typography.Text>
                <Table
                  size="small" rowKey="type" style={{ marginTop: 6 }} pagination={false}
                  dataSource={topCells} columns={cellColumns}
                />
              </div>
            )}
            {yosys.error && <Alert type="error" showIcon style={{ marginTop: 8 }} message={yosys.error} />}
            <ReportList paths={yosys.reports} />
          </>
        ) : (
          <Typography.Text type="secondary">Yosys 未运行（未启用或工具不可用）</Typography.Text>
        )}
      </Card>

      <Card
        size="small"
        title={
          <Space size={8}>
            <span>Vivado 实现</span>
            {runStatusTag(vivado?.status)}
            {vivado?.seconds != null && (
              <Typography.Text type="secondary" style={{ fontSize: 12, fontWeight: 400 }}>
                {fmtDur(vivado.seconds)}
              </Typography.Text>
            )}
          </Space>
        }
      >
        {vivado ? (
          <>
            <Descriptions size="small" column={4} bordered
              items={[
                {
                  key: "lut", label: "LUT",
                  children: vivado.utilization?.lut != null
                    ? `${fmtNum(vivado.utilization.lut)}${vivado.utilization.lut_pct != null ? `（${vivado.utilization.lut_pct.toFixed(1)}%）` : ""}`
                    : "—",
                },
                { key: "ff", label: "FF", children: fmtNum(vivado.utilization?.ff) },
                { key: "bram", label: "BRAM", children: fmtNum(vivado.utilization?.bram) },
                { key: "dsp", label: "DSP", children: fmtNum(vivado.utilization?.dsp) },
              ]}
            />
            <Descriptions size="small" column={4} bordered style={{ marginTop: 8 }}
              items={[
                {
                  key: "wns", label: "WNS",
                  children: vivado.timing?.wns_ns != null ? `${vivado.timing.wns_ns.toFixed(3)} ns` : "—",
                },
                {
                  key: "tns", label: "TNS",
                  children: vivado.timing?.tns_ns != null ? `${vivado.timing.tns_ns.toFixed(3)} ns` : "—",
                },
                {
                  key: "whs", label: "WHS",
                  children: vivado.timing?.whs_ns != null ? `${vivado.timing.whs_ns.toFixed(3)} ns` : "—",
                },
                {
                  key: "ths", label: "THS",
                  children: vivado.timing?.ths_ns != null ? `${vivado.timing.ths_ns.toFixed(3)} ns` : "—",
                },
              ]}
            />
            {vivado.error && <Alert type="error" showIcon style={{ marginTop: 8 }} message={vivado.error} />}
            <ReportList paths={vivado.reports} />
          </>
        ) : (
          <Typography.Text type="secondary">Vivado 未运行（工具不可用或被跳过）</Typography.Text>
        )}
      </Card>
    </Space>
  );
}

/** 参数摘要：options 覆盖 + pycc_args + 非派生 env；派生的 PYC_OPT_ 与 PYC_CPP_PARAMS 不重复展示。 */
function paramsChips(p?: TaskParams | null): string[] {
  if (!p) return [];
  const chips: string[] = [];
  for (const [cat, values] of Object.entries(p.options ?? {}).sort(([a], [b]) => a.localeCompare(b))) {
    for (const [k, v] of Object.entries(values ?? {}).sort(([a], [b]) => a.localeCompare(b))) {
      chips.push(cat + "." + k + "=" + String(v));
    }
  }
  for (const arg of p.pycc_args ?? []) chips.push(String(arg));
  for (const [k, v] of Object.entries(p.env ?? {}).sort(([a], [b]) => a.localeCompare(b))) {
    if (!k.startsWith("PYC_OPT_") && k !== "PYC_CPP_PARAMS") chips.push(k + "=" + v);
  }
  return chips;
}

function LineDetail({
  name,
  pipeline,
  tasks,
  onOpenGraph,
  onOpenCppDiff,
}: {
  name: string;
  pipeline: Pipeline;
  tasks: TaskSummary[];
  onOpenGraph?: (task?: string) => void;
  onOpenCppDiff?: (task: string) => void;
}) {
  const { token } = { token: { colorPrimary: "#1668dc", colorTextSecondary: "#8c8c8c", colorBorderSecondary: "#d9d9d9" } };
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [logPage, setLogPage] = useState<LogPage | null>(null);
  const [logPageNo, setLogPageNo] = useState(1);
  const [logPageSize, setLogPageSize] = useState(100);
  const [pvPick, setPvPick] = useState<string | null>(null);

  const loadDetail = useCallback(async () => {
    const d = await fetchTask(name);
    setDetail(d);
  }, [name]);

  useEffect(() => {
    setDetail(null); setLogPage(null); setPvPick(null);
    void loadDetail();
  }, [name, loadDetail]);

  const loadLog = useCallback(async (page: number | "last", size: number) => {
    const d = await fetchLogPage(name, "execution.log", page, size);
    setLogPage(d);
    if (d) setLogPageNo(d.page);
  }, [name]);

  useEffect(() => { void loadLog(1, logPageSize); }, [name, logPageSize, loadLog]);

  const logPageRef = useRef<LogPage | null>(null);
  logPageRef.current = logPage;

  const selRunning = !!(detail && !detail.result);
  useEffect(() => {
    if (!selRunning) return;
    const t = setInterval(() => {
      if (document.hidden) return;
      void loadDetail();
      const st = logPageRef.current;
      if (!st || st.page >= st.totalPages) void loadLog("last", logPageSize);
    }, 5000);
    return () => clearInterval(t);
  }, [name, selRunning, loadDetail, loadLog, logPageSize]);

  const detailPipeline: Pipeline = detail?.result?.pipeline ?? pipeline;

  const trend = useMemo(() => {
    if (!detail?.result || detailPipeline !== "perf") return { pv: [] as SparkPoint[], cps: [] as SparkPoint[], verilator: [] as SparkPoint[] };
    const branch = detail.result.branch;
    const trendBaseline = detail.result.baseline ?? taskBaseline(detail.name);
    const same = tasks
      .filter((t) => t.hasResult && t.branch === branch && t.gmPV != null && t.ts
        && (t.baseline ?? "davinci") === trendBaseline
        && (t.pipeline ?? "perf") === "perf")
      .sort((a, b) => (a.ts! < b.ts! ? -1 : 1))
      .slice(-40);
    const series = (pick: (t: TaskSummary) => number | null | undefined) => same
      .map((t) => ({ x: Date.parse(t.ts!), y: pick(t), name: t.name, status: t.status ?? "", ts: t.ts }))
      .filter((p): p is SparkPoint => p.y != null);
    return {
      pv: series((t) => t.gmPV),
      cps: series((t) => t.gmCps),
      verilator: series((t) => t.gmVerilator),
    };
  }, [detail, tasks, detailPipeline]);


  return (
    <>
      {detail?.result ? (
        <>
          <Descriptions size="small" column={4} bordered style={{ marginBottom: 12 }}
            items={[
              { key: "p", label: "流水线", children: <PipelineTag p={detailPipeline} /> },
              { key: "bl", label: "Baseline", children: detail.result.baseline ?? taskBaseline(detail.name) },
              { key: "b", label: "分支", children: detail.result.branch },
              { key: "s", label: "SHA", children: <Typography.Text code>{detail.result.sha.slice(0, 10)}</Typography.Text> },
              { key: "a", label: "作者", children: detail.result.author },
              { key: "c", label: "commit", children: detail.result.commit_url
                ? <Typography.Link href={detail.result.commit_url} target="_blank">开源仓库 ↗</Typography.Link> : "—" },
              { key: "compile", label: "编译", children: fmtDur(detail.result.compile_seconds) },
              { key: "matrix", label: "矩阵", children: fmtDur(detail.result.matrix_seconds) },
              { key: "total", label: "总时长", children: fmtDur(detail.result.total_seconds) },
              { key: "area", label: "面积 top", children: detail.result.area_top ?? "—" },
              ...(paramsChips(detail.result.params).length > 0 ? [{
                key: "params", label: "参数",
                children: <Space size={4} wrap>{paramsChips(detail.result.params).map((chip) => (
                  <Tag key={chip} variant="outlined" style={{ fontSize: 11.5, marginInlineEnd: 0 }}>{chip}</Tag>
                ))}</Space>,
              }] : []),
            ]}
          />
          {detail.result.error && <Alert type="error" showIcon message={detail.result.error} style={{ marginBottom: 12 }} />}
          {detailPipeline === "perf" && (
            <>
              {trend.pv.length > 1 && (
                <div style={{ marginBottom: 14 }}>
                  <PVChart
                    points={trend.pv}
                    title={`「${detail.result.branch}」P/V 走势与 cycle/s（最近 ${trend.pv.length} 次）`}
                    color={token.colorPrimary}
                    mutedColor={token.colorTextSecondary}
                    borderColor={token.colorBorderSecondary}
                    selected={pvPick}
                    onSelect={setPvPick}
                    extras={[
                      { label: "cpp cycle/s", color: "#ff9c6e", points: trend.cps },
                      { label: "Verilator cycle/s", color: "#b37feb", points: trend.verilator },
                    ]}
                    rightLabel="cycle/s"
                  />
                </div>
              )}
              <Table
                size="small" rowKey="trace_name" style={{ marginBottom: 12 }}
                pagination={{ pageSize: 10, size: "small", position: ["bottomRight"], showSizeChanger: true, pageSizeOptions: [10, 20, 30] }}
                dataSource={detail.result.rows}
                columns={[
                  { title: "用例 / trace", dataIndex: "trace_name", ellipsis: true, render: (v: string) => v.replace(/\.pto\.trace$/, "") },
                  { title: "cycle/s", dataIndex: "cycles_per_s", align: "right", width: 110, render: (v: number) => (v > 0 ? fmtNum(v) : "—") },
                  { title: "Verilator cycle/s", dataIndex: "verilator_cycles_per_s", align: "right", width: 140, render: (v: number) => (v > 0 ? fmtNum(v) : "—") },
                  {
                    title: "Chisel→Verilator cycle/s", dataIndex: "verilator_chisel_cycles_per_s", align: "right", width: 176,
                    render: (v: number | null | undefined, r: ResultRow) => (v != null && v > 0 ? fmtNum(v)
                      : r.verilator_chisel_error ? <Tooltip title={r.verilator_chisel_error}><span>—</span></Tooltip> : "—"),
                  },
                  { title: "P/V", dataIndex: "pycircuit_to_verilator_ratio", align: "right", width: 80, render: (v: number) => (v > 0 ? v.toFixed(3) : "—") },
                  {
                    title: "模拟周期", dataIndex: "simulated_cycles", align: "right", width: 132,
                    render: (v: number, r: ResultRow) => (v == null ? "—" : (
                      <Tooltip title={r.cpp_completed === false ? "C++ 后端预算耗尽，模拟周期只是部分运行值（completed=false）" : undefined}>
                        <span>
                          {fmtNum(v)}
                          {r.cpp_completed === false && (
                            <Typography.Text type="secondary" style={{ fontSize: 11 }}> (partial)</Typography.Text>
                          )}
                        </span>
                      </Tooltip>
                    )),
                  },
                  {
                    title: "一致性", width: 96, align: "center",
                    render: (_: unknown, r: ResultRow) => <ConsistencyTag row={r} />,
                  },
                ]}
              />
            </>
          )}
          {detailPipeline === "mt" && <MtSection mt={detail.result.mt} />}
          {detailPipeline === "backend" && <BackendSection info={detail.result.backend} result={detail.result} />}
        </>
      ) : (
        <Alert type="info" showIcon style={{ marginBottom: 12 }} message="运行中：尚未产出 result.json" />
      )}

      <Space style={{ width: "100%", justifyContent: "space-between", marginBottom: 6 }} wrap>
        <Space size={8}>
          <Typography.Text strong style={{ fontSize: 12.5 }}>execution.log</Typography.Text>
          {selRunning && <Tag color="processing" variant="outlined">跟随最新 · 5s</Tag>}
        </Space>
        <Space size={8}>
          {detail && (detail.fileCount ?? 0) > 0 && (
            <Button size="small" onClick={() => onOpenGraph?.(name)}>
              在 IR 图谱中查看 {detail.fileCount} 个 pass dump →
            </Button>
          )}
          {onOpenCppDiff && (
            <Button size="small" onClick={() => onOpenCppDiff(name)}>C++ 对比 →</Button>
          )}
          <Pagination
            size="small"
            current={logPageNo}
            pageSize={logPageSize}
            total={logPage?.totalLines ?? 0}
            showSizeChanger
            pageSizeOptions={[50, 100, 200, 500]}
            showTotal={(t) => `共 ${t} 行`}
            onChange={(p, ps) => {
              if (ps !== logPageSize) setLogPageSize(ps);
              else { setLogPageNo(p); void loadLog(p, ps); }
            }}
          />
        </Space>
      </Space>
      <div className="logpage">
        {logPage?.lines.length
          ? logPage.lines.map((l, i) => (
            <div className="logline" key={i}>
              <span className="ln">{logPage.startLine + i}</span>
              <span className="lv">{l || " "}</span>
            </div>
          ))
          : <Typography.Text type="secondary">（无日志）</Typography.Text>}
      </div>
    </>
  );
}

export default function SubmissionDetail(props: {
  submission: Submission;
  tasks: TaskSummary[];
  onOpenGraph?: (task?: string) => void;
  onOpenCppDiff?: (task: string) => void;
  onClose?: () => void;
}) {
  const { submission, tasks, onOpenGraph, onOpenCppDiff, onClose } = props;
  const first = submission.lines[0];
  const [active, setActive] = useState<string>(first ? first.pipeline : "perf");

  useEffect(() => {
    setActive(first ? first.pipeline : "perf");
  }, [submission.key]); // eslint-disable-line react-hooks/exhaustive-deps

  const activeLine = submission.lines.find((l) => l.pipeline === active) ?? first;

  return (
    <Card
      size="small"
      title={
        <Space size={10} wrap>
          <span>提测详情</span>
          <Typography.Text strong>{submission.branch ?? submission.key}</Typography.Text>
          {submission.sha && <Typography.Text code style={{ fontSize: 11.5 }}>{submission.sha.slice(0, 8)}</Typography.Text>}
          {submission.lines.map((l) => (
            <Space size={4} key={l.pipeline}>
              <PipelineTag p={l.pipeline} />
              <StatusTag s={l.task.st} />
            </Space>
          ))}
        </Space>
      }
      extra={
        <Space size={8}>
          {onOpenCppDiff && activeLine && (
            <Button size="small" onClick={() => onOpenCppDiff(activeLine.task.name)}>C++ 对比 →</Button>
          )}
          <Button size="small" onClick={() => onClose?.()}>关闭</Button>
        </Space>
      }
    >
      <Tabs
        activeKey={active}
        onChange={setActive}
        size="small"
        items={submission.lines.map((line) => ({
          key: line.pipeline,
          label: (
            <Space size={6}>
              <span>{PIPELINE_META[line.pipeline]?.label ?? line.pipeline}</span>
              <StatusTag s={line.task.st} />
            </Space>
          ),
          children: (
            <LineDetail
              name={line.task.name}
              pipeline={line.pipeline}
              tasks={tasks}
              onOpenGraph={onOpenGraph}
              onOpenCppDiff={onOpenCppDiff}
            />
          ),
        }))}
      />
    </Card>
  );
}
