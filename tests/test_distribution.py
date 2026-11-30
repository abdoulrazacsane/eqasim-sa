import hashlib
import importlib.metadata
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from importlib.resources import files
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from eqasim_sa.adapters.fake.simulator import FakeSimulator
from eqasim_sa.core.analyze import analyze
from eqasim_sa.core.plan import (
    DiscreteOATDesign,
    GridDesign,
    SobolDesign,
    _table,
    build_plan,
    load_run_specs,
)
from eqasim_sa.core.run import execute_run
from tests.conftest import cli_project
from tests.provenance_helpers import context_hash, scientific_indicator



OUTPUTS_JSON = json.dumps(
    {
        "age": {"file": "analysis_population/{prefix}age.csv", "separator": ","},
        "persons": {"file": "{prefix}persons.csv", "separator": ";"},
    }
)

def _installed_study(root: Path) -> Path:
    """Make ``root`` an eqasim folder whose study is ``root`` itself.

    Commands then run from ``root`` and name the files of ``root/configs``.
    """

    (root / "eqasim-sa.yml").write_text("study: .\ndata_path: data\n", encoding="utf-8")
    configs = root / "configs"
    configs.mkdir()
    return configs


def installed_script(name: str) -> Path:
    suffix = ".exe" if sys.platform == "win32" else ""
    script = Path(sys.executable).with_name(name + suffix)
    assert script.is_file()
    return script


def test_installed_metadata_and_commands(tmp_path: Path) -> None:
    requirements = importlib.metadata.requires("eqasim-sa") or []
    runtime = [
        requirement for requirement in requirements if "extra ==" not in requirement
    ]
    assert runtime == [
        "pyarrow>=23.0.1",
        "PyYAML<7,>=6.0.3",
        "submitit<2,>=1.5.4",
        "numpy<3,>=2.3.5",
        "pandas<4,>=2.3.3",
        "matplotlib<4,>=3.10.8",
        "SALib==1.5.2",
        "scipy<2,>=1.17.1",
    ]
    assert "synpp" not in runtime
    help_result = subprocess.run(
        [installed_script("eqasim-sa"), "--help"],
        cwd=tmp_path,
        check=True,
        text=True,
        capture_output=True,
        timeout=300,
    )
    init_help = subprocess.run(
        [installed_script("eqasim-sa"), "init", "--help"],
        cwd=tmp_path,
        check=True,
        text=True,
        capture_output=True,
        timeout=300,
    )
    subprocess.run(
        [installed_script("eqasim-sa-fake-pipeline"), "--help"],
        cwd=tmp_path,
        check=True,
        timeout=300,
    )
    assert "init" in help_result.stdout
    assert "fake-run" not in help_result.stdout
    assert "eqasim-run" not in help_result.stdout
    assert "--regenerate-data-manifest" in init_help.stdout
    assert all(
        option not in init_help.stdout
        for option in (
            "--data-manifest",
            "--project-name",
            "--directory",
            "--model-root",
            "--model-config",
            "--data-path",
            "--scratch",
            "--invocation",
        )
    )
    normalized_init_help = " ".join(init_help.stdout.split())
    assert all(
        explanation in normalized_init_help
        for explanation in (
            "uv run eqasim-sa init",
            "study: ../my-study",
            "data_path: ../eqasim-data",
            "model_config: config.yml",
            "default: <study>/scratch",
            "created when absent",
            "invocation: [uv, run, --locked, python, -m, synpp]",
            "<study>/manifest.json",
            "without planning or executing any campaign",
        )
    )
    normalized_help = " ".join(help_result.stdout.split())
    assert "--config FILE" in normalized_help
    assert "uv run eqasim-sa plan 01-grid" in normalized_help
    resources = {
        name: files("eqasim_sa.templates").joinpath(name)
        for name in (
            "README.md", "00-calibration.yml", "01-grid.yml", "02-discrete-oat.yml", "03-sobol.yml"
        )
    }
    assert all(resource.is_file() for resource in resources.values())
    readme = resources["README.md"].read_text()
    assert "@RUNNER@" not in readme
    assert "It did not" in readme and "uv run eqasim-sa plan 01-grid" in readme
    assert all(
        '@DATA_MANIFEST@' in resources[name].read_text()
        for name in ("00-calibration.yml", "01-grid.yml", "02-discrete-oat.yml", "03-sobol.yml")
    )
    assert "method: discrete_oat" in resources["02-discrete-oat.yml"].read_text()
    assert "design_seed: 20260817" in resources["02-discrete-oat.yml"].read_text()
    assert "method: sobol" in resources["03-sobol.yml"].read_text()
    assert "base_sample_size: 8" in resources["03-sobol.yml"].read_text()
    for name in ("01-grid.yml", "02-discrete-oat.yml", "03-sobol.yml"):
        assert "  sampling_rate: [" in resources[name].read_text()
        assert "age_scheme" not in resources[name].read_text()
    starter_configs = [
        resources[name].read_text()
        for name in (
            "00-calibration.yml",
            "01-grid.yml",
            "02-discrete-oat.yml",
            "03-sobol.yml",
        )
    ]
    assert all(
        "HTS adjust with INSEE population weights" not in text
        for text in starter_configs
    )
    assert all(text.count("references: [INSEE]") == 1 for text in starter_configs)
    assert all(text.count("references: [HTS]") == 2 for text in starter_configs)

    base = {
        "config": {
            "sampling_rate": 0.001,
            "income_assignation_method": "uniform",
            "random_seed": 1,
        }
    }
    factors = {
        "sampling_rate": [0.001, 0.002],
        "income_assignation_method": ["uniform", "bhepop2"],
    }
    descriptor = {
        "eqasimSourceSha256": "a",
        "dataManifestSha256": "b",
        "lockfileSha256": "c",
        "eqasimSaVersion": "d",
    }
    sealed_context_hash = context_hash(descriptor)
    grid = GridDesign(
        base,
        factors,
        (1201, 1202),
        sealed_context_hash,
        descriptor,
        Path("grid"),
    )
    grid_table = _table(grid, tuple(sorted(factors)))
    assert grid_table.num_rows == 8
    assert len(set(grid_table["runId"].to_pylist())) == 8
    oat = DiscreteOATDesign(
        base,
        {"sampling_rate": [0.001, 0.002, 0.003]},
        (1301, 1302),
        sealed_context_hash,
        descriptor,
        Path("discrete-oat"),
        2,
        20260817,
    )
    oat_table = _table(oat, ("sampling_rate",))
    assert oat_table.num_rows == 8
    assert len(set(oat_table["runId"].to_pylist())) == 6
    assert set(oat_table["sampling_rate"].to_pylist()) == {0.001, 0.002, 0.003}
    sobol = SobolDesign(
        base,
        factors,
        (1401, 1402),
        sealed_context_hash,
        descriptor,
        Path("sobol"),
        4,
        20260814,
    )
    sobol_table = _table(sobol, tuple(sorted({**factors, "seed": [1401, 1402]})))
    assert sobol_table.num_rows == 32
    assert len(set(sobol_table["runId"].to_pylist())) == 8


def test_installed_init_generates_template_without_campaign_execution(tmp_path: Path) -> None:
    model, data = tmp_path / "model", tmp_path / "data"
    model.mkdir()
    data.mkdir()
    (model / "config.yml").write_text(
        "working_directory: /cache\nrun: [synthesis.output, analysis.synthesis.population]\nconfig:\n"
        "  sampling_rate: 0.001\n  random_seed: 1\n  data_path: /data\n  processes: 1\n"
    )
    (model / "uv.lock").write_text("version = 1\n")
    (data / "input.txt").write_text("installed wheel\n")

    (model / "eqasim-sa.yml").write_text(
        "study: ../wheel-project\ndata_path: ../data\n", encoding="utf-8"
    )
    completed = subprocess.run(
        [installed_script("eqasim-sa"), "init"],
        cwd=model,
        check=True,
        text=True,
        capture_output=True,
        timeout=300,
    )

    payload = json.loads(completed.stdout)
    root = tmp_path / "wheel-project"
    assert payload["manifest"] == "manifest.json"
    assert set(payload) == {
        "status", "initVersion", "projectName", "manifest", "readme",
        "metaConfigs", "restored", "kept", "elapsedSeconds", "error",
    }
    assert (root / "manifest.json").is_file()
    assert not any((root / "campaigns").iterdir())
    assert not tuple(root.rglob("plan.parquet"))
    assert all((root / path).is_file() for path in payload["metaConfigs"].values())
    assert payload["projectName"] == "wheel-project"
    readme = (root / "README.md").read_text()
    assert "uv run --project" not in readme and "--meta-config" not in readme
    commands = [line for line in readme.splitlines() if line.startswith("uv run eqasim-sa ")]
    assert commands and all(len(line.split()) == 5 for line in commands)
    # The generated configuration names work from the eqasim folder.
    shown = subprocess.run(
        [installed_script("eqasim-sa"), "show-config", "01-grid"],
        cwd=model,
        check=True,
        text=True,
        capture_output=True,
        timeout=300,
    )
    assert "campaign: wheel-project-grid" in shown.stdout


@pytest.mark.usefixtures("synthetic_indicator")
def test_installed_wheel_sobol_plan_fake_runs_and_analysis_end_to_end(
    tmp_path: Path,
) -> None:
    root, workdir = tmp_path / "campaign", tmp_path / "workdir"
    workdir.mkdir()
    descriptor = {
        "eqasimSourceSha256": "a",
        "dataManifestSha256": "b",
        "lockfileSha256": "c",
        "eqasimSaVersion": "0.1.0",
    }
    encoded = json.dumps(descriptor, sort_keys=True, separators=(",", ":")).encode()
    context_hash = hashlib.sha256(b"eqasim-sa:context:v3\0" + encoded).hexdigest()
    design = SobolDesign(
        {"config": {"a": 0}},
        {"a": [0, 1]},
        (11, 12),
        context_hash,
        descriptor,
        root,
        base_sample_size=8,
        design_seed=7,
    )
    planned = build_plan(design)
    specs = load_run_specs(root / "plan.parquet", design, "wheel-sobol")
    results = [execute_run(spec, FakeSimulator(), root, workdir) for spec in specs]
    # The fake pipeline writes one row: its "value" cell is the Sobol output.
    indicator = scientific_indicator(
        "population", "seed", class_column="person_id", synthetic_column="value"
    )
    result = analyze(
        root,
        (indicator,),
        campaign="wheel-sobol",
        completeness_threshold=1.0,
        seed_role="factor",
        method="sobol",
        bootstrap_resamples=7,
        confidence_level=0.9,
    )
    rows = pq.read_table(result.sensitivity_path).to_pylist()
    assert planned.design_positions == 48
    assert planned.unique_runs == len(specs) < planned.design_positions
    assert all(item.status == "completed" for item in results)
    assert result.sensitivity_method == "sobol"
    assert {row["factor"] for row in rows} == {"a", "seed"}


def test_canonical_spec_and_epics_match_architecture_contract() -> None:
    project = Path(__file__).resolve().parents[2]
    spec = (project / "_bmad-output/specs/spec-eqasim-sa/SPEC.md").read_text()
    epics = (project / "_bmad-output/planning-artifacts/epics.md").read_text()
    for document in (spec, epics):
        assert "AD-1" in document and "AD-20" in document
        assert "2 500 lignes" in document
        assert "N(2D+2) <= 2**63-1" in document
        assert "bootstrap_resamples" in document and "2**63-1" in document


def test_installed_plan_creates_replays_and_refuses_conflict(tmp_path: Path) -> None:
    model = tmp_path / "model"
    model.mkdir()
    (model / "config.yml").write_text(
        "working_directory: /ignored\nrun: [synthesis.output, analysis.synthesis.population]\nconfig:\n  rate: 0.1\n  sampling_rate: 0.1\n  random_seed: 9\n"
    )
    (model / "lock.yml").write_text("locked\n")
    (model / "pipeline.py").write_text("STAGES = []\n")
    (tmp_path / "manifest.json").write_text("{}\n")
    meta = _installed_study(tmp_path) / "meta.yml"
    template = (
        "campaign: demo\ncampaign_root: ../{root}\nmodel:\n  config: config.yml\n  root: ../model\n"
        "  data_manifest: ../manifest.json\n  lockfile: ../model/lock.yml\n"
        "analysis:\n  completeness_threshold: 1.0\n"
        "experiment:\n  method: grid\n  seeds: [41, 42]\n"
        "parameters:\n  rate:\n    values: [{values}]\n"
        "outputs:\n  persons: {{}}\n"
    )
    meta.write_text(template.format(root="campaign", values="0.1, 0.2"))
    command = [installed_script("eqasim-sa"), "plan", "meta"]
    created = subprocess.run(
        command, cwd=tmp_path, check=True, text=True, capture_output=True, timeout=300
    )
    before = (tmp_path / "campaign" / "plan.parquet").read_bytes()
    unchanged = subprocess.run(
        command, cwd=tmp_path, check=True, text=True, capture_output=True, timeout=300
    )
    meta.write_text(template.format(root="campaign", values="0.3"))
    failed = subprocess.run(command, cwd=tmp_path, text=True, capture_output=True, timeout=300)
    assert json.loads(created.stdout)["status"] == "created"
    assert json.loads(unchanged.stdout)["status"] == "unchanged"
    assert failed.returncode == 1 and json.loads(failed.stdout)["status"] == "failed"
    assert (tmp_path / "campaign" / "plan.parquet").read_bytes() == before
    meta.write_text(template.format(root="campaign-2", values="0.1, 0.2"))
    subprocess.run(command, cwd=tmp_path, check=True, text=True, capture_output=True, timeout=300)
    assert (tmp_path / "campaign-2" / "plan.parquet").read_bytes() == before
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    meta.write_text(
        meta.read_text() + "execution:\n  backend: local\n  workers: 2\n"
        f"  scratch: {scratch}\n  invocation: [{sys.executable}, "
        f"{Path(__file__).with_name('eqasim_spy.py')}]\n"
    )
    environment = os.environ.copy()
    environment["EQASIM_SPY_RECORD"] = str(tmp_path / "campaign-record.json")
    executed = subprocess.run(
        [installed_script("eqasim-sa"), "run", "meta"],
        cwd=tmp_path,
        env=environment,
        check=True,
        text=True,
        capture_output=True,
        timeout=300,
    )
    assert json.loads(executed.stdout) == {
        "status": "completed",
        "total": 4,
        "completed": 4,
        "skipped": 0,
        "failed": 0,
        "failures": [],
        "error": None,
    }
    calibration = meta.with_name("calibration.yml")
    calibration.write_text(meta.read_text())
    meta.write_text(
        meta.read_text().replace(
            "campaign_root: ../campaign-2", "campaign_root: ../campaign-estimate"
        )
    )
    subprocess.run(
        [installed_script("eqasim-sa"), "plan", "meta.yml"],
        cwd=tmp_path,
        check=True,
        timeout=300,
    )
    estimate = subprocess.run(
        [
            installed_script("eqasim-sa"),
            "estimate",
            "meta",
            "--calibration",
            "calibration",
        ],
        cwd=tmp_path,
        check=True,
        text=True,
        capture_output=True,
        timeout=300,
    )
    payload = json.loads(estimate.stdout)
    marker_bytes = sum(
        path.stat().st_size for path in (tmp_path / "campaign-2" / "runs").iterdir()
    )
    archive_bytes = sum(
        path.stat().st_size
        for path in (tmp_path / "campaign-2" / "archives").rglob("*")
        if path.is_file()
    )
    assert payload["status"] == "estimated" and payload["runs"] == 4
    assert payload["designPositions"] == 4 and payload["calibrationRuns"] == 4
    assert (
        payload["estimatedDiskBytes"]
        == (tmp_path / "campaign-estimate" / "plan.parquet").stat().st_size
        + marker_bytes
        + archive_bytes
    )
    static = subprocess.run(
        [
            installed_script("eqasim-sa"),
            "check",
            "meta",
            "--calibration",
            "calibration",
        ],
        cwd=tmp_path,
        env=environment,
        check=True,
        text=True,
        capture_output=True,
        timeout=300,
    )
    static_payload = json.loads(static.stdout)
    assert static_payload["status"] == "valid"
    assert [item["name"] for item in static_payload["checks"]] == [
        "metaConfig",
        "sealedPlan",
        "uniqueConfigSeedPairs",
        "eqasimEnvironment",
        "backend",
        "path_length",
        "same_machine",
        "diskSpace",
    ]
    smoke = subprocess.run(
        [
            installed_script("eqasim-sa"),
            "check",
            "meta",
            "--calibration",
            "calibration",
            "--smoke",
        ],
        cwd=tmp_path,
        env=environment,
        check=True,
        text=True,
        capture_output=True,
        timeout=300,
    )
    smoke_payload = json.loads(smoke.stdout)
    assert smoke_payload["status"] == "valid" and smoke_payload["checks"][-1] == {
        "name": "smoke",
        "status": "passed",
        "error": None,
    }
    meta.write_text(calibration.read_text())
    (tmp_path / "campaign-record.json").unlink()
    resumed = subprocess.run(
        [installed_script("eqasim-sa"), "run", "meta"],
        cwd=tmp_path,
        env=environment,
        check=True,
        text=True,
        capture_output=True,
        timeout=300,
    )
    assert json.loads(resumed.stdout) == {
        "status": "completed",
        "total": 0,
        "completed": 0,
        "skipped": 0,
        "failed": 0,
        "failures": [],
        "error": None,
    }
    assert not (tmp_path / "campaign-record.json").exists()
    meta.write_text(template.format(root="campaign-concurrent", values="0.1, 0.2"))
    processes = [
        subprocess.Popen(command, cwd=tmp_path, text=True, stdout=subprocess.PIPE)
        for _ in range(2)
    ]
    concurrent = [process.communicate(timeout=30) for process in processes]
    assert all(process.returncode == 0 for process in processes)
    assert {json.loads(output)["status"] for output, _ in concurrent} == {
        "created",
        "unchanged",
    }


@pytest.mark.posix_only
def test_installed_campaign_interrupts_resumes_then_is_noop(tmp_path: Path) -> None:
    model = tmp_path / "model"
    model.mkdir()
    (model / "config.yml").write_text(
        "working_directory: /x\nrun: [synthesis.output, analysis.synthesis.population]\nconfig:\n  rate: 0.1\n  random_seed: 9\n"
    )
    (model / "lock.yml").write_text("locked\n")
    (model / "pipeline.py").write_text("STAGES = []\n")
    (tmp_path / "manifest.json").write_text("{}\n")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    meta = _installed_study(tmp_path) / "meta.yml"
    meta.write_text(
        "campaign: demo\ncampaign_root: ../campaign\nmodel:\n  config: config.yml\n  root: ../model\n"
        "  data_manifest: ../manifest.json\n  lockfile: ../model/lock.yml\n"
        "analysis:\n  completeness_threshold: 1.0\n"
        "experiment:\n  method: grid\n  seeds: [41]\nparameters:\n  rate:\n    values: [0.1]\n"
        "outputs:\n  persons: {}\n"
        f"execution:\n  backend: local\n  workers: 1\n  scratch: {scratch}\n"
        f"  invocation: [{sys.executable}, {Path(__file__).with_name('eqasim_spy.py')}]\n"
    )
    command = [installed_script("eqasim-sa"), "run", "meta"]
    subprocess.run(
        [installed_script("eqasim-sa"), "plan", "meta"],
        cwd=tmp_path,
        check=True,
        timeout=300,
    )
    environment = os.environ.copy()
    record = tmp_path / "record.json"
    environment.update(EQASIM_SPY_RECORD=str(record), EQASIM_SPY_SLEEP="60")
    process = subprocess.Popen(command, cwd=tmp_path, env=environment)
    deadline = __import__("time").monotonic() + 10
    while not record.exists() and __import__("time").monotonic() < deadline:
        __import__("time").sleep(0.02)
    assert record.exists()
    process.send_signal(__import__("signal").SIGINT)
    assert process.wait(timeout=10) == 130
    assert not (tmp_path / "campaign" / "runs").exists()
    environment.pop("EQASIM_SPY_SLEEP")
    resumed = subprocess.run(
        command,
        cwd=tmp_path,
        env=environment,
        check=True,
        text=True,
        capture_output=True,
        timeout=300,
    )
    noop = subprocess.run(
        command,
        cwd=tmp_path,
        env=environment,
        check=True,
        text=True,
        capture_output=True,
        timeout=300,
    )
    assert json.loads(resumed.stdout)["total"] == 1
    assert json.loads(noop.stdout) == {
        "status": "completed",
        "total": 0,
        "completed": 0,
        "skipped": 0,
        "failed": 0,
        "failures": [],
        "error": None,
    }


def test_installed_cli_completes_then_skips(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "working_directory": "/ignored",
                "run": ["fake.population"],
                "config": {"sampling_rate": 0.1, "processes": 3},
            }
        ),
        encoding="utf-8",
    )
    command = [
        installed_script("eqasim-sa"),
        "fake-run",
        "--campaign-root",
        tmp_path / "campaign",
        "--campaign",
        "demo",
        "--config",
        config,
        "--seed",
        "42",
        "--expected-context-hash",
        "c" * 64,
        "--current-context-hash",
        "c" * 64,
        "--workdir",
        tmp_path / "work",
    ]
    first = subprocess.run(
        command, cwd=tmp_path, check=True, text=True, capture_output=True, timeout=300
    )
    second = subprocess.run(
        command, cwd=tmp_path, check=True, text=True, capture_output=True, timeout=300
    )
    assert json.loads(first.stdout)["status"] == "completed"
    assert json.loads(second.stdout)["status"] == "skipped"
    run_id = json.loads(first.stdout)["runId"]
    assert pq.read_table(
        tmp_path / "campaign" / "runs" / f"{run_id}.parquet"
    ).column_names[-2:] == [
        "sampling_rate",
        "processes",
    ]


def test_fake_simulator_prefers_script_next_to_python(tmp_path: Path) -> None:
    # A decoy that fails when run, placed first on PATH: the run only succeeds
    # if the pipeline installed next to Python wins. Windows finds commands on
    # PATH through PATHEXT, so its decoy needs a ``.cmd`` extension.
    if sys.platform == "win32":
        injected = tmp_path / "eqasim-sa-fake-pipeline.cmd"
        injected.write_bytes(b"@exit /b 99\r\n")
    else:
        injected = tmp_path / "eqasim-sa-fake-pipeline"
        injected.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
        injected.chmod(0o755)
    environment = os.environ.copy()
    environment["PATH"] = os.pathsep.join([str(tmp_path), environment["PATH"]])
    found = shutil.which("eqasim-sa-fake-pipeline", path=environment["PATH"])
    assert found is not None
    assert os.path.normcase(found) == os.path.normcase(str(injected))
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"run": [], "config": {}}), encoding="utf-8")
    command = [
        installed_script("eqasim-sa"),
        "fake-run",
        "--campaign-root",
        tmp_path / "campaign",
        "--campaign",
        "demo",
        "--config",
        config,
        "--seed",
        "42",
        "--expected-context-hash",
        "c" * 64,
        "--current-context-hash",
        "c" * 64,
        "--workdir",
        tmp_path / "work",
    ]
    result = subprocess.run(
        command, cwd=tmp_path, env=environment, text=True, capture_output=True, timeout=300
    )
    assert result.returncode == 0
    assert json.loads(result.stdout)["status"] == "completed"


@pytest.mark.parametrize(
    ("is_windows", "name"),
    [(False, "eqasim-sa-fake-pipeline"), (True, "eqasim-sa-fake-pipeline.exe")],
)
def test_fake_simulator_finds_sibling_by_console_script_name(
    tmp_path: Path, monkeypatch, is_windows: bool, name: str
) -> None:
    from eqasim_sa.adapters.fake import simulator as fake_simulator
    from eqasim_sa.utils import platform

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / name).write_bytes(b"")
    launched: list[list[str]] = []

    def record(argv, **_kwargs):
        launched.append(argv)
        raise RuntimeError("stop after launch")

    monkeypatch.setattr(platform, "IS_WINDOWS", is_windows)
    monkeypatch.setattr(sys, "executable", str(scripts / "python"))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(fake_simulator.subprocess, "run", record)
    with pytest.raises(RuntimeError, match="stop after launch"):
        FakeSimulator().simulate({}, 1, tmp_path / "work")
    assert launched[0][0] == str(scripts / name)


def test_cli_reports_non_object_config_as_structured_failure(tmp_path: Path) -> None:
    for document in ([], {"config": None}):
        config = tmp_path / f"config-{len(list(tmp_path.glob('config-*')))}.json"
        config.write_text(json.dumps(document), encoding="utf-8")
        result = subprocess.run(
            [
                installed_script("eqasim-sa"),
                "fake-run",
                "--campaign-root",
                tmp_path / "campaign",
                "--campaign",
                "demo",
                "--config",
                config,
                "--seed",
                "42",
                "--expected-context-hash",
                "c" * 64,
                "--current-context-hash",
                "c" * 64,
                "--workdir",
                tmp_path / "work",
            ],
            cwd=tmp_path,
            text=True,
            capture_output=True,
            timeout=300,
        )
        assert result.returncode == 1
        assert json.loads(result.stdout)["status"] == "failed"


def test_plan_cli_never_reports_an_empty_error(tmp_path, monkeypatch, capsys) -> None:
    from eqasim_sa.cli import dispatch

    cli_project(tmp_path, monkeypatch, "meta")
    monkeypatch.setattr(sys, "argv", ["eqasim-sa", "plan", "meta"])
    status = dispatch(
        None, None, plan_factory=lambda path: (_ for _ in ()).throw(Exception())
    )
    assert status == 1 and json.loads(capsys.readouterr().out)["error"] == "Exception"


def test_fake_executable_requires_request_and_manifest(tmp_path: Path) -> None:
    result = subprocess.run(
        [installed_script("eqasim-sa-fake-pipeline")],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=300,
    )
    assert result.returncode != 0


def test_installed_cli_runs_eqasim_subprocess_then_skips(tmp_path: Path) -> None:
    config = tmp_path / "config.yml"
    config.write_text(
        "working_directory: /ignored\nrun: [synthesis.output, analysis.synthesis.population]\nconfig:\n"
        "  sampling_rate: 0.001\n  random_seed: 9\n"
        "  hts: edgt_44\n  income_assignation_method: bhepop2\n"
        "  gtfs_path: secret/path\n  output_prefix: nantes_\n  output_path: /ignored\n",
        encoding="utf-8",
    )
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    record = tmp_path / "record.json"
    environment = os.environ.copy()
    environment["EQASIM_SPY_RECORD"] = str(record)
    invocation = [sys.executable, str(Path(__file__).with_name("eqasim_spy.py"))]
    command = [
        installed_script("eqasim-sa"),
        "eqasim-run",
        "--campaign-root",
        tmp_path / "campaign",
        "--campaign",
        "nantes.v1",
        "--config-yaml",
        config,
        "--eqasim-root",
        tmp_path,
        "--invocation-json",
        json.dumps(invocation),
        "--scratch",
        scratch,
        "--seed",
        "42",
        "--expected-context-hash",
        "c" * 64,
        "--current-context-hash",
        "c" * 64,
        "--outputs-json",
        OUTPUTS_JSON,
    ]
    first = subprocess.run(
        command,
        cwd=tmp_path,
        env=environment,
        check=True,
        text=True,
        capture_output=True,
        timeout=300,
    )
    first_record = json.loads(record.read_text())
    record.unlink()
    second = subprocess.run(
        command,
        cwd=tmp_path,
        env=environment,
        check=True,
        text=True,
        capture_output=True,
        timeout=300,
    )
    first_result = json.loads(first.stdout)
    assert first_result["status"] == "completed"
    assert json.loads(second.stdout)["status"] == "skipped"
    assert first_record["cwd"] == str(tmp_path)
    assert not record.exists()
    archives = tmp_path / "campaign" / "archives" / first_result["runId"]
    assert sorted(path.name for path in archives.iterdir()) == [
        "age.csv",
        "persons.csv",
    ]
    ledger = pq.read_table(
        tmp_path / "campaign" / "runs" / f"{first_result['runId']}.parquet"
    )
    assert ledger.column_names[-3:] == [
        "sampling_rate",
        "hts",
        "income_assignation_method",
    ]
    assert "gtfs_path" not in ledger.column_names


def test_installed_cli_publishes_eqasim_failure_log(tmp_path: Path) -> None:
    config = tmp_path / "config.yml"
    config.write_text(
        "working_directory: /ignored\nrun: [synthesis.output, analysis.synthesis.population]\nconfig:\n  output_prefix: nantes_\n",
        encoding="utf-8",
    )
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    environment = os.environ.copy()
    environment["EQASIM_SPY_RECORD"] = str(tmp_path / "record.json")
    environment["EQASIM_SPY_FAIL"] = "7"
    result = subprocess.run(
        [
            installed_script("eqasim-sa"),
            "eqasim-run",
            "--campaign-root",
            tmp_path / "campaign",
            "--campaign",
            "nantes.v1",
            "--config-yaml",
            config,
            "--eqasim-root",
            tmp_path,
            "--invocation-json",
            json.dumps(
                [
                    sys.executable,
                    str(Path(__file__).with_name("eqasim_spy.py")),
                ]
            ),
            "--scratch",
            scratch,
            "--seed",
            "42",
            "--expected-context-hash",
            "c" * 64,
            "--current-context-hash",
            "c" * 64,
            "--outputs-json",
            OUTPUTS_JSON,
        ],
        cwd=tmp_path,
        env=environment,
        text=True,
        capture_output=True,
        timeout=300,
    )
    payload = json.loads(result.stdout)
    assert result.returncode == 1
    assert payload["status"] == "failed"
    assert "code 7" in payload["error"]
    assert (tmp_path / "campaign" / "logs" / f"{payload['runId']}.log").is_file()
    assert not (tmp_path / "campaign" / "runs" / f"{payload['runId']}.parquet").exists()


def test_version_option_prints_the_installed_version(tmp_path: Path) -> None:
    completed = subprocess.run(
        [installed_script("eqasim-sa"), "--version"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=300,
    )

    assert completed.returncode == 0
    assert completed.stdout == f"eqasim-sa {importlib.metadata.version('eqasim-sa')}\n"
