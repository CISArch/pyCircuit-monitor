import { Alert, Button, Card, Input, InputNumber, Select, Space, Typography } from "antd";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import {
  fetchSettingsOptions, saveSettingsOptions,
  type OptionInfo, type SettingsOptionsPayload,
} from "./api";

const CATEGORY_LABEL: Record<string, string> = {
  generate: "生成（pycc 旗标）",
  build: "编译",
  run: "运行",
};

const HINTS: Record<string, string> = {
  logic_depth: "--logic-depth：时序边界之间允许的最大组合逻辑深度",
  hierarchy: "--hierarchical / --flatten：模块边界保留与折叠（davinci）",
  noinline: "--noinline：禁用 MLIR inliner（davinci）",
  compile_budget: "--cpp-compile-budget：生成代码的编译代价预算（davinci）",
  split: "--cpp-split：module 按模块拆 .cpp 文件，none 单文件（davinci）",
  pch: "--cpp-pch：预编译头（davinci，需 split=module）",
  shard_threshold_lines: "--cpp-shard-threshold-lines：行数分片阈值（davinci）",
  shard_threshold_bytes: "--cpp-shard-threshold-bytes：字节分片阈值（davinci）",
  shard_max_ast_nodes: "--cpp-shard-max-ast-nodes：AST 节点分片预算（davinci）",
  extra_pycc_args: "额外 pycc 旗标（空格分隔，所有 baseline）",
  cxx: "C++ 编译器",
  cxx_opt: "C++ 编译优化级别（如 -O3）",
  verilator_opt: "Verilator 优化级别（如 -O3）",
  jobs: "并行编译/仿真任务数",
  dhry_runs: "Dhrystone 运行轮数（rocket）",
  max_cycles: "最大运行 cycles（rocket bench）",
  drain_cycles: "trace 收尾 drain cycles（davinci）",
  treg_bits: "trace 寄存器位宽（davinci）",
};

const ENUMS: Record<string, { value: string; label: string }[]> = {
  hierarchy: [{ value: "flatten", label: "flatten" }, { value: "hierarchical", label: "hierarchical" }],
  split: [{ value: "module", label: "module" }, { value: "none", label: "none" }],
};

function Field({ label, hint, children }: { label: string; hint: string; children: ReactNode }) {
  return (
    <div style={{ display: "flex", alignItems: "flex-start", gap: 10, marginBottom: 10 }}>
      <div style={{ width: 150, flex: "0 0 150px", textAlign: "right", paddingTop: 5 }}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>{label}</Typography.Text>
      </div>
      <div style={{ flex: 1, minWidth: 200 }}>
        {children}
        <div><Typography.Text type="secondary" style={{ fontSize: 11.5 }}>{hint}</Typography.Text></div>
      </div>
    </div>
  );
}

/** 各 baseline 生效值的简短摘要。 */
function Effective({ option }: { option: OptionInfo }) {
  const parts = Object.entries(option.effective).map(([b, v]) =>
    b + "=" + (v === null || v === undefined ? "脚本默认" : String(v))
  );
  return (
    <div><Typography.Text type="secondary" style={{ fontSize: 11 }}>{parts.join(" · ")}</Typography.Text></div>
  );
}

/** 统一优化选项：动态渲染 baselines/options.yaml 定义的生成 / 编译 / 运行选项。 */
export default function CppParamsPanel() {
  const [data, setData] = useState<SettingsOptionsPayload | null>(null);
  const [edits, setEdits] = useState<Record<string, Record<string, unknown>>>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    const payload = await fetchSettingsOptions();
    setLoading(false);
    if (!payload) {
      setMsg({ ok: false, text: "无法读取选项" });
      return;
    }
    setData(payload);
    setEdits({});
    setMsg(null);
  }, []);

  useEffect(() => { void load(); }, [load]);

  const setField = useCallback((cat: string, name: string, value: unknown | null) => {
    setEdits((prev) => {
      const next = { ...prev, [cat]: { ...(prev[cat] ?? {}) } };
      if (value === null) delete next[cat][name];
      else next[cat][name] = value;
      if (!Object.keys(next[cat]).length) delete next[cat];
      return next;
    });
    setMsg(null);
  }, []);

  const dirty = useMemo(() => Object.keys(edits).length > 0, [edits]);

  const save = useCallback(async () => {
    if (!data || !dirty || saving) return;
    setSaving(true);
    setMsg(null);
    const db: SettingsOptionsPayload["db"] = JSON.parse(JSON.stringify(data.db ?? {})) as SettingsOptionsPayload["db"];
    for (const [cat, fields] of Object.entries(edits)) {
      db[cat] = { ...(db[cat] ?? {}) };
      for (const [name, value] of Object.entries(fields)) {
        if (value === null) delete db[cat][name];
        else db[cat][name] = value;
      }
      if (!Object.keys(db[cat]).length) delete db[cat];
    }
    const r = await saveSettingsOptions(db);
    setSaving(false);
    if (r.status === 0) {
      setMsg({ ok: false, text: "保存失败（后端不可达）：" + (r.body?.error ?? "") });
      return;
    }
    if (r.status >= 400) {
      setMsg({ ok: false, text: r.body?.error ?? "HTTP " + r.status });
      return;
    }
    await load();
    setMsg({ ok: true, text: "已保存：下一条任务生效（运行中任务不受影响）" });
  }, [data, edits, dirty, saving, load]);

  const reset = useCallback(() => setEdits({}), []);

  const categories = useMemo(() => {
    const order = ["generate", "build", "run"];
    const map = new Map<string, OptionInfo[]>();
    for (const opt of data?.options ?? []) {
      const list = map.get(opt.category) ?? [];
      list.push(opt);
      map.set(opt.category, list);
    }
    return [...map.entries()].sort(
      (x, y) => order.indexOf(x[0]) - order.indexOf(y[0]) || x[0].localeCompare(y[0])
    );
  }, [data]);

  const control = (opt: OptionInfo, value: unknown, onChange: (v: unknown | null) => void) => {
    if (ENUMS[opt.name]) {
      return (
        <Select
          allowClear style={{ width: 220 }}
          value={value == null ? undefined : String(value)}
          placeholder={opt.default == null ? "脚本默认" : String(opt.default)}
          options={ENUMS[opt.name]}
          onChange={(v) => onChange(v ?? null)}
        />
      );
    }
    if (typeof opt.default === "boolean") {
      return (
        <Select
          allowClear style={{ width: 220 }}
          value={value == null ? undefined : value ? "1" : "0"}
          placeholder={opt.default ? "开" : "关"}
          options={[{ value: "1", label: "开" }, { value: "0", label: "关" }]}
          onChange={(v) => onChange(v == null ? null : v === "1")}
        />
      );
    }
    if (typeof opt.default === "number") {
      return (
        <InputNumber
          style={{ width: 220 }} precision={0}
          value={value == null ? null : Number(value)}
          placeholder={opt.default == null ? "脚本默认" : String(opt.default)}
          onChange={(v) => onChange(v == null ? null : Number(v))}
        />
      );
    }
    return (
      <Input
        allowClear style={{ width: 260 }}
        value={value == null ? "" : String(value)}
        placeholder={opt.default ? String(opt.default) : "脚本默认"}
        onChange={(e) => onChange(e.target.value === "" ? null : e.target.value)}
      />
    );
  };

  return (
    <Card
      size="small"
      loading={loading}
      title={
        <Space size={10} wrap>
          <span>统一优化选项（生成 / 编译 / 运行）</span>
          <Typography.Text type="secondary" style={{ fontSize: 12, fontWeight: 400 }}>
            定义于 baselines/options.yaml；覆盖保存到 SQLite，对所有 baseline 提测生效
          </Typography.Text>
        </Space>
      }
      extra={
        <Space size={8}>
          <Button size="small" loading={loading} onClick={() => void load()}>刷新</Button>
          <Button size="small" type="primary" loading={saving} disabled={!dirty} onClick={() => void save()}>保存</Button>
          <Button size="small" disabled={!dirty || saving} onClick={reset}>放弃修改</Button>
        </Space>
      }
    >
      {categories.map(([category, opts]) => (
        <div key={category} style={{ marginBottom: 14 }}>
          <Typography.Text strong style={{ fontSize: 13 }}>{CATEGORY_LABEL[category] ?? category}</Typography.Text>
          <div style={{ marginTop: 8 }}>
            {opts.map((opt) => {
              const edited = edits[opt.category]?.[opt.name];
              const shown = edited !== undefined ? edited : opt.db;
              return (
                <Field key={opt.category + "." + opt.name} label={opt.name} hint={HINTS[opt.name] ?? ""}>
                  {control(opt, shown, (v) => setField(opt.category, opt.name, v))}
                  <Effective option={opt} />
                </Field>
              );
            })}
          </div>
        </div>
      ))}
      {msg && (
        <Alert
          type={msg.ok ? "success" : "error"} showIcon style={{ marginTop: 8 }}
          message={msg.text} closable onClose={() => setMsg(null)}
        />
      )}
    </Card>
  );
}
