import { Alert, Button, Card, InputNumber, Select, Space, Tag, Typography } from "antd";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { fetchEmitSettings, saveEmitSettings, type CppParams, type EmitSettingsPayload } from "./api";

const HIERARCHY_OPTIONS = [
  { value: "flatten", label: "flatten" },
  { value: "hierarchical", label: "hierarchical" },
];

const SPLIT_OPTIONS = [
  { value: "module", label: "module" },
  { value: "none", label: "none" },
];

const BOOL_OPTIONS = [
  { value: "on", label: "开" },
  { value: "off", label: "关" },
];

function Field({ label, hint, children }: { label: string; hint: string; children: ReactNode }) {
  return (
    <div style={{ display: "flex", alignItems: "flex-start", gap: 10, marginBottom: 10 }}>
      <div style={{ width: 132, flex: "0 0 132px", textAlign: "right", paddingTop: 5 }}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>{label}</Typography.Text>
      </div>
      <div style={{ flex: 1, minWidth: 180 }}>
        {children}
        <div><Typography.Text type="secondary" style={{ fontSize: 11.5 }}>{hint}</Typography.Text></div>
      </div>
    </div>
  );
}

/** 只比较显式字段，避免键顺序造成假 dirty。 */
function stable(value: Partial<CppParams>): string {
  const record = value as Record<string, unknown>;
  return JSON.stringify(Object.keys(record).sort().map((key) => [key, record[key]]));
}

/** C++ 生成参数：未显式保存的字段显示默认值的 placeholder，保存后仅记录显式字段。 */
export default function CppParamsPanel() {
  const [data, setData] = useState<EmitSettingsPayload | null>(null);
  const [explicit, setExplicit] = useState<Partial<CppParams>>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const apply = useCallback((payload: EmitSettingsPayload) => {
    setData(payload);
    setExplicit({ ...(payload.cpp_params_explicit ?? {}) });
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    const payload = await fetchEmitSettings();
    setLoading(false);
    if (!payload) {
      setMsg({ ok: false, text: "无法读取生成参数：机器人不可达（:8790）" });
      return;
    }
    apply(payload);
    setMsg(null);
  }, [apply]);

  useEffect(() => { void load(); }, [load]);

  const setField = useCallback((key: keyof CppParams, value: unknown) => {
    setExplicit((prev) => {
      const next = { ...prev } as Record<string, unknown>;
      if (value === undefined) delete next[key];
      else next[key] = value;
      return next as Partial<CppParams>;
    });
    setMsg(null);
  }, []);

  const defaults = data?.cpp_params_default;
  const isSet = (key: keyof CppParams) => Object.prototype.hasOwnProperty.call(explicit, key);
  const dirty = !!data && stable(explicit) !== stable(data.cpp_params_explicit ?? {});
  const ph = (text: string) => (data ? `默认：${text}` : "默认");

  const save = useCallback(async () => {
    if (!data || !dirty || saving) return;
    setSaving(true);
    setMsg(null);
    const r = await saveEmitSettings(explicit);
    setSaving(false);
    if (r.status === 0) {
      setMsg({ ok: false, text: "保存失败（机器人不可达）：" + (r.body?.error ?? "") });
      return;
    }
    if (r.status >= 400 || r.body?.ok === false) {
      setMsg({ ok: false, text: r.body?.error ?? `机器人返回 HTTP ${r.status}` });
      return;
    }
    apply(r.body as EmitSettingsPayload);
    setMsg({ ok: true, text: "已保存：下一条任务生效（运行中任务不受影响）" });
  }, [data, explicit, dirty, saving, apply]);

  const reset = useCallback(() => {
    if (!data) return;
    setExplicit({});
    setMsg(null);
  }, [data]);

  return (
    <Card
      size="small"
      loading={loading}
      title={
        <Space size={10} wrap>
          <span>生成参数（C++）</span>
          {data && (
            <Tag variant="outlined">
              来源：{data.cpp_params_source === "ui" ? "控制台设置" : "机器人默认"}
            </Tag>
          )}
          <Typography.Text type="secondary" style={{ fontSize: 12, fontWeight: 400 }}>
            私有 baseline 生成 C++ 时透传给 pycc 的旗标；只影响 C++，Verilog 不变。留空即使用 pyCircuit 默认值
          </Typography.Text>
        </Space>
      }
      extra={
        <Space size={8}>
          <Button size="small" loading={loading} onClick={() => void load()}>刷新</Button>
          <Button size="small" type="primary" loading={saving} disabled={!dirty} onClick={() => void save()}>保存</Button>
          <Button size="small" disabled={!data || saving} onClick={reset}>恢复默认</Button>
        </Space>
      }
    >
      <Field label="层级" hint="--hierarchical / --flatten：flatten 折叠全部模块实例，hierarchical 保留模块边界">
        <Select
          allowClear style={{ width: 220 }} disabled={!data}
          value={isSet("hierarchy") ? explicit.hierarchy : undefined}
          placeholder={ph(defaults?.hierarchy ?? "")}
          options={HIERARCHY_OPTIONS}
          onChange={(v) => setField("hierarchy", v ?? undefined)}
        />
      </Field>
      <Field label="内联 noinline" hint="--noinline：禁用 MLIR inliner，保留实例调用边界">
        <Select
          allowClear style={{ width: 220 }} disabled={!data}
          value={isSet("noinline") ? (explicit.noinline ? "on" : "off") : undefined}
          placeholder={ph(defaults?.noinline ? "开" : "关")}
          options={BOOL_OPTIONS}
          onChange={(v) => setField("noinline", v === undefined ? undefined : v === "on")}
        />
      </Field>
      <Field label="逻辑深度" hint="--logic-depth：时序边界之间允许的最大组合逻辑深度">
        <InputNumber
          style={{ width: 220 }} min={0} precision={0} disabled={!data}
          value={isSet("logic_depth") ? Number(explicit.logic_depth) : null}
          placeholder={ph(String(defaults?.logic_depth ?? ""))}
          onChange={(v) => setField("logic_depth", v == null ? undefined : Number(v))}
        />
      </Field>
      <Field label="编译预算" hint="--cpp-compile-budget：启用生成代码的编译代价预算（PYC991-993）">
        <Select
          allowClear style={{ width: 220 }} disabled={!data}
          value={isSet("compile_budget") ? (explicit.compile_budget ? "on" : "off") : undefined}
          placeholder={ph(defaults?.compile_budget ? "开" : "关")}
          options={BOOL_OPTIONS}
          onChange={(v) => setField("compile_budget", v === undefined ? undefined : v === "on")}
        />
      </Field>
      <Field label="分片" hint="--cpp-split：module 按模块拆 .cpp 文件，none 单文件">
        <Select
          allowClear style={{ width: 220 }} disabled={!data}
          value={isSet("split") ? explicit.split : undefined}
          placeholder={ph(defaults?.split ?? "")}
          options={SPLIT_OPTIONS}
          onChange={(v) => setField("split", v ?? undefined)}
        />
      </Field>
      <Field label="PCH" hint="--cpp-pch：记录设备模块 hpp 供 CMake 预编译头（需 --cpp-split=module）">
        <Select
          allowClear style={{ width: 220 }} disabled={!data}
          value={isSet("pch") ? (explicit.pch ? "on" : "off") : undefined}
          placeholder={ph(defaults?.pch ? "开" : "关")}
          options={BOOL_OPTIONS}
          onChange={(v) => setField("pch", v === undefined ? undefined : v === "on")}
        />
      </Field>
      <Field label="分片行数" hint="--cpp-shard-threshold-lines：生成行数超过该值时分片">
        <InputNumber
          style={{ width: 220 }} min={0} precision={0} disabled={!data}
          value={isSet("shard_threshold_lines") ? Number(explicit.shard_threshold_lines) : null}
          placeholder={ph(String(defaults?.shard_threshold_lines ?? ""))}
          onChange={(v) => setField("shard_threshold_lines", v == null ? undefined : Number(v))}
        />
      </Field>
      <Field label="分片字节" hint="--cpp-shard-threshold-bytes：生成字节数超过该值时分片">
        <InputNumber
          style={{ width: 220 }} min={0} precision={0} step={1048576} disabled={!data}
          value={isSet("shard_threshold_bytes") ? Number(explicit.shard_threshold_bytes) : null}
          placeholder={ph(String(defaults?.shard_threshold_bytes ?? ""))}
          onChange={(v) => setField("shard_threshold_bytes", v == null ? undefined : Number(v))}
        />
      </Field>
      <Field label="分片 AST 节点" hint="--cpp-shard-max-ast-nodes：大 eval 拓扑的分块节点预算（0=默认策略）">
        <InputNumber
          style={{ width: 220 }} min={0} precision={0} disabled={!data}
          value={isSet("shard_max_ast_nodes") ? Number(explicit.shard_max_ast_nodes) : null}
          placeholder={ph(String(defaults?.shard_max_ast_nodes ?? ""))}
          onChange={(v) => setField("shard_max_ast_nodes", v == null ? undefined : Number(v))}
        />
      </Field>
      {msg && (
        <Alert
          type={msg.ok ? "success" : "error"} showIcon style={{ marginTop: 8 }}
          message={msg.text} closable onClose={() => setMsg(null)}
        />
      )}
    </Card>
  );
}
