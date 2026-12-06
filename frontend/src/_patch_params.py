from pathlib import Path

p = Path("frontend/src/SubmissionDetail.tsx")
t = p.read_text(encoding="utf-8")

old_params = '              ...(paramsLabel(detail.result.params) ? [{\n' \
    '                key: "params", label: "参数",\n' \
    '                children: <Tooltip title={paramsLabel(detail.result.params)}><Typography.Text code style={{ fontSize: 12 }}>{paramsLabel(detail.result.params)}</Typography.Text></Tooltip>,\n',
    '              }] : []),'
new_params = (
    '              ...(paramsChips(detail.result.params).length > 0 ? [{\n'
    '                key: "params", label: "参数",\n'
    '                children: <Space size={4} wrap>{paramsChips(detail.result.params).map((chip) => (\n'
    '                  <Tag key={chip} variant="outlined" style={{ fontSize: 11.5, marginInlineEnd: 0 }}>{chip}</Tag>\n',
    '                ))}</Space>,\n',
    '              }] : []),'
)
if old_params in t:
    t = t.replace(old_params, new_params)
    print("params cell replaced")
else:
    print("WARN: params cell anchor not found")

helper = [
    "/** 参数摘要：options 覆盖 + pycc_args + 非派生 env；派生的 PYC_OPT_*/PYC_CPP_PARAMS 不重复展示。 */",
    "function paramsChips(p?: TaskParams | null): string[] {",
    "  if (!p) return [];",
    "  const chips: string[] = [];",
    "  for (const [cat, values] of Object.entries(p.options ?? {}).sort(([a], [b]) => a.localeCompare(b))) {",
    "    for (const [k, v] of Object.entries(values ?? {}).sort(([a], [b]) => a.localeCompare(b))) {",
    "      chips.push(cat + \".\" + k + \"=\" + String(v));",
    "  }",
    "  for (const arg of p.pycc_args ?? []) chips.push(String(arg));",
    "  for (const [k, v] of Object.entries(p.env ?? {}).sort(([a], [b]) => a.localeCompare(b))) {",
    "    if (!k.startsWith(\"PYC_OPT_\") && k !== \"PYC_CPP_PARAMS\") chips.push(k + \"=\" + v);",
    "  }",
    "  return chips;",
    "}",
    "",
]
anchor = "function LineDetail({"
if "function paramsChips" not in t:
    t = t.replace(anchor, "\n".join(helper) + "\n\n" + anchor)
    print("helper inserted")

p.write_text(t, encoding="utf-8")
print("done")