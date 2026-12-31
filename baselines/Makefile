# baselines/Makefile —— 两个 baseline 的统一自动化调用入口
#
# 常用目标：
#   make list               列出已注册 baseline 与用例
#   make check              前置条件自检（baseline 目录 / pycc / 交叉编译器 / verilator）
#   make rocket-dhrystone   Rocket TestHarness Dhrystone（C++ + Verilator 双后端）
#   make rocket-bench BENCH=coremark
#   make boom-bench BENCH=coremark
#   make davinci-align TRACE=<xxx.pto.trace> [OUT=work/davinci-align]
#
# 被测 pyCircuit 树与工具链可用环境变量覆盖，或写入 Makefile.local（不入库）：
#   PYCIRCUIT / PYCC / PYC_COMPILER_ROOT / RISCV_GCC / CXX / JOBS
-include Makefile.local

BASE := $(patsubst %/,%,$(dir $(abspath $(lastword $(MAKEFILE_LIST)))))
ROCKET_DIR ?= pyCircuitBaseline
DAVINCI_DIR ?= DavinciBaseLine
WORK ?= work
JOBS ?= $(shell nproc 2>/dev/null || echo 8)
LOGIC_DEPTH ?= 4096
CXX_OPT ?= -O3
VERILATOR_OPT ?= -O3
DHRY_RUNS ?= 1000
MAX_CYCLES ?= 100000000
CXX ?= g++
DHRY_RUNS ?= 1000
BENCH ?= coremark
DRAIN_CYCLES ?= 512
OUT ?= $(WORK)/davinci-align

_PYCC_ROOTS := $(wildcard $(BASE)/../../../pyCircuit-bits-fastpath $(BASE)/../../../pyCircuit-dev $(BASE)/../../../pyCircuit)
_PYCC_ROOT := $(firstword $(_PYCC_ROOTS))
PYCIRCUIT ?= $(abspath $(if $(_PYCC_ROOT),$(_PYCC_ROOT),$(BASE)/../../../pyCircuit-dev))
PYC_TOOLCHAIN ?= $(PYCIRCUIT)/.pycircuit_out/toolchain/install
PYCC ?= $(PYC_TOOLCHAIN)/bin/pycc

_RISCV := $(wildcard $(HOME)/.local/bin/riscv64-unknown-elf-gcc /opt/Xilinx/2026.2/gnu/riscv/lin/bin/riscv64-unknown-elf-gcc $(HOME)/Xilinx/2026.2/gnu/riscv/lin/bin/riscv64-unknown-elf-gcc /usr/bin/riscv64-unknown-elf-gcc)
RISCV_GCC ?= $(firstword $(_RISCV))
FIRTOOL ?= $(firstword $(wildcard $(HOME)/.local/bin/firtool) $(shell command -v firtool 2>/dev/null))
ROCKET_FIR ?=

TRACE ?= $(firstword $(wildcard $(BASE)/$(DAVINCI_DIR)/model/tests/fixtures/traces/*.pto.trace))

.PHONY: help list check stage-rocket rocket-dhrystone rocket-bench boom-bench davinci-align clean
.PHONY: submodules submodules-update submodules-push parent-bump

# 统一优化选项：与 baselines/options.yaml 同一套语义，经 PYC_OPT_* 传入脚本
export PYC_OPT_LOGIC_DEPTH ?= $(LOGIC_DEPTH)
export PYC_OPT_CXX_OPT ?= $(CXX_OPT)
export PYC_OPT_VERILATOR_OPT ?= $(VERILATOR_OPT)
export PYC_OPT_BUILD_JOBS ?= $(JOBS)
export PYC_OPT_RUN_DHRY_RUNS ?= $(DHRY_RUNS)
export PYC_OPT_RUN_MAX_CYCLES ?= $(MAX_CYCLES)

help:
	@sed -n '2,10p' $(lastword $(MAKEFILE_LIST)) | sed 's/^# \?//'

list:
	@python3 "$(BASE)/list_baselines.py"

check:
	@for f in "$(BASE)/$(ROCKET_DIR)" "$(BASE)/$(DAVINCI_DIR)" "$(PYCC)" "$(RISCV_GCC)"; do \
	  if [ -e "$$f" ]; then echo "OK   $$f"; else echo "MISS $$f"; fi; \
	done; \
	for c in verilator python3 tar; do \
	  if command -v $$c >/dev/null 2>&1; then echo "OK   $$c"; else echo "MISS $$c"; fi; \
	done

stage-rocket:
	mkdir -p "$(BASE)/$(WORK)/rocket"
	tar -C "$(BASE)/$(ROCKET_DIR)" --exclude=./.git --exclude=./.pycircuit_out --exclude=./build -cf - . | tar -C "$(BASE)/$(WORK)/rocket" -xf -

rocket-dhrystone: stage-rocket
	cd "$(BASE)/$(WORK)/rocket" && \
	env PYCC="$(PYCC)" PYC_COMPILER_ROOT="$(PYCIRCUIT)" PYC_TOOLCHAIN_ROOT="$(PYC_TOOLCHAIN)" \
	    RISCV_GCC="$(RISCV_GCC)" PYC_SIM_JOBS="$(JOBS)" DHRY_RUNS="$(DHRY_RUNS)" \
	    FIRTOOL="$(FIRTOOL)" ROCKET_FIR="$(ROCKET_FIR)" \
	    bash flows/scripts/run_rocket_bench_case.sh --bench dhrystone
	@echo "产物目录：$(BASE)/$(WORK)/rocket/.pycircuit_out/baselines/rocket_bench_case"

rocket-bench: stage-rocket
	cd "$(BASE)/$(WORK)/rocket" && \
	env PYCC="$(PYCC)" PYC_COMPILER_ROOT="$(PYCIRCUIT)" PYC_TOOLCHAIN_ROOT="$(PYC_TOOLCHAIN)" \
	    RISCV_GCC="$(RISCV_GCC)" PYC_SIM_JOBS="$(JOBS)" CXX="$(CXX)" \
	    FIRTOOL="$(FIRTOOL)" ROCKET_FIR="$(ROCKET_FIR)" \
	    bash flows/scripts/run_rocket_bench_case.sh --bench "$(BENCH)"

boom-bench: stage-rocket
	cd "$(BASE)/$(WORK)/rocket" && \
	env PYCC="$(PYCC)" PYC_COMPILER_ROOT="$(PYCIRCUIT)" PYC_TOOLCHAIN_ROOT="$(PYC_TOOLCHAIN)" \
	    RISCV_GCC="$(RISCV_GCC)" PYC_SIM_JOBS="$(JOBS)" CXX="$(CXX)" FIRTOOL="$(FIRTOOL)" \
	    bash flows/scripts/run_boom_bench_case.sh --bench "$(BENCH)" --with-golden

davinci-align:
	cd "$(BASE)/$(DAVINCI_DIR)" && \
	env PYCC="$(PYCC)" PYCIRCUIT_ROOT="$(PYCIRCUIT)" PYC_TOOLCHAIN_ROOT="$(PYC_TOOLCHAIN)" \
	    CXX="$(CXX)" BUILD_JOBS="$(JOBS)" PYTHON="python3" \
	    bash model/rtl/run_pycircuit_trace_align.sh "$(PYCIRCUIT)" "$(TRACE)" "$(BASE)/$(OUT)" "$(DRAIN_CYCLES)"

clean:
	rm -rf "$(BASE)/$(WORK)"

# ---- submodule 工作流：子模块先推，父仓 bump 跟随（勿只推其一） ----
submodules:
	git -C "$(BASE)" submodule status | cat

submodules-update:
	git -C "$(BASE)" submodule update --remote --recursive

submodules-push:
	cd "$(BASE)/$(ROCKET_DIR)" && git push origin HEAD
	cd "$(BASE)/$(DAVINCI_DIR)" && git push origin HEAD

parent-bump:
	git -C "$(BASE)/.." add baselines
	git -C "$(BASE)/.." commit -m "chore(baselines): bump submodules" || echo "parent: nothing to bump"
	git -C "$(BASE)/.." push origin HEAD

# 工作副本与产物统一落在 baselines/work/（已 gitignore）。
