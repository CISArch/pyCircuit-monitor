#!/usr/bin/env bash
# rocket-essent 的 case 入口：把 ESSENT 论文 demo 所用的 Rocket FIR（原样，不预处理）交给
# pyCircuitBaseline 的原流水线，只通过环境变量换设计与契约，其余完全复用
# run_rocket_bench_case.sh（同 driver、同 Verilator tb、同镜像）。
#
#   run_case.sh --bench <dhrystone|coremark|mm|multiply|qsort|median> [其余参数透传]
#
# env:
#   ROCKET_ESSENT_FIR  ESSENT 所用的 DefaultConfig.fir（必填；sha256 由 spec.json 校验）
set -uo pipefail

here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd -- "${here}/.." && pwd)"
pb="${root}/pyCircuitBaseline"
say() { echo "[rocket-essent] $*" >&2; }
die() { say "error: $*"; exit 1; }

[[ -d "${pb}/flows/scripts" ]] || die "missing ${pb} (stage_paths 应包含 pyCircuitBaseline/*)"
[[ -n "${ROCKET_ESSENT_FIR:-}" && -s "${ROCKET_ESSENT_FIR}" ]] || die "ROCKET_ESSENT_FIR 未设置或不存在"

# monitor.env 里全局设置了指向基线(3.3.0)FIR 的 ROCKET_FIR，必须覆盖，否则会静默拿错设计。
# build_rocket.sh 会按 ROCKET_SPEC 里的 firSha256 校验这份 FIR。
export ROCKET_FIR="${ROCKET_ESSENT_FIR}"
export ROCKET_SPEC="${here}/spec.json"
say "design: ${ROCKET_FIR}  spec: ${ROCKET_SPEC}"

exec bash "${pb}/flows/scripts/run_rocket_bench_case.sh" "$@"
