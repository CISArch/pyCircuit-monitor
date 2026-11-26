# AutoPerf Nangate45 area test (2026-10-07)

## Background

Reference: pyCircuit branch `feat/backend`, `eda/nangate45` — local Yosys/ABC
synthesis into the research-only Nangate45 open cell library
(OpenROAD-flow-scripts pin `2d29bdaf`, SHA-256 checked Liberty).

## Dependencies installed on this host

- `yosys` 0.52 (apt; includes built-in ABC).
- Pinned Nangate45 Liberty at
  `auto_perf/eda/nangate45/vendor/NangateOpenCellLibrary_typical.lib`
  installed by `auto_perf/eda/nangate45/scripts/setup.sh` (vendor/ is
  gitignored).

## Design: decoupled from the performance pipeline

1. `runner.run_task` runs the perf matrix as before. Only when the whole
   perf run is `pass` does it copy the generated Verilog
   (`align-out/dev-rtl/v5_superscalar_v5_core.v`) into the task log dir as
   `area/input.v` (`_save_area_input`).
2. `worker.Worker` then fire-and-forget calls `AreaWorker.submit(result)`.
   Submission never blocks and never changes the perf result; failures to
   find the Verilog only log a warning.
3. `AreaWorker` (its own dispatcher thread + bounded
   `ThreadPoolExecutor`, max `AUTO_PERF_AREA_MAX_CONCURRENT` Yosys
   processes, default 1) runs `area.run_area_synthesis`: the same Yosys
   script as the pyCircuit nangate45 backend (flatten, dfflibmap, abc,
   `stat -liberty`), parses `Chip area` / `Number of cells` from
   `stat.rpt`, and writes `area/area_result.json` next to the task logs.
4. Feishu output is separate: perf card first (unchanged), then a
   standalone `pycircuit 面积测试：branch sha` card
   (`feishu.build_area_card`) once synthesis finishes, with chip area
   (um²) and cell count, or the structured failure/timeout reason.

## Configuration

- `AUTO_PERF_AREA_ENABLED` (default on) — set `0` to disable entirely.
- `AUTO_PERF_AREA_YOSYS` (default `yosys`).
- `AUTO_PERF_AREA_LIBERTY` (default
  `auto_perf/eda/nangate45/vendor/NangateOpenCellLibrary_typical.lib`).
- `AUTO_PERF_AREA_MAX_CONCURRENT` (default 1).
- `AUTO_PERF_AREA_TIMEOUT_S` (default 3600).

`--check-config` reports missing yosys/Liberty while area is enabled.

## Tests

`pytest auto_perf/tests -q` — new `AreaTests` cover report parsing, script
rendering, structured failures, a real-Yosys smoke, pass-only submission,
and the bounded pool end to end.
