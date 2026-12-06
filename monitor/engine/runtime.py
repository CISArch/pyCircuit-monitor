"""Bridge between monitor Settings and the legacy engine Config.

The engine still reads AUTO_PERF_* variables, so the scheduler publishes the
Settings-derived paths once and then asks Config for a per-baseline view.
"""

from __future__ import annotations

import os

from ..settings import Settings
from .config import Config


def ensure_engine_env(settings: Settings) -> None:
    os.environ["AUTO_PERF_LOG_DIR"] = str(settings.tasks_dir)
    os.environ["AUTO_PERF_WORK_DIR"] = str(settings.work_dir)
    os.environ["AUTO_PERF_LOG_RETENTION_DAYS"] = str(settings.log_retention_days)
    os.environ["AUTO_PERF_LOG_MAX_GB"] = str(int(settings.log_max_gb))
    os.environ["AUTO_PERF_CXX"] = settings.cxx
    os.environ["AUTO_PERF_DUMP_PASS_IR"] = "1" if settings.dump_pass_ir else "0"
    if settings.baselines_file is not None:
        os.environ["AUTO_PERF_BASELINES"] = str(settings.baselines_file)
    if settings.riscv_gcc:
        os.environ["AUTO_PERF_RISCV_GCC"] = settings.riscv_gcc


def config_for(settings: Settings, baseline: str) -> Config:
    ensure_engine_env(settings)
    base = Config.from_env()
    if not baseline:
        return base
    try:
        return base.for_baseline(baseline)
    except (ValueError, KeyError):
        # Single-baseline deployments have no registry to switch against.
        return base
