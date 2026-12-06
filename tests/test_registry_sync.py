"""registry_sync: yaml into DB, stale baseline removal, default pinning."""

from __future__ import annotations

from pathlib import Path

from monitor.settings import Settings
from monitor.store.registry_sync import sync_registry
from monitor.store.repo import Repo


def make_settings(tmp_path: Path) -> Settings:
    data = tmp_path / "data"
    settings = Settings(
        root=tmp_path,
        baselines_file=tmp_path / "baselines" / "baselines.yaml",
        data_dir=data,
        state_db=data / "state.db",
        tasks_dir=data / "tasks",
        work_dir=data / "work",
        frontend_dist=tmp_path / "dist",
    )
    settings.ensure_dirs()
    (tmp_path / "baselines").mkdir(exist_ok=True)
    (tmp_path / "baselines" / "baselines.yaml").write_text(
        "version: 1\ndefault: rocket\nauto: [rocket]\n"
        "baselines:\n"
        "  rocket:\n"
        "    adapter: pycircuit\n"
        "    root: pyCircuitBaseline\n"
        "    visibility: public\n"
        "    mode: program\n"
        "    cases:\n"
        "      - id: dhrystone\n"
        "        command: [\"bash\", \"flows/scripts/run_soc_vn_case.sh\"]\n",
        encoding="utf-8",
    )
    return settings


def test_sync_adds_removes_and_pins_default(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    repo = Repo(settings.state_db)
    repo.upsert_baseline("ibex", "/tmp/ibex", capabilities={"mode": "program"})
    assert sync_registry(settings) == 1
    ids = [item["id"] for item in repo.list_baselines()]
    assert ids == ["rocket"]
    rocket = repo.get_baseline("rocket")
    assert rocket["root"].endswith("pyCircuitBaseline")
    assert repo.get_setting("baselines:default") == "rocket"
    assert repo.get_setting("baselines:auto") == "rocket"


def test_sync_without_config_keeps_table(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    (settings.root / "baselines" / "baselines.yaml").unlink()
    repo = Repo(settings.state_db)
    repo.upsert_baseline("rocket", "/tmp/r")
    assert sync_registry(settings) == 0
    assert [item["id"] for item in repo.list_baselines()] == ["rocket"]
