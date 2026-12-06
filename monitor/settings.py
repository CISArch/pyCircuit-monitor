"""Environment-backed settings for the monitor backend.

All paths are absolute after resolution; nothing outside data_dir is written
at runtime except the temporary work directory.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os


def _path(name: str, default: Path) -> Path:
    raw = os.environ.get(name, "").strip()
    path = Path(raw).expanduser() if raw else default
    return path.resolve()


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc


@dataclass(frozen=True)
class Settings:
    root: Path
    data_dir: Path
    state_db: Path
    tasks_dir: Path
    work_dir: Path
    frontend_dist: Path
    bind: str = "0.0.0.0"
    port: int = 8000
    token: str = ""
    log_retention_days: int = 7
    log_max_gb: float = 100.0
    legacy_log_dir: Path | None = None
    legacy_state_db: Path | None = None
    baselines_file: Path | None = None
    options_file: Path | None = None
    github_repo: str = "CISArch/pyCircuit"
    cxx: str = "g++"
    riscv_gcc: str = ""
    scheduler_enabled: bool = False
    dump_pass_ir: bool = False
    upload_dir: Path | None = None
    upload_max_mb: int = 512
    upload_ttl_hours: int = 24
    poller_enabled: bool = False
    poll_interval_s: int = 30
    auto_baselines: tuple[str, ...] = ()
    feishu_app_id: str = ""
    feishu_app_secret: str = ""
    feishu_chat_id: str = ""
    feishu_dry_run: bool = False
    feishu_bot_enabled: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        root = Path(__file__).resolve().parent.parent
        data_dir = _path("MONITOR_DATA_DIR", root / "data")
        legacy = os.environ.get("AUTO_PERF_LOG_DIR", "").strip()
        legacy_state = os.environ.get("MONITOR_LEGACY_STATE_DB", "").strip()
        uploads = _path("MONITOR_UPLOAD_DIR", data_dir / "uploads")
        return cls(
            root=root,
            data_dir=data_dir,
            state_db=_path("MONITOR_STATE_DB", data_dir / "state.db"),
            tasks_dir=_path("MONITOR_TASKS_DIR", data_dir / "tasks"),
            work_dir=_path("MONITOR_WORK_DIR", data_dir / "work"),
            frontend_dist=_path("MONITOR_FRONTEND_DIST", root / "frontend" / "dist"),
            bind=os.environ.get("MONITOR_BIND", "0.0.0.0").strip() or "0.0.0.0",
            port=_int("MONITOR_PORT", 8000),
            token=os.environ.get("MONITOR_TOKEN", "").strip(),
            log_retention_days=_int("MONITOR_LOG_RETENTION_DAYS", 7),
            log_max_gb=_float("MONITOR_LOG_MAX_GB", 100.0),
            legacy_log_dir=(Path(legacy).expanduser().resolve() if legacy else None),
            legacy_state_db=(
                Path(legacy_state).expanduser().resolve() if legacy_state else None
            ),
            baselines_file=next(
                (
                    p
                    for p in (
                        root / "baselines" / "baselines.yaml",
                        root / "baselines.yaml",
                    )
                    if p.is_file()
                ),
                None,
            ),
            options_file=(
                (root / "baselines" / "options.yaml")
                if (root / "baselines" / "options.yaml").is_file()
                else None
            ),
            github_repo=os.environ.get(
                "MONITOR_GITHUB_REPO",
                os.environ.get("AUTO_PERF_GITHUB_REPO", "CISArch/pyCircuit"),
            ).strip(),
            cxx=os.environ.get("MONITOR_CXX", "g++").strip() or "g++",
            riscv_gcc=os.environ.get("MONITOR_RISCV_GCC", "").strip(),
            scheduler_enabled=os.environ.get("MONITOR_SCHEDULER", "0").strip()
            in {"1", "true", "yes", "on"},
            dump_pass_ir=os.environ.get("MONITOR_DUMP_PASS_IR", "0").strip()
            in {"1", "true", "yes", "on"},
            upload_dir=uploads,
            upload_max_mb=_int("MONITOR_UPLOAD_MAX_MB", 512),
            upload_ttl_hours=_int("MONITOR_UPLOAD_TTL_HOURS", 24),
            poller_enabled=os.environ.get("MONITOR_POLLER", "0").strip()
            in {"1", "true", "yes", "on"},
            poll_interval_s=_int("MONITOR_POLL_INTERVAL_S", 30),
            auto_baselines=tuple(
                part.strip()
                for part in os.environ.get("MONITOR_AUTO_BASELINES", "").split(",")
                if part.strip()
            ),
            feishu_app_id=os.environ.get("AUTO_PERF_FEISHU_APP_ID", "").strip(),
            feishu_app_secret=os.environ.get("AUTO_PERF_FEISHU_APP_SECRET", "").strip(),
            feishu_chat_id=os.environ.get("AUTO_PERF_FEISHU_CHAT_ID", "").strip(),
            feishu_dry_run=os.environ.get("MONITOR_FEISHU_DRY_RUN", "0").strip()
            in {"1", "true", "yes", "on"},
            feishu_bot_enabled=os.environ.get("MONITOR_FEISHU_BOT", "0").strip()
            in {"1", "true", "yes", "on"},
        )

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.tasks_dir, self.work_dir):
            path.mkdir(parents=True, exist_ok=True)
        if self.upload_dir is not None:
            self.upload_dir.mkdir(parents=True, exist_ok=True)
