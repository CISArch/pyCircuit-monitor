"""Unified options: resolution order, env translation, davinci mapping."""

from __future__ import annotations

from pathlib import Path

from monitor.engine.options import cpp_params_json, load, resolve
from monitor.settings import Settings


def make_settings(tmp_path: Path, yaml_text: str | None = None) -> Settings:
    data = tmp_path / "data"
    settings = Settings(
        root=tmp_path,
        baselines_file=tmp_path / "baselines" / "baselines.yaml",
        options_file=tmp_path / "baselines" / "options.yaml",
        data_dir=data,
        state_db=data / "state.db",
        tasks_dir=data / "tasks",
        work_dir=data / "work",
        frontend_dist=tmp_path / "dist",
    )
    settings.ensure_dirs()
    settings.options_file.parent.mkdir(parents=True, exist_ok=True)
    if yaml_text is not None:
        settings.options_file.write_text(yaml_text, encoding="utf-8")
    return settings


DEFAULT_YAML = """
defaults:
  generate: {logic_depth: 4096, extra_pycc_args: ""}
  build: {cxx: g++, cxx_opt: "-O3", verilator_opt: "-O3", jobs: 8}
  run: {dhry_runs: 1000, max_cycles: 100000000}
overrides:
  davinci:
    build: {cxx: clang++-21}
    generate: {logic_depth: 65535, hierarchy: hierarchical, noinline: true,
               split: module, pch: true, compile_budget: false,
               shard_threshold_lines: 1000, shard_threshold_bytes: 4194304,
               shard_max_ast_nodes: 5000}
    run: {drain_cycles: 512, treg_bits: 7}
"""


def test_defaults_and_overrides_per_baseline(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, DEFAULT_YAML)
    rocket = resolve(settings, "rocket")
    assert rocket["PYC_OPT_GENERATE_LOGIC_DEPTH"] == "4096"
    assert rocket["PYC_OPT_BUILD_CXX_OPT"] == "-O3"
    assert "PYC_OPT_RUN_TREG_BITS" not in rocket

    davinci = resolve(settings, "davinci")
    assert davinci["PYC_OPT_BUILD_CXX"] == "clang++-21"
    assert davinci["PYC_OPT_GENERATE_LOGIC_DEPTH"] == "65535"
    assert davinci["PYC_OPT_RUN_TREG_BITS"] == "7"
    assert davinci["PYC_OPT_GENERATE_HIERARCHY"] == "hierarchical"


def test_knobs_beat_yaml(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, DEFAULT_YAML)
    env = resolve(
        settings, "rocket", knobs_options={"generate": {"logic_depth": 2048}}
    )
    assert env["PYC_OPT_GENERATE_LOGIC_DEPTH"] == "2048"


def test_db_settings_between_yaml_and_knobs(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, DEFAULT_YAML)
    db = {
        "options": '{"generate": {"logic_depth": 8192}}',
        "cpp:params": '{"noinline": false}',
    }
    base = resolve(settings, "davinci", db_settings=db)
    assert base["PYC_OPT_GENERATE_LOGIC_DEPTH"] == "8192"
    assert base["PYC_OPT_GENERATE_NOINLINE"] == "0"
    env = resolve(
        settings, "davinci", knobs_options={"generate": {"logic_depth": 1}},
        db_settings=db,
    )
    assert env["PYC_OPT_GENERATE_LOGIC_DEPTH"] == "1"


def test_cpp_params_json_maps_davinci_keys(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, DEFAULT_YAML)
    env = resolve(settings, "davinci")
    params = __import__("json").loads(cpp_params_json(env))
    assert params["logic_depth"] == 65535
    assert params["hierarchy"] == "hierarchical"
    assert params["noinline"] is True
    assert params["pch"] is True
    assert params["shard_threshold_lines"] == 1000


def test_load_rejects_non_mapping(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, "- just a list\n")
    try:
        load(settings)
        raise AssertionError("expected ValueError")
    except ValueError:
        pass
