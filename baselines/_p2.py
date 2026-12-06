from pathlib import Path

p = Path("frontend/src/SubmissionDetail.tsx")
lines = p.read_text(encoding="utf-8").splitlines()
out = []
skip = 0
n_load = 0
n_sel = 0
n_row = 0
for ln in lines:
    s = ln.strip()
    if skip > 0:
        skip -= 1
        continue
    if s == "void loadDetail(name);":
        out.append("    void loadDetail();")
        n_load += 1
        continue
    if s == "const selStatus: DisplayStatus | undefined = detail":
        skip = 2
        n_sel += 1
        continue
    if "Record<string, unknown>) => (r.common_metrics_match" in ln:
        out.append(ln.replace("Record<string, unknown>) => (r.common_metrics_match", "ResultRow) => (r.common_metrics_match")))
        n_row += 1
        continue
    out.append(ln)
p.write_text("\n".join(out) + "\n", encoding="utf-8")
print("load:", n_load, "sel:", n_sel, "row:", n_row)