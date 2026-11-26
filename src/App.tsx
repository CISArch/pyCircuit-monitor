import { Layout, Segmented, Space, Typography, theme } from "antd";
import { useCallback, useState } from "react";
import Best from "./Best";
import CppDiff from "./CppDiff";
import Dashboard from "./Dashboard";
import GraphView from "./GraphView";
import Pipelines from "./Pipelines";
import { ThemeShell } from "./theme";

declare const __BUILD_ID__: string;

/** 监控台/最佳/流水线统一内容宽度；IR 图谱与代码对比保持全宽。 */
const CONTENT_MAX_WIDTH = 1440;

type View = "monitor" | "best" | "pipelines" | "graph" | "cppdiff";

function readView(): View {
  const p = new URLSearchParams(location.search);
  if (p.get("view") === "graph") return "graph";
  if (p.get("view") === "best") return "best";
  if (p.get("view") === "pipelines") return "pipelines";
  if (p.get("view") === "cppdiff") return "cppdiff";
  if (p.get("task")) return "graph"; // 旧深链 ?task=... 直接进 IR 图谱
  return "monitor";
}

function Shell() {
  const [view, setView] = useState<View>(readView);
  const [graphKey, setGraphKey] = useState(
    () => new URLSearchParams(location.search).get("task") ?? "default",
  );
  const [pendingTask, setPendingTask] = useState<string | null>(null);
  const { token } = theme.useToken();

  const openGraph = useCallback((task?: string) => {
    const p = new URLSearchParams();
    p.set("view", "graph");
    if (task) p.set("task", task);
    history.replaceState(null, "", location.pathname + "?" + p.toString());
    setGraphKey(task ?? String(Date.now()));
    setView("graph");
  }, []);

  /** 打开代码对比页；?base= 预设一条记录（另一条由用户在页面里选）。 */
  const openCppDiff = useCallback((task?: string) => {
    const p = new URLSearchParams();
    p.set("view", "cppdiff");
    if (task) p.set("base", task);
    history.replaceState(null, "", location.pathname + "?" + p.toString());
    setView("cppdiff");
  }, []);

  const openTask = useCallback((task: string) => {
    history.replaceState(null, "", location.pathname);
    setPendingTask(task);
    setView("monitor");
  }, []);

  const switchView = useCallback((v: string) => {
    const next = v as View;
    if (next === "monitor") {
      history.replaceState(null, "", location.pathname);
    } else {
      const p = new URLSearchParams();
      p.set("view", next);
      history.replaceState(null, "", location.pathname + "?" + p.toString());
    }
    setView(next);
  }, []);

  const fullWidth = view === "graph" || view === "cppdiff";

  return (
    <Layout style={{ minHeight: "100vh" }}>
      <Layout.Header
        style={{
          padding: 0, height: 52, lineHeight: "52px",
          background: token.colorBgContainer, borderBottom: `1px solid ${token.colorBorderSecondary}`,
        }}
      >
        <div
          style={{
            display: "flex", alignItems: "center", gap: 16,
            maxWidth: fullWidth ? undefined : CONTENT_MAX_WIDTH,
            margin: fullWidth ? undefined : "0 auto",
            paddingInline: 16, height: "100%",
          }}
        >
          <Typography.Text strong style={{ fontSize: 15, color: token.colorPrimary }}>
            pyCircuit Monitor
          </Typography.Text>
          <Segmented
            value={view}
            onChange={(v) => switchView(String(v))}
            options={[
              { label: "监控台", value: "monitor" },
              { label: "最佳", value: "best" },
              { label: "流水线", value: "pipelines" },
              { label: "代码对比", value: "cppdiff" },
              { label: "IR 图谱", value: "graph" },
            ]}
          />
          <Space style={{ marginLeft: "auto" }} size={16}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              auto_perf 实时状态 · 历史与结果 · IR pass 可视化 · 构建 {__BUILD_ID__}
            </Typography.Text>
          </Space>
        </div>
      </Layout.Header>
      <Layout.Content
        style={{
          padding: view === "graph" ? 0 : view === "cppdiff" ? 12 : 14,
          background: token.colorBgLayout,
        }}
      >
        {view === "graph" ? (
          <GraphView key={graphKey} />
        ) : view === "cppdiff" ? (
          <CppDiff />
        ) : (
          <div style={{ maxWidth: CONTENT_MAX_WIDTH, margin: "0 auto", width: "100%" }}>
            {view === "monitor" && (
              <Dashboard onOpenGraph={openGraph} onOpenCppDiff={openCppDiff} openTask={pendingTask} />
            )}
            {view === "best" && <Best onOpenTask={openTask} />}
            {view === "pipelines" && <Pipelines onOpenTask={openTask} />}
          </div>
        )}
      </Layout.Content>
    </Layout>
  );
}

export default function App() {
  return (
    <ThemeShell>
      <Shell />
    </ThemeShell>
  );
}
