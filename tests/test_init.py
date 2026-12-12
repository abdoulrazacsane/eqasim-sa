import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import yaml

from eqasim_sa.adapters.application import main
from eqasim_sa.adapters.project_init import init_from_inputs, init_from_project
from eqasim_sa.adapters.meta_config import load_meta_config
from eqasim_sa.adapters.meta_config_defaults import DEFAULT_INVOCATION
from eqasim_sa.cli import dispatch, parser
from tests.conftest import cli_project, make_symlink


SOBOL_POSITIONS, SOBOL_UNIQUE = 48, 4
METHODS = ("calibration", "grid", "discrete-oat", "sobol")


def inputs(tmp_path: Path) -> tuple[Path, Path]:
    model = tmp_path / "model"
    model.mkdir()
    (model / "config.yml").write_text(
        "working_directory: /cache\nrun: [synthesis.output, analysis.synthesis.population]\nconfig:\n"
        "  processes: 4\n  sampling_rate: 0.001\n  random_seed: 1234\n"
        "  data_path: /data\n  output_path: /output\n  output_prefix: nantes_\n"
    )
    (model / "uv.lock").write_text("version = 1\n")
    data = tmp_path / "data"
    data.mkdir()
    # Byte-exact: the data manifest seals raw bytes, and the expected size and
    # sha256 in the tests are those of the LF file on every OS.
    (data / "input.txt").write_bytes(b"first\n")
    return model, data


def invocation() -> tuple[str, ...]:
    return "python", "-m", "synpp"


def _write_project_file(
    model: Path, study: Path, data: Path, extra: str = "", *, relative: bool = True
) -> Path:
    """Write ``model/eqasim-sa.yml`` with the invocation of ``invocation()``."""

    def shown(path: Path) -> str:
        return json.dumps(os.path.relpath(path, model) if relative else str(path))

    path = model / "eqasim-sa.yml"
    path.write_text(
        f"study: {shown(study)}\ndata_path: {shown(data)}\n"
        f"invocation: {json.dumps(list(invocation()))}\n{extra}",
        encoding="utf-8",
    )
    return path


def _init_cli(monkeypatch: pytest.MonkeyPatch, capsys, *arguments: str):
    monkeypatch.setattr(sys, "argv", ["eqasim-sa", *arguments])
    status = main()
    return status, json.loads(capsys.readouterr().out)


def initialize(tmp_path: Path, name: str = "my-study"):
    model, data = inputs(tmp_path)
    root = tmp_path / name
    result = init_from_inputs(
        name, root, model, data, None, invocation()
    )
    return result, root, model, data


def test_init_is_a_pure_atomic_template_generator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    model, data = inputs(tmp_path)
    root = tmp_path / "project"

    from eqasim_sa.adapters import application

    def forbidden(*args, **kwargs):
        raise AssertionError("pipeline/subprocess call from init")

    for name in (
        "plan_from_meta_config", "run_from_meta_config", "estimate_from_meta_config",
        "check_from_meta_config", "analyze_from_meta_config",
    ):
        monkeypatch.setattr(application, name, forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)

    result = init_from_inputs(
        "project", root, model, data, None, invocation()
    )

    assert result == {
        "status": "initialized",
        "initVersion": 4,
        "projectName": "project",
        "projectFile": "eqasim-sa.yml",
        "manifest": "manifest.json",
        "readme": "README.md",
        "metaConfigs": {
            "calibration": "configs/00-calibration.yml",
            "grid": "configs/01-grid.yml",
            "discrete_oat": "configs/02-discrete-oat.yml",
            "sobol": "configs/03-sobol.yml",
        },
        "restored": [],
        "kept": [],
        "next": None,
        "elapsedSeconds": result["elapsedSeconds"],
        "error": None,
    }
    assert {path.name for path in root.iterdir()} == {
        "manifest.json", "README.md", "configs", "campaigns", "scratch",
        ".gitattributes",
    }
    assert not any((root / "campaigns").iterdir())
    assert not tuple(root.rglob("plan.parquet"))
    assert not tuple(root.rglob("runs"))
    assert not tuple(root.rglob("archives"))
    manifest = json.loads((root / "manifest.json").read_text())
    assert manifest["files"] == [
        {
            "path": "input.txt",
            "size": 6,
            "sha256": "b640e840b19d378660b32fb51ae18d67dccb4a8596a29e7bd72c1b2ae5928f41",
        }
    ]
    for index, method in enumerate(METHODS):
        text = (root / f"configs/{index:02d}-{method}.yml").read_text()
        assert "data_manifest: \"../manifest.json\"" in text
        expected_campaign = "discrete_oat" if method == "discrete-oat" else method
        assert f"campaign: project-{expected_campaign}" in text
        assert "HTS adjust with INSEE population weights" not in text
        assert text.count("references: [INSEE]") == 1
        assert text.count("references: [HTS]") == 2
        assert "  sampling_rate: [" in text
        assert "config: \"config.yml\"" in text
        assert "analysis.synthesis.population" in text
        for name in ("persons", "households", "trips", "activities", "activities_spatial"):
            assert f"\n  {name}: {{}}\n" in text
        assert "activities.gpkg" not in text
        assert "# matching_minimum_age: [0, 5, 12]" in text
        assert "age_scheme" not in text and "projection_" + "year" not in text
    readme = (root / "README.md").read_text()
    assert "did not\nplan a campaign" in readme
    # Commands run from the eqasim folder, the same in every shell.
    assert "uv run eqasim-sa plan 00-calibration\n" in readme
    assert "uv run eqasim-sa plot 01-grid\n" in readme
    assert readme.index("uv run eqasim-sa plan") < readme.index("uv run eqasim-sa check")
    for shell_only in ("${", "SA=", "--meta-config", "--project", "```bash"):
        assert shell_only not in readme
    # The README describes the worker count the starters actually write.
    workers = {
        yaml.safe_load(path.read_text())["execution"]["workers"]
        for path in (root / "configs").glob("*.yml")
    }
    assert workers == {2}
    flat = " ".join(readme.split())
    assert "one worker when `workers` is absent" in flat
    assert "the starters write `workers: 2`" in flat


def test_init_accepts_a_custom_model_config(
    tmp_path: Path,
) -> None:
    model, data = inputs(tmp_path)
    (model / "custom.yml").write_text(
        "working_directory: /cache\nrun: [synthesis.output, analysis.synthesis.population]\nconfig:\n"
        "  sampling_rate: 0.001\n"
    )
    result = init_from_inputs(
        "project", tmp_path / "project", model, data, None, invocation(), Path("custom.yml")
    )
    assert result["status"] == "initialized"


def test_init_is_byte_and_mtime_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, root, model, data = initialize(tmp_path)
    states = {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in root.rglob("*") if path.is_file()
    }

    monkeypatch.setattr(
        "eqasim_sa.adapters.project_init.generate_data_manifest",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("data rehashed")),
    )
    repeated = init_from_inputs(
        "my-study", root, model, data, None, invocation()
    )

    assert result["status"] == "initialized" and repeated["status"] == "unchanged"
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in states} == states


GITATTRIBUTES = (
    "*.yml text eol=lf\n"
    "*.yaml text eol=lf\n"
    "*.json text eol=lf\n"
    "*.lock text eol=lf\n"
)


def test_init_writes_gitattributes(tmp_path: Path) -> None:
    _, project, _, _ = initialize(tmp_path)

    assert (project / ".gitattributes").read_text(encoding="utf-8") == GITATTRIBUTES
    assert (project / ".gitattributes").read_bytes() == GITATTRIBUTES.encode()


def test_init_resume_keeps_user_gitattributes(tmp_path: Path) -> None:
    _, project, model, data = initialize(tmp_path)
    attributes = project / ".gitattributes"
    attributes.write_bytes(b"* text=auto\r\n")

    result = init_from_inputs(
        "my-study", project, model, data, None, invocation()
    )

    assert result["status"] == "unchanged" and result["restored"] == []
    assert attributes.read_bytes() == b"* text=auto\r\n"


def test_init_resume_restores_missing_gitattributes(tmp_path: Path) -> None:
    _, project, model, data = initialize(tmp_path)
    (project / ".gitattributes").unlink()

    result = init_from_inputs(
        "my-study", project, model, data, None, invocation()
    )

    assert result["status"] == "unchanged"
    assert result["restored"] == [".gitattributes"]
    assert (project / ".gitattributes").read_text(encoding="utf-8") == GITATTRIBUTES


def test_init_rejects_symlinked_gitattributes(tmp_path: Path) -> None:
    _, project, model, data = initialize(tmp_path)
    attributes = project / ".gitattributes"
    target = tmp_path / "foreign-attributes"
    target.write_text("* -text\n", encoding="utf-8")
    attributes.unlink()
    make_symlink(attributes, target)

    with pytest.raises(FileExistsError, match="foreign content"):
        init_from_inputs("my-study", project, model, data, None, invocation())
    assert target.read_text(encoding="utf-8") == "* -text\n"


def test_init_regenerates_only_the_local_manifest(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path)
    static = {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in (root / "README.md", *sorted((root / "configs").iterdir()))
    }
    before = (root / "manifest.json").read_bytes()
    (data / "second.txt").write_text("second\n")

    unchanged = init_from_inputs(
        "my-study", root, model, data, None, invocation()
    )
    regenerated = init_from_inputs(
        "my-study", root, model, data, None, invocation(),
        regenerate_data_manifest=True,
    )

    assert unchanged["status"] == "unchanged"
    assert regenerated["status"] == "initialized"
    assert (root / "manifest.json").read_bytes() != before
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in static} == static


def test_init_rejects_malformed_or_inconsistent_project_manifest(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path)
    manifest = root / "manifest.json"
    valid = json.loads(manifest.read_text())
    malformed = [
        [],
        {**valid, "schemaVersion": 2},
        {**valid, "algorithm": "md5"},
        {**valid, "files": "bad"},
        {**valid, "files": [{"path": "../bad", "size": 1, "sha256": "a" * 64}]},
        {**valid, "files": [{"path": "a", "size": -1, "sha256": "a" * 64}]},
        {**valid, "files": [{"path": "a", "size": 1, "sha256": "not-sha256"}]},
        {**valid, "files": [valid["files"][0], valid["files"][0]]},
        {**valid, "treeSha256": "0" * 64},
    ]
    for document in malformed:
        manifest.write_text(json.dumps(document) + "\n")
        before = manifest.read_bytes(), manifest.stat().st_mtime_ns
        with pytest.raises(ValueError, match="invalid project manifest"):
            init_from_inputs("my-study", root, model, data, None, invocation())
        assert (manifest.read_bytes(), manifest.stat().st_mtime_ns) == before
    manifest.write_text("not json\n")
    with pytest.raises(ValueError, match="invalid project manifest"):
        init_from_inputs("my-study", root, model, data, None, invocation())


@pytest.mark.parametrize("analysis_state_name", ["analysis"])
def test_init_rerun_accepts_user_created_campaign_state(
    tmp_path: Path, analysis_state_name: str,
) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    campaign = root / "campaigns/project-grid"
    campaign.mkdir()
    run_id = "a" * 32
    pq.write_table(pa.table({"runId": [run_id]}), campaign / "plan.parquet")
    runs, archive = campaign / "runs", campaign / "archives" / run_id
    runs.mkdir()
    archive.mkdir(parents=True)
    pq.write_table(pa.table({"runId": [run_id]}), runs / f"{run_id}.parquet")
    marker = runs / f"{run_id}.parquet"
    # Archive files are the outputs the starters declare, named <name><suffix>.
    for name in ("age", "distance", "nbr_vehicle"):
        (archive / f"{name}.csv").write_bytes(b"owned")
    (campaign / "analysis-generation.json").write_text("{}\n")
    analysis_state = campaign / analysis_state_name
    (analysis_state / "staging").mkdir(parents=True)
    generation = analysis_state / "generations" / ("b" * 64)
    generation.mkdir(parents=True)
    pq.write_table(pa.table({"value": [1.0]}), generation / "indicators.parquet")
    technical = campaign / ".eqasim-sa"
    run_locks = technical / "locks" / "runs"
    transactions = technical / "transactions"
    submitit = technical / "slurm" / "submitit"
    run_locks.mkdir(parents=True)
    transactions.mkdir(parents=True)
    submitit.mkdir(parents=True)
    run_lock = run_locks / f"{run_id}.lock"
    run_lock.write_bytes(b"")
    run_lock.chmod(0o600)
    staged = transactions / (".t" + "c" * 8)
    staged.write_bytes(b"staged")
    staged.chmod(0o600)
    (submitit / "scheduler.log").write_text("owned\n")

    protected = {
        path: (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_nlink)
        for path in (
            campaign / "plan.parquet",
            marker,
            generation / "indicators.parquet",
            run_lock,
            staged,
        )
    }
    result = init_from_inputs(
        "project", root, model, data, None, invocation()
    )

    assert result["status"] == "unchanged"
    assert (campaign / "plan.parquet").is_file()
    assert {
        path: (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_nlink)
        for path in protected
    } == protected


def _campaign_after_first_plan(tmp_path: Path, planned: bool = True):
    """An init project whose grid campaign is where an interrupted first
    ``plan`` leaves it: the lock and a transaction leftover, and a plan only
    if ``planned``."""

    _, root, model, data = initialize(tmp_path, "project")
    campaign = root / "campaigns/project-grid"
    technical = campaign / ".eqasim-sa"
    (technical / "locks").mkdir(parents=True)
    (technical / "transactions").mkdir()
    lock = technical / "locks" / "plan.lock"
    lock.write_bytes(b"")
    lock.chmod(0o600)
    staged = technical / "transactions" / ".t01234567"
    staged.write_bytes(b"half a plan")
    staged.chmod(0o600)
    if planned:
        pq.write_table(pa.table({"runId": ["a" * 32]}), campaign / "plan.parquet")
    return root, model, data, campaign


def test_init_accepts_a_campaign_whose_first_plan_was_interrupted(
    tmp_path: Path,
) -> None:
    root, model, data, campaign = _campaign_after_first_plan(tmp_path, planned=False)
    before = sorted(path.relative_to(campaign) for path in campaign.rglob("*"))

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert result["status"] == "unchanged"
    assert sorted(path.relative_to(campaign) for path in campaign.rglob("*")) == before


def test_init_refuses_results_without_a_plan(tmp_path: Path) -> None:
    root, model, data, campaign = _campaign_after_first_plan(tmp_path, planned=False)
    (campaign / "archives").mkdir()

    with pytest.raises(FileExistsError, match="has state without a plan"):
        init_from_inputs("project", root, model, data, None, invocation())

    assert (campaign / "archives").is_dir()


def test_init_accepts_its_own_interrupted_files(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    # publish_bytes links its temporary to the document, then removes it.
    os.link(root / "README.md", root / ".t01234567")
    (root / "configs" / ".t01234567").write_bytes(b"half a starter")
    (root / "configs" / ".b89abcdef").write_bytes(b"a replaced file")

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert (result["status"], result["restored"], result["kept"]) == ("unchanged", [], [])
    assert (root / ".t01234567").stat().st_nlink == 2
    assert (root / "configs" / ".t01234567").read_bytes() == b"half a starter"
    assert (root / "configs" / ".b89abcdef").read_bytes() == b"a replaced file"


def test_init_accepts_a_starter_temporary_linked_to_its_starter(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    os.link(root / "configs" / "01-grid.yml", root / "configs" / ".t01234567")

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert (result["status"], result["kept"]) == ("unchanged", [])
    assert (root / "configs" / ".t01234567").stat().st_nlink == 2


def test_init_refuses_a_temporary_linked_outside_its_folder(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    leftover = root / "configs" / ".t01234567"
    leftover.write_bytes(b"shared")
    os.link(leftover, tmp_path / "outside")

    with pytest.raises(FileExistsError, match=r"configs/\.t01234567$"):
        init_from_inputs("project", root, model, data, None, invocation())

    assert leftover.read_bytes() == b"shared"
    assert leftover.stat().st_nlink == 2


def test_init_accepts_a_failure_log_linked_three_times(tmp_path: Path) -> None:
    root, model, data, campaign = _campaign_after_first_plan(tmp_path)
    (campaign / "logs").mkdir()
    log = campaign / "logs" / f"{'a' * 32}.log"
    log.write_text("failed\n")
    log.chmod(0o600)
    os.link(log, campaign / "logs" / ".b00000001")
    os.link(log, campaign / "logs" / ".b00000002")

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert result["status"] == "unchanged"
    assert log.stat().st_nlink == 3


def test_init_accepts_an_interrupted_slurm_document(tmp_path: Path) -> None:
    root, model, data, campaign = _campaign_after_first_plan(tmp_path)
    folder = campaign / ".eqasim-sa" / "slurm"
    folder.mkdir()
    document = folder / "job.json"
    document.write_bytes(b"{}")
    os.link(document, folder / ".t01234567")

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert result["status"] == "unchanged"
    assert document.stat().st_nlink == 2
    os.link(document, tmp_path / "outside")
    with pytest.raises(FileExistsError, match=r"project-grid: \.eqasim-sa/slurm/(job\.json|\.t01234567)$"):
        init_from_inputs("project", root, model, data, None, invocation())


def _campaign_with_figures(tmp_path: Path):
    """An init project whose grid campaign holds what `plot` leaves behind."""
    _, root, model, data = initialize(tmp_path, "project")
    campaign = root / "campaigns/project-grid"
    campaign.mkdir()
    pq.write_table(pa.table({"runId": ["a" * 32]}), campaign / "plan.parquet")
    figures = campaign / "figures"
    generation = figures / ("b" * 64)
    generation.mkdir(parents=True)
    (generation / "output-summary.png").write_bytes(b"\x89PNG")
    (generation / "grid-response-x.png").write_bytes(b"\x89PNG")
    (generation / "figures.json").write_text("{}\n")
    (figures / ("c" * 64)).mkdir()
    (figures / ".staging-0123456789abcdef0123456789abcdef").mkdir()
    (figures / ".retired-fedcba9876543210fedcba9876543210").mkdir()
    return root, model, data, figures


def test_init_rerun_accepts_figures_written_by_plot(tmp_path: Path) -> None:
    root, model, data, figures = _campaign_with_figures(tmp_path)
    before = {
        path: path.read_bytes() for path in figures.rglob("*") if path.is_file()
    }

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert result["status"] == "unchanged"
    assert {
        path: path.read_bytes() for path in figures.rglob("*") if path.is_file()
    } == before


@pytest.mark.parametrize(
    "foreign",
    [
        "notes.txt",
        "not-a-generation",
        # Uppercase hex is not a generation name. "D" has no lowercase twin in
        # the fixture, so it cannot collide on case-insensitive file systems.
        "D" * 64,
        "b" * 64 + "/notes.txt",
        "b" * 64 + "/nested",
        ".staging-short",
        ".other-0123456789abcdef0123456789abcdef",
        ".DS_Store",
    ],
)
def test_init_rerun_rejects_foreign_content_in_figures(
    tmp_path: Path, foreign: str
) -> None:
    root, model, data, figures = _campaign_with_figures(tmp_path)
    path = figures / foreign
    if "." in Path(foreign).name and not foreign.startswith("."):
        path.write_text("foreign\n")
    else:
        path.mkdir()

    with pytest.raises(FileExistsError, match="foreign content in init campaign project-grid: figures"):
        init_from_inputs("project", root, model, data, None, invocation())


def test_init_rerun_rejects_symlinked_figures(tmp_path: Path) -> None:
    root, model, data, figures = _campaign_with_figures(tmp_path)
    target = tmp_path / "elsewhere.png"
    target.write_bytes(b"\x89PNG")
    make_symlink(figures / ("b" * 64) / "linked.png", target)

    with pytest.raises(FileExistsError, match="foreign content in init campaign project-grid: figures"):
        init_from_inputs("project", root, model, data, None, invocation())


@pytest.mark.parametrize("analysis_state_name", ["analysis"])
def test_init_reports_the_inspected_analysis_state_name(
    tmp_path: Path, analysis_state_name: str,
) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    campaign = root / "campaigns/project-grid"
    campaign.mkdir()
    pq.write_table(
        pa.table({"runId": ["a" * 32]}),
        campaign / "plan.parquet",
    )
    state = campaign / analysis_state_name
    state.mkdir()
    (state / "foreign.txt").write_text("not owned\n")

    with pytest.raises(
        FileExistsError,
        match=rf"init campaign project-grid: {re.escape(analysis_state_name)}",
    ):
        init_from_inputs("project", root, model, data, None, invocation())

    assert (state / "foreign.txt").read_text() == "not owned\n"


def test_init_rejects_unsafe_or_foreign_state_without_publication(tmp_path: Path) -> None:
    model, data = inputs(tmp_path)
    for name in ("", "../bad", "bad/name", "x" * 65, " white"):
        destination = tmp_path / "destination"
        with pytest.raises(ValueError, match="project name"):
            init_from_inputs(name, destination, model, data, None, invocation())
        assert not destination.exists()

    old = tmp_path / "old"
    old.mkdir()
    (old / "nantes.yml").write_text("old")
    with pytest.raises(FileExistsError, match="old starter"):
        init_from_inputs("project", old, model, data, None, invocation())

    linked = data / "linked"
    make_symlink(linked, data / "input.txt")
    root = tmp_path / "project"
    with pytest.raises(ValueError, match="symlink"):
        init_from_inputs("project", root, model, data, None, invocation())
    assert not root.exists()
    external = tmp_path / "external-scratch"
    with pytest.raises(ValueError, match="symlink"):
        init_from_inputs("project", root, model, data, external, invocation())
    assert not root.exists() and not external.exists()


def test_init_rejects_hardlinked_static_files(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    # A separately linked README has matching bytes but is not owned template state.
    saved = tmp_path / "README.md"
    saved.write_bytes((root / "README.md").read_bytes())
    (root / "README.md").unlink()
    os.link(saved, root / "README.md")
    with pytest.raises(FileExistsError, match="README"):
        init_from_inputs("project", root, model, data, None, invocation())


def test_init_scratch_defaults_overrides_and_overlap(tmp_path: Path) -> None:
    model, data = inputs(tmp_path)
    root = tmp_path / "project"
    nested = root / "runtime/scratch"
    init_from_inputs("project", root, model, data, nested, invocation())
    assert nested.is_dir() and not (root / "scratch").exists()
    shutil.rmtree(nested)
    assert init_from_inputs(
        "project", root, model, data, nested, invocation()
    )["status"] == "unchanged"
    assert nested.is_dir()

    other = tmp_path / "other"
    with pytest.raises(ValueError, match="contain"):
        init_from_inputs("other", other, model, data, other, invocation())
    enclosing = tmp_path / "enclosing"
    enclosing.mkdir()
    with pytest.raises(ValueError, match="contain"):
        init_from_inputs(
            "nested", enclosing / "nested", model, data, enclosing, invocation()
        )


def test_init_rejects_model_destination_and_scratch_overlap_without_side_effects(
    tmp_path: Path,
) -> None:
    model, data = inputs(tmp_path)
    nested_destination = model / "project"
    with pytest.raises(ValueError, match="model root"):
        init_from_inputs(
            "project", nested_destination, model, data, None, invocation()
        )
    assert not nested_destination.exists()

    destination = tmp_path / "project"
    nested_scratch = model / "scratch"
    with pytest.raises(ValueError, match="model root"):
        init_from_inputs(
            "project", destination, model, data, nested_scratch, invocation()
        )
    assert not destination.exists() and not nested_scratch.exists()

    containing = tmp_path / "containing"
    containing.mkdir()
    inside_model = containing / "model"
    model.rename(inside_model)
    with pytest.raises(ValueError, match="model root"):
        init_from_inputs(
            "project", containing, inside_model, data, None, invocation()
        )
    assert set(containing.iterdir()) == {inside_model}


def test_init_cli_v4_schema_and_removed_manifest_option(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    captured = []
    expected = {
        "status": "initialized", "initVersion": 4, "projectName": "demo",
        "manifest": "manifest.json", "readme": "README.md", "metaConfigs": {},
        "restored": [], "elapsedSeconds": 1.0, "error": None,
    }

    def capture(*arguments):
        captured.append(arguments)
        return expected

    (tmp_path / "eqasim").mkdir()
    (tmp_path / "eqasim/eqasim-sa.yml").write_text("study: ../demo\ndata_path: ../data\n")
    monkeypatch.chdir(tmp_path / "eqasim")
    monkeypatch.setattr(sys, "argv", ["eqasim-sa", "init"])
    assert dispatch(None, None, init_factory=capture) == 0
    (project, regenerate), = captured
    assert project.name == "demo" and regenerate is False
    assert project.study == tmp_path / "demo"
    assert project.model_root == tmp_path / "eqasim"
    assert project.data_path == tmp_path / "data" and project.scratch is None
    assert json.loads(capsys.readouterr().out) == expected
    assert "--data-manifest" not in parser().format_help()


def test_help_hides_internal_commands_but_they_still_parse() -> None:
    top_help = parser().format_help()
    for command in ("init", "show-config", "plan", "run", "estimate", "check", "analyze", "plot"):
        assert command in top_help
    assert "fake-run" not in top_help
    assert "eqasim-run" not in top_help
    assert "Nantes" not in " ".join(
        parser()._subparsers._group_actions[0].choices["init"].format_help().split()
    )
    arguments = parser().parse_args(
        [
            "fake-run", "--campaign-root", "c", "--campaign", "n", "--config", "x.json",
            "--seed", "1", "--expected-context-hash", "a",
            "--current-context-hash", "a", "--workdir", "w",
        ]
    )
    assert arguments.command == "fake-run"


def test_init_cli_failure_uses_v4_schema(tmp_path: Path, monkeypatch, capsys) -> None:
    def fail(*arguments):
        raise ValueError("invalid init")

    cli_project(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["eqasim-sa", "init"])
    assert dispatch(None, None, init_factory=fail) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "failed"
    assert payload["initVersion"] == 4
    assert payload["projectName"] == "study"
    assert payload["projectFile"] == "eqasim-sa.yml" and payload["next"] is None
    assert payload["error"] == "invalid init"


def test_init_accepts_roots_reached_through_symlinked_ancestors(
    tmp_path: Path,
) -> None:
    # Spec 8.3: user-supplied roots are resolved once (macOS /tmp -> /private/tmp).
    real = tmp_path / "real"
    real.mkdir()
    alias = tmp_path / "alias"
    make_symlink(alias, real, target_is_directory=True)
    model, data = inputs(real)

    result = init_from_inputs(
        "project",
        alias / "project",
        alias / model.relative_to(real),
        alias / data.relative_to(real),
        alias / "scratch",
        invocation(),
    )

    assert result["status"] == "initialized"
    assert (real / "project" / "configs").is_dir()
    assert (real / "scratch").is_dir()


def test_init_rejects_nested_scratch_through_link_below_project(
    tmp_path: Path,
) -> None:
    model, data = inputs(tmp_path)
    root = tmp_path / "project"
    root.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    make_symlink(root / "work", external, target_is_directory=True)

    with pytest.raises(ValueError, match="must not traverse a symlink"):
        init_from_inputs(
            "project", root, model, data, root / "work" / "scratch", invocation()
        )


def test_rendered_grid_starter_is_short_and_loads(tmp_path: Path) -> None:
    model, data = inputs(tmp_path)
    project = tmp_path / "study"
    init_from_inputs("study", project, model, data, None, DEFAULT_INVOCATION)
    text = (project / "configs/01-grid.yml").read_text()
    for absent in (
        "campaign_root", "lockfile", "seed_role", "backend", "invocation", "analysis:",
        "@",
    ):
        assert absent not in text
    # Not counting the synthesis.output files, which follow the eqasim config.
    body = [
        line for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
        and not re.fullmatch(r"  \w+: \{\}", line)
    ]
    assert len(body) <= 31
    loaded = load_meta_config(project / "configs/01-grid.yml")
    assert loaded.campaign_root == (project / "campaigns" / "study-grid").resolve()


def test_custom_invocation_is_written(tmp_path: Path) -> None:
    _, root, model, _ = initialize(tmp_path)
    path = root / "configs/01-grid.yml"
    assert 'invocation: ["python", "-m", "synpp"]' in path.read_text()
    assert tuple(load_meta_config(path).execution.invocation) == invocation()


@pytest.mark.parametrize(
    ("name", "positions", "unique"),
    [
        ("00-calibration.yml", None, None),
        ("01-grid.yml", 4, 4),
        ("02-discrete-oat.yml", 8, 6),
        ("03-sobol.yml", SOBOL_POSITIONS, SOBOL_UNIQUE),
    ],
)
def test_every_rendered_starter_loads_and_plans(
    tmp_path: Path, name: str, positions: int | None, unique: int | None
) -> None:
    from eqasim_sa.adapters.application import plan_from_meta_config

    model, data = inputs(tmp_path)
    project = tmp_path / "study"
    init_from_inputs("study", project, model, data, None, DEFAULT_INVOCATION)
    path = project / "configs" / name
    load_meta_config(path)
    if positions is not None:
        planned = plan_from_meta_config(path)
        assert (planned.design_positions, planned.unique_runs) == (positions, unique)


def test_starters_need_analysis_stage_in_run(tmp_path: Path) -> None:
    model, data = inputs(tmp_path)
    (model / "config.yml").write_text(
        "working_directory: /cache\nrun: [synthesis.output]\nconfig:\n"
        "  processes: 4\n  sampling_rate: 0.001\n  data_path: /data\n  output_path: /output\n"
        "  output_prefix: nantes_\n"
    )
    project = tmp_path / "study"
    init_from_inputs("study", project, model, data, None, DEFAULT_INVOCATION)
    for name in ("00-calibration", "01-grid", "02-discrete-oat", "03-sobol"):
        with pytest.raises(ValueError, match="not in run:"):
            load_meta_config(project / "configs" / f"{name}.yml")


def test_starters_vary_only_sampling_rate(tmp_path: Path) -> None:
    model, data = inputs(tmp_path)
    project = tmp_path / "study"
    init_from_inputs("study", project, model, data, None, DEFAULT_INVOCATION)
    for name in ("00-calibration", "01-grid", "02-discrete-oat", "03-sobol"):
        assert set(load_meta_config(project / "configs" / f"{name}.yml").factors) == {
            "sampling_rate"
        }


def test_template_readme_reports_the_planned_counts(tmp_path: Path) -> None:
    _, root, _, _ = initialize(tmp_path)
    readme = (root / "README.md").read_text()
    assert "Grid target, 4 positions and 4 unique runs" in readme
    assert "adjacent-level discrete OAT target, 8 positions and 6 unique runs" in readme
    assert f"Sobol target, {SOBOL_POSITIONS} positions and {SOBOL_UNIQUE} unique runs" in readme
    assert "analysis.synthesis.population" in readme


def test_starter_paths_are_absolute_when_no_relative_path_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # On Windows, a model, data, or scratch folder on another drive than the
    # project has no relative path from configs/: os.path.relpath raises
    # ValueError. The starters must then carry the absolute Windows path.
    from eqasim_sa.adapters import templates

    def other_drive(path, start=None):  # type: ignore[no-untyped-def]
        raise ValueError("path is on mount 'D:', start on mount 'C:'")

    drives = {"model": "D:\\eqasim-france", "data": "D:\\eqasim-data", "scratch": "E:\\esa"}

    def windows_abspath(path):  # type: ignore[no-untyped-def]
        return drives.get(Path(path).name, "C:\\study\\" + Path(path).name)

    monkeypatch.setattr(templates.os.path, "relpath", other_drive)
    monkeypatch.setattr(templates.os.path, "abspath", windows_abspath)
    rendered = templates.render_project(
        tmp_path / "study",
        "study",
        tmp_path / "model",
        tmp_path / "data",
        tmp_path / "scratch",
        invocation(),
        {},
    )

    starters = {
        name: yaml.safe_load(content.decode())
        for name, content in rendered.items()
        if name.endswith(".yml")
    }
    assert len(starters) == 4
    for document in starters.values():
        assert document["model"]["root"] == "D:\\eqasim-france"
        assert document["execution"]["scratch"] == "E:\\esa"
        assert document["execution"]["machine_options"]["data_path"] == "D:\\eqasim-data"


def test_init_rerun_accepts_a_failed_attempt_left_in_scratch(tmp_path: Path) -> None:
    # A failed run leaves its attempt directory as the eqasim simulator wrote it.
    _, root, model, data = initialize(tmp_path, "project")
    attempt = root / "scratch" / "esa" / "project-grid" / "w0" / ("a" + "0" * 12)
    (attempt / "output").mkdir(parents=True)
    (attempt / "collected").mkdir()
    (attempt / "config.yml").write_text("config: {}\n")
    (attempt / "run.log").write_text("Traceback\n")

    payload = init_from_inputs("project", root, model, data, None, invocation())

    assert payload["status"] == "unchanged", payload
    assert (attempt / "collected").is_dir()


def test_init_rerun_after_a_plan_is_unchanged(tmp_path: Path) -> None:
    from eqasim_sa.adapters.application import plan_from_meta_config

    _, root, model, data = initialize(tmp_path, "project")
    plan_from_meta_config(root / "configs/00-calibration.yml")
    assert (root / "campaigns/project-calibration/plan.parquet").is_file()

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert result["status"] == "unchanged"


def test_init_regenerates_the_manifest_of_a_planned_project(tmp_path: Path) -> None:
    from eqasim_sa.adapters.application import (
        plan_from_meta_config,
        run_from_meta_config,
    )

    _, root, model, data = initialize(tmp_path, "project")
    config = root / "configs/00-calibration.yml"
    plan_from_meta_config(config)
    plan = root / "campaigns/project-calibration/plan.parquet"
    sealed = plan.read_bytes()
    (data / "second.txt").write_text("second\n")

    result = init_from_inputs(
        "project", root, model, data, None, invocation(),
        regenerate_data_manifest=True,
    )

    assert result["status"] == "initialized"
    assert plan.read_bytes() == sealed
    # The sealed plan now names the drift instead of resuming silently.
    with pytest.raises(ValueError, match=r"data manifest changed since plan"):
        run_from_meta_config(config)


def _user_configuration(root: Path) -> Path:
    """Copy the grid starter as the user's own configuration, as the docs say."""

    grid = (root / "configs/01-grid.yml").read_text()
    assert "campaign: project-grid\n" in grid
    mine = root / "configs/04-grid-spy.yml"
    mine.write_text(grid.replace("campaign: project-grid\n", "campaign: project-grid-spy\n", 1))
    return mine


def test_init_rerun_keeps_a_user_configuration_and_its_campaign(tmp_path: Path) -> None:
    from eqasim_sa.adapters.application import plan_from_meta_config

    _, root, model, data = initialize(tmp_path, "project")
    mine = _user_configuration(root)
    plan_from_meta_config(mine)
    campaign = root / "campaigns/project-grid-spy"
    assert (campaign / "plan.parquet").is_file()
    # What a run of it leaves in the shared scratch, and a folder of the user's.
    (root / "scratch/esa/project-grid-spy/w0").mkdir(parents=True)
    (root / "campaigns/old-results").mkdir()
    (root / "campaigns/old-results/notes.txt").write_text("mine\n")
    snapshot = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert (result["status"], result["restored"], result["kept"]) == ("unchanged", [], [])
    assert {path: path.read_bytes() for path in root.rglob("*") if path.is_file()} == snapshot


def test_init_rerun_restores_a_starter_next_to_a_user_configuration(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    mine = _user_configuration(root)
    before = mine.read_bytes()
    (root / "configs/01-grid.yml").unlink()

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert result["restored"] == ["configs/01-grid.yml"]
    assert mine.read_bytes() == before


@pytest.mark.parametrize(
    "kind", ["file", "symlink to folder", "old plan lock"]
)
def test_init_rerun_refuses_a_campaign_entry_that_is_not_a_folder(
    tmp_path: Path, kind: str
) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    entry = root / "campaigns" / "project-grid-spy"
    if kind == "old plan lock":
        entry = root / "campaigns" / ".eqasim-sa-plan-0123456789abcdef.lock"
    if kind != "symlink to folder":
        entry.write_text("notes\n")
    else:
        target = tmp_path / "elsewhere"
        target.mkdir()
        make_symlink(entry, target, target_is_directory=True)

    with pytest.raises(
        FileExistsError, match=rf"^foreign content in init project: campaigns/{re.escape(entry.name)}$"
    ):
        init_from_inputs("project", root, model, data, None, invocation())


def test_init_rerun_accepts_user_analysis_scripts(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    analyses = root / "configs" / "analyses"
    (analyses / "helpers").mkdir(parents=True)
    (analyses / "commute.py").write_text("print('anything')\n")
    (analyses / "helpers" / "geometry.py").write_text("x = 1\n")
    (analyses / "helpers" / "data.csv").write_text("a\n1\n")

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert result["status"] == "unchanged"
    assert (analyses / "commute.py").read_text() == "print('anything')\n"


def test_init_rerun_refuses_links_in_analysis_scripts(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    analyses = root / "configs" / "analyses"
    (analyses / "helpers").mkdir(parents=True)
    target = tmp_path / "elsewhere.py"
    target.write_text("x = 1\n")
    make_symlink(analyses / "helpers" / "linked.py", target)

    with pytest.raises(
        FileExistsError,
        match=r"^foreign content in init project: configs/analyses/helpers/linked\.py$",
    ):
        init_from_inputs("project", root, model, data, None, invocation())


def test_init_rerun_refuses_a_linked_analyses_directory(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    target = tmp_path / "scripts"
    target.mkdir()
    make_symlink(root / "configs" / "analyses", target, target_is_directory=True)

    with pytest.raises(
        FileExistsError, match=r"^foreign content in init project: configs/analyses$"
    ):
        init_from_inputs("project", root, model, data, None, invocation())


@pytest.mark.parametrize(
    ("name", "directory"),
    [
        ("notes", False),
        ("notes", True),
        ("04-grid.yaml", False),
        ("04-grid.yml.bak", False),
        (".04-grid.yml", False),
        (".DS_Store", True),
        ("._04-grid.yml", True),
    ],
)
def test_init_rerun_refuses_what_no_name_can_designate_in_configs(
    tmp_path: Path, name: str, directory: bool
) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    other = root / "configs" / name
    if directory:
        other.mkdir()
    else:
        other.write_text("notes\n")

    with pytest.raises(
        FileExistsError,
        match=(
            rf"^foreign content in init project: configs/{re.escape(name)} "
            r"\(configs/ holds the \.yml configurations and the analyses folder\)$"
        ),
    ):
        init_from_inputs("project", root, model, data, None, invocation())


@pytest.mark.parametrize("kind", ["folder", "symlink", "hard link"])
def test_init_rerun_refuses_a_configuration_that_is_not_a_plain_file(
    tmp_path: Path, kind: str
) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    mine = root / "configs/04-grid-spy.yml"
    elsewhere = tmp_path / "04-grid-spy.yml"
    shutil.copy(root / "configs/01-grid.yml", elsewhere)
    if kind == "folder":
        mine.mkdir()
    elif kind == "symlink":
        make_symlink(mine, elsewhere)
    else:
        os.link(elsewhere, mine)

    with pytest.raises(
        FileExistsError, match=r"^foreign content in init project: configs/04-grid-spy\.yml$"
    ):
        init_from_inputs("project", root, model, data, None, invocation())


OS_METADATA = (".DS_Store", "._01-grid.yml", "Thumbs.db", "desktop.ini", "DESKTOP.INI")


def _study_with_every_folder(tmp_path: Path):
    """An init project whose starter campaign holds everything that `plan`,
    `run`, `analyze` and `plot` write, with a user campaign and analyses.

    Returns the project and the folders a user may open in Finder or Explorer.
    """

    _, root, model, data = initialize(tmp_path, "project")
    campaign = root / "campaigns/project-grid"
    run_id = "a" * 32
    archive = campaign / "archives" / run_id
    archive.mkdir(parents=True)
    pq.write_table(pa.table({"runId": [run_id]}), campaign / "plan.parquet")
    (campaign / "runs").mkdir()
    pq.write_table(pa.table({"runId": [run_id]}), campaign / "runs" / f"{run_id}.parquet")
    for name in ("age", "distance", "nbr_vehicle"):
        (archive / f"{name}.csv").write_bytes(b"owned")
    (campaign / "logs").mkdir()
    (campaign / "logs" / f"{run_id}.log").write_text("failed once\n")
    (campaign / "logs" / f"{run_id}.log").chmod(0o600)
    generation = campaign / "analysis" / "generations" / ("b" * 64)
    generation.mkdir(parents=True)
    (campaign / "analysis" / "staging").mkdir()
    pq.write_table(pa.table({"value": [1.0]}), generation / "indicators.parquet")
    (generation / "governed-report.json").write_text("{}\n")
    (campaign / "analysis-generation.json").write_text("{}\n")
    cache = campaign / "analyses-cache"
    (cache / "commute").mkdir(parents=True)
    (cache / "logs").mkdir()
    (cache / "commute" / ("c" * 64 + ".csv")).write_text("a\n1\n")
    (cache / "logs" / "commute.log").write_text("error\n")
    figures = campaign / "figures" / ("b" * 64)
    figures.mkdir(parents=True)
    (figures / "output-summary.png").write_bytes(b"\x89PNG")
    (figures / "figures.json").write_text("{}\n")
    (root / "configs" / "analyses").mkdir()
    (root / "configs" / "analyses" / "commute.py").write_text("x = 1\n")
    (root / "campaigns" / "project-grid-spy").mkdir()
    slot = root / "scratch" / "esa" / "project-grid" / "w0"
    slot.mkdir(parents=True)
    folders = (
        root,
        root / "configs",
        root / "configs" / "analyses",
        root / "campaigns",
        campaign,
        campaign / "runs",
        campaign / "archives",
        archive,
        campaign / "logs",
        campaign / "analysis",
        campaign / "analysis" / "staging",
        campaign / "analysis" / "generations",
        generation,
        cache,
        cache / "commute",
        cache / "logs",
        campaign / "figures",
        figures,
        root / "scratch",
        root / "scratch" / "esa",
        root / "scratch" / "esa" / "project-grid",
        slot,
    )
    return root, model, data, folders


@pytest.mark.parametrize("name", OS_METADATA)
def test_init_rerun_ignores_os_metadata_files_in_every_study_folder(
    tmp_path: Path, name: str
) -> None:
    """Finder and Explorer write these into a folder the user merely opens."""

    root, model, data, folders = _study_with_every_folder(tmp_path)
    for folder in folders:
        (folder / name).write_bytes(b"\0\0\0\1Bud1")

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert (result["status"], result["restored"], result["kept"]) == ("unchanged", [], [])
    for folder in folders:
        assert (folder / name).read_bytes() == b"\0\0\0\1Bud1"


@pytest.mark.parametrize(
    "relative",
    [
        ".DS_Store",
        "configs/.DS_Store",
        "campaigns/Thumbs.db",
        "campaigns/project-grid/._plan.parquet",
        "campaigns/project-grid/figures/" + "b" * 64 + "/desktop.ini",
        "campaigns/project-grid/archives/" + "a" * 32 + "/.DS_Store",
        "scratch/esa/.DS_Store",
    ],
)
def test_init_rerun_refuses_a_symlink_named_like_os_metadata(
    tmp_path: Path, relative: str
) -> None:
    root, model, data, _ = _study_with_every_folder(tmp_path)
    target = tmp_path / "elsewhere"
    target.write_bytes(b"\0\0\0\1Bud1")
    make_symlink(root / relative, target)

    with pytest.raises(FileExistsError, match="^foreign content in init "):
        init_from_inputs("project", root, model, data, None, invocation())


def test_init_rerun_refuses_a_folder_named_like_os_metadata_in_a_campaign(
    tmp_path: Path,
) -> None:
    root, model, data, _ = _study_with_every_folder(tmp_path)
    (root / "campaigns/project-grid/Thumbs.db").mkdir()

    with pytest.raises(
        FileExistsError, match=r"^foreign content in init campaign project-grid: Thumbs\.db$"
    ):
        init_from_inputs("project", root, model, data, None, invocation())


@pytest.mark.parametrize(
    ("relative", "reported"),
    [
        (".eqasim-sa/.DS_Store", ".eqasim-sa/.DS_Store"),
        (".eqasim-sa/locks/Thumbs.db", ".eqasim-sa/locks/Thumbs.db"),
    ],
)
def test_init_rerun_names_os_metadata_inside_the_technical_folder(
    tmp_path: Path, relative: str, reported: str
) -> None:
    """.eqasim-sa/ stays strict; the message names the file to delete, never
    the whole technical folder."""

    root, model, data, _ = _study_with_every_folder(tmp_path)
    campaign = root / "campaigns/project-grid"
    (campaign / relative).parent.mkdir(parents=True, exist_ok=True)
    (campaign / relative).write_bytes(b"\0\0\0\1Bud1")

    with pytest.raises(
        FileExistsError,
        match=rf"^foreign content in init campaign project-grid: {re.escape(reported)}$",
    ):
        init_from_inputs("project", root, model, data, None, invocation())
    (campaign / relative).unlink()
    result = init_from_inputs("project", root, model, data, None, invocation())
    assert result["status"] == "unchanged"


def test_init_creates_the_study_in_a_folder_holding_only_os_metadata(
    tmp_path: Path,
) -> None:
    model, data = inputs(tmp_path)
    root = tmp_path / "project"
    root.mkdir()
    for name in (".DS_Store", "desktop.ini"):
        (root / name).write_bytes(name.encode())

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert result["status"] == "initialized"
    assert (root / "manifest.json").is_file() and (root / "configs/01-grid.yml").is_file()
    assert (root / ".DS_Store").read_bytes() == b".DS_Store"
    assert (root / "desktop.ini").read_bytes() == b"desktop.ini"
    assert init_from_inputs("project", root, model, data, None, invocation())[
        "status"
    ] == "unchanged"


def test_init_does_not_create_the_study_over_a_user_file(tmp_path: Path) -> None:
    model, data = inputs(tmp_path)
    root = tmp_path / "project"
    root.mkdir()
    (root / ".DS_Store").write_bytes(b"Finder")
    (root / "notes.txt").write_text("mine\n")

    with pytest.raises(FileExistsError, match=r"^foreign content in init project: notes\.txt$"):
        init_from_inputs("project", root, model, data, None, invocation())
    assert sorted(path.name for path in root.iterdir()) == [".DS_Store", "notes.txt"]


def test_init_cli_names_the_edited_starter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    config = root / "configs/01-grid.yml"
    config.write_text(config.read_text().replace("root: ", "root: ../elsewhere/", 1))
    _write_project_file(model, root, data)
    monkeypatch.chdir(model)
    monkeypatch.setattr(sys, "argv", ["eqasim-sa", "init"])

    assert dispatch(None, None, init_factory=init_from_project) == 1

    error = json.loads(capsys.readouterr().out)["error"]
    assert error == "init inputs changed: model.root in configs/01-grid.yml"


def test_generated_readme_names_the_selected_model_config(tmp_path: Path) -> None:
    model, data = inputs(tmp_path)
    shutil.copy(model / "config.yml", model / "config_local_nantes.yml")

    init_from_inputs(
        "project", tmp_path / "project", model, data, None, invocation(),
        Path("config_local_nantes.yml"),
    )

    flat = " ".join((tmp_path / "project/README.md").read_text().split())
    assert "`model.config` is `config_local_nantes.yml`" in flat
    assert "`model.config` is `config.yml`" not in flat


def test_generated_readme_names_the_default_model_config(tmp_path: Path) -> None:
    _, root, _, _ = initialize(tmp_path)

    flat = " ".join((root / "README.md").read_text().split())
    assert "`model.config` is `config.yml`" in flat


def test_generated_readme_ties_machine_values_to_the_init_rerun_rule(
    tmp_path: Path,
) -> None:
    _, root, _, _ = initialize(tmp_path)

    flat = " ".join((root / "README.md").read_text().split())
    assert "refuses any difference (`init inputs changed: <key> in configs/<file>`)" in flat
    assert "edit these values by hand in every starter and update `eqasim-sa.yml` to match" in flat
    assert "a rerun with an `eqasim-sa.yml` that still holds the old values is refused" in flat
    assert "You never need to rerun `init` to keep working" in flat


def test_init_cli_failure_reports_the_elapsed_time(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    import time

    def slow_failure(*arguments):
        time.sleep(0.05)
        raise ValueError("invalid init")

    cli_project(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["eqasim-sa", "init"])
    assert dispatch(None, None, init_factory=slow_failure) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["elapsedSeconds"] >= 0.05


ANALYSES_EDIT = """analyses:
  commute:
    script: analyses/commute.py
    inputs: [trips, activities_spatial, persons]
indicators:
  - tv_distance: {outputs: [age, distance, nbr_vehicle]}
  - value: {output: commute, column: mean_commute_km, where: {group: all}}
"""


def _edit_grid_like_the_analysis_guide(root: Path) -> bytes:
    grid = root / "configs/01-grid.yml"
    text = grid.read_text().replace("workers: 2", "workers: 4")
    grid.write_text(text + ANALYSES_EDIT)
    (root / "configs/analyses").mkdir()
    (root / "configs/analyses/commute.py").write_text("def compute(f, p): ...\n")
    return grid.read_bytes()


def test_init_rerun_keeps_a_starter_edited_beyond_init_values(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    edited = _edit_grid_like_the_analysis_guide(root)

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert result["status"] == "unchanged"
    assert result["kept"] == ["configs/01-grid.yml"]
    assert result["restored"] == []
    assert (root / "configs/01-grid.yml").read_bytes() == edited


def test_init_regenerates_the_manifest_with_kept_starters(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    edited = _edit_grid_like_the_analysis_guide(root)
    before = (root / "manifest.json").read_bytes()
    (data / "second.txt").write_text("second\n")

    result = init_from_inputs(
        "project", root, model, data, None, invocation(),
        regenerate_data_manifest=True,
    )

    assert result["status"] == "initialized"
    assert result["kept"] == ["configs/01-grid.yml"]
    assert (root / "configs/01-grid.yml").read_bytes() == edited
    assert (root / "manifest.json").read_bytes() != before


def test_init_rerun_keeps_an_edited_readme(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    readme = root / "README.md"
    readme.write_text(readme.read_text() + "\nMy notes.\n")

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert result["kept"] == ["README.md"]
    assert readme.read_text().endswith("My notes.\n")


@pytest.mark.parametrize(
    ("old", "new", "key"),
    [
        ("root: ", "root: ../elsewhere/", "model.root"),
        ('config: "config.yml"', 'config: "other.yml"', "model.config"),
        ('data_manifest: "../manifest.json"', 'data_manifest: "x.json"', "model.data_manifest"),
        ("  scratch: ", "  scratch: ../other/", "execution.scratch"),
        ("    data_path: ", "    data_path: ../other/", "execution.machine_options.data_path"),
        ("campaign: project-grid", "campaign: project-grid-v2", "campaign"),
        ("campaign: project-grid", "campaign_root: ../elsewhere\ncampaign: project-grid", "campaign_root"),
        (
            "  invocation: [\"python\", \"-m\", \"synpp\"]",
            "  invocation: [\"python3\", \"-m\", \"synpp\"]",
            "execution.invocation",
        ),
    ],
)
def test_init_rerun_refuses_a_changed_init_value_naming_it(
    tmp_path: Path, old: str, new: str, key: str
) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    grid = root / "configs/01-grid.yml"
    text = grid.read_text()
    assert old in text
    grid.write_text(text.replace(old, new, 1))
    edited = grid.read_bytes()

    with pytest.raises(
        FileExistsError, match=rf"^init inputs changed: {re.escape(key)} in configs/01-grid\.yml$"
    ):
        init_from_inputs("project", root, model, data, None, invocation())
    assert grid.read_bytes() == edited


def test_init_rerun_treats_an_absent_invocation_as_the_default(tmp_path: Path) -> None:
    model, data = inputs(tmp_path)
    root = tmp_path / "project"
    init_from_inputs("project", root, model, data, None, DEFAULT_INVOCATION)
    grid = root / "configs/01-grid.yml"
    text = grid.read_text().replace(
        "  scratch: ",
        f"  invocation: {json.dumps(list(DEFAULT_INVOCATION))}\n  scratch: ",
    )
    grid.write_text(text)

    result = init_from_inputs("project", root, model, data, None, DEFAULT_INVOCATION)

    assert result["kept"] == ["configs/01-grid.yml"]


def test_init_rerun_reports_a_renamed_campaign_before_its_folder(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    grid = root / "configs/01-grid.yml"
    grid.write_text(grid.read_text().replace("campaign: project-grid", "campaign: project-v2"))
    (root / "campaigns/project-v2").mkdir()

    with pytest.raises(
        FileExistsError, match=r"^init inputs changed: campaign in configs/01-grid\.yml$"
    ):
        init_from_inputs("project", root, model, data, None, invocation())


@pytest.mark.parametrize("content", ["campaign: [\n", "- not\n- a mapping\n", "a: 1\na: 2\n"])
def test_init_rerun_refuses_an_unparseable_starter(tmp_path: Path, content: str) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    (root / "configs/01-grid.yml").write_text(content)

    with pytest.raises(FileExistsError, match=r"^init cannot parse configs/01-grid\.yml"):
        init_from_inputs("project", root, model, data, None, invocation())


@pytest.mark.parametrize(
    ("content", "location"),
    [
        (
            "campaign: [\n",
            "ParserError at line 2, column 1: "
            "expected the node content, but found '<stream end>'",
        ),
        (
            "a: 1\n  b: 2\n",
            "ScannerError at line 2, column 4: mapping values are not allowed here",
        ),
        (
            "campaign: [a, b\n",
            "ParserError at line 2, column 1: expected ',' or ']', but got '<stream end>'",
        ),
    ],
)
def test_init_rerun_names_the_line_column_and_cause_of_a_yaml_error(
    tmp_path: Path, content: str, location: str
) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    (root / "configs/01-grid.yml").write_text(content)

    with pytest.raises(FileExistsError) as caught:
        init_from_inputs("project", root, model, data, None, invocation())

    assert str(caught.value) == f"init cannot parse configs/01-grid.yml: {location}"


@pytest.mark.parametrize(
    ("relative", "reported"),
    [
        ("notes.txt", "notes.txt"),
        ("runs/notes.txt", "runs/notes.txt"),
        (".eqasim-sa/notes.txt", ".eqasim-sa/notes.txt"),
    ],
)
def test_init_rerun_names_the_campaign_holding_foreign_content(
    tmp_path: Path, relative: str, reported: str
) -> None:
    root, model, data, _ = _campaign_with_figures(tmp_path)
    path = root / "campaigns/project-grid" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("foreign\n")

    with pytest.raises(FileExistsError) as caught:
        init_from_inputs("project", root, model, data, None, invocation())

    assert str(caught.value) == (
        f"foreign content in init campaign project-grid: {reported}"
    )


@pytest.mark.parametrize("name", ["configs/01-grid.yml", "README.md"])
def test_init_rerun_recreates_a_missing_generated_file(tmp_path: Path, name: str) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    expected = (root / name).read_bytes()
    (root / name).unlink()

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert result["status"] == "unchanged"
    assert result["restored"] == [name]
    assert result["kept"] == []
    assert (root / name).read_bytes() == expected


def test_init_rerun_recreates_every_missing_starter(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    for path in (root / "configs").iterdir():
        path.unlink()

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert result["restored"] == [
        "configs/00-calibration.yml", "configs/01-grid.yml",
        "configs/02-discrete-oat.yml", "configs/03-sobol.yml",
    ]


def test_parser_survives_missing_package_metadata(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    import importlib.metadata

    def missing(name):  # type: ignore[no-untyped-def]
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    built = parser()
    with pytest.raises(SystemExit) as caught:
        built.parse_args(["--version"])
    assert caught.value.code == 0
    assert capsys.readouterr().out == "eqasim-sa unknown\n"


def test_init_rerun_accepts_archives_of_an_output_added_to_a_kept_starter(
    tmp_path: Path,
) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    grid = root / "configs/01-grid.yml"
    grid.write_text(
        grid.read_text().replace(
            "outputs:\n", 'outputs:\n  extra: {file: "{prefix}extra.csv"}\n', 1
        )
    )
    campaign = root / "campaigns/project-grid"
    campaign.mkdir()
    run_id = "a" * 32
    pq.write_table(pa.table({"runId": [run_id]}), campaign / "plan.parquet")
    (campaign / "archives" / run_id).mkdir(parents=True)
    (campaign / "archives" / run_id / "extra.csv").write_text("x\n")

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert result["kept"] == ["configs/01-grid.yml"]


def test_init_rerun_restores_nothing_when_a_starter_is_refused(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    (root / "configs/02-discrete-oat.yml").unlink()
    grid = root / "configs/01-grid.yml"
    grid.write_text(grid.read_text().replace("root: ", "root: ../elsewhere/", 1))

    with pytest.raises(FileExistsError, match="init inputs changed: model.root"):
        init_from_inputs("project", root, model, data, None, invocation())
    assert not (root / "configs/02-discrete-oat.yml").exists()


def test_init_rerun_restores_nothing_when_the_scratch_is_refused(tmp_path: Path) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    (root / "configs/02-discrete-oat.yml").unlink()
    (root / ".gitattributes").unlink()
    (root / "scratch" / "esa" / "project-grid" / "not-a-slot").mkdir(parents=True)

    with pytest.raises(FileExistsError, match="foreign content in init scratch"):
        init_from_inputs("project", root, model, data, None, invocation())
    assert not (root / "configs/02-discrete-oat.yml").exists()
    assert not (root / ".gitattributes").exists()


@pytest.mark.parametrize(
    "outputs",
    ['outputs: [persons]\n', 'outputs:\n  "bad name": {file: "x.csv"}\n', 'outputs:\n  odd: {file: "../x.csv"}\n'],
)
def test_init_rerun_tolerates_unusual_outputs_in_a_kept_starter(
    tmp_path: Path, outputs: str
) -> None:
    # Validating outputs is plan's job; init only derives archive names.
    _, root, model, data = initialize(tmp_path, "project")
    grid = root / "configs/01-grid.yml"
    text = grid.read_text()
    start, end = text.index("outputs:\n"), text.index("# ---")
    grid.write_text(text[:start] + outputs + text[end:])

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert result["kept"] == ["configs/01-grid.yml"]


CSV_TABLES = ["persons", "households", "activities", "trips", "vehicle_types", "vehicles"]
SPATIAL_TABLES = [
    "activities_spatial", "homes_spatial", "commutes_spatial", "trips_spatial",
]
ANALYSIS_OUTPUTS = ["age", "distance", "nbr_vehicle"]
STARTERS = ("00-calibration", "01-grid", "02-discrete-oat", "03-sobol")


def _write_eqasim_config(model: Path, extra: str) -> None:
    (model / "config.yml").write_text(
        "working_directory: /cache\nrun: [synthesis.output, analysis.synthesis.population]\n"
        "config:\n  processes: 4\n  sampling_rate: 0.001\n  data_path: /data\n"
        "  output_path: /output\n  output_prefix: nantes_\n" + extra
    )


@pytest.mark.parametrize(
    ("extra", "expected", "spatial_suffix"),
    [
        ("", CSV_TABLES + SPATIAL_TABLES, ".gpkg"),
        ("  output_formats: [csv, gpkg]\n", CSV_TABLES + SPATIAL_TABLES, ".gpkg"),
        (
            "  output_formats: [csv, parquet, geoparquet]\n",
            CSV_TABLES + [f"{name}_parquet" for name in CSV_TABLES] + SPATIAL_TABLES,
            ".geoparquet",
        ),
        ("  output_formats: [parquet]\n", [f"{name}_parquet" for name in CSV_TABLES], None),
        (
            "  mode_choice: true\n",
            CSV_TABLES + SPATIAL_TABLES + ["legs", "pt_legs"],
            ".gpkg",
        ),
    ],
    ids=["absent", "csv-gpkg", "csv-parquet-geoparquet", "parquet", "mode-choice"],
)
def test_starters_declare_every_output_synthesis_output_writes(
    tmp_path: Path, extra: str, expected: list[str], spatial_suffix: str | None
) -> None:
    model, data = inputs(tmp_path)
    _write_eqasim_config(model, extra)
    project = tmp_path / "study"
    init_from_inputs("study", project, model, data, None, DEFAULT_INVOCATION)
    for name in STARTERS:
        path = project / "configs" / f"{name}.yml"
        outputs = yaml.safe_load(path.read_text())["outputs"]
        assert list(outputs) == expected + ANALYSIS_OUTPUTS
        assert all(outputs[output] == {} for output in expected)
        loaded = load_meta_config(path)
        assert list(loaded.outputs) == expected + ANALYSIS_OUTPUTS
        if spatial_suffix is not None:
            assert loaded.outputs["activities_spatial"].file == (
                "{prefix}activities" + spatial_suffix
            )


def test_starter_outputs_block_is_commented_and_stable(tmp_path: Path) -> None:
    _, root, _, _ = initialize(tmp_path)
    text = (root / "configs/01-grid.yml").read_text()
    start = text.index("# Every file")
    end = text.index("  age:\n")
    assert text[start:end] == (
        "# Every file eqasim's synthesis.output stage writes with output_formats\n"
        "# [csv, gpkg] (eqasim's default) and mode_choice false in your eqasim\n"
        "# configuration. Remove the ones you do not need to save disk space\n"
        "# (spatial files are large at high sampling rates).\n"
        "outputs:\n"
        "  persons: {}\n"
        "  households: {}\n"
        "  activities: {}\n"
        "  trips: {}\n"
        "  vehicle_types: {}\n"
        "  vehicles: {}\n"
        "  activities_spatial: {}\n"
        "  homes_spatial: {}\n"
        "  commutes_spatial: {}\n"
        "  trips_spatial: {}\n"
        "  # Analysis tables the default indicators read\n"
        "  # (written by analysis.synthesis.population).\n"
    )


def test_starter_outputs_comment_names_explicit_formats_and_mode_choice(
    tmp_path: Path,
) -> None:
    model, data = inputs(tmp_path)
    _write_eqasim_config(
        model, "  output_formats: [csv, parquet]\n  mode_choice: true\n"
    )
    project = tmp_path / "study"
    init_from_inputs("study", project, model, data, None, DEFAULT_INVOCATION)
    text = " ".join((project / "configs/01-grid.yml").read_text().replace("#", "").split())
    assert (
        "Every file eqasim's synthesis.output stage writes with output_formats "
        "[csv, parquet] and mode_choice true in your eqasim configuration."
    ) in text


def test_init_rerun_keeps_starters_whose_outputs_follow_an_older_eqasim_config(
    tmp_path: Path,
) -> None:
    _, root, model, data = initialize(tmp_path, "project")
    before = {
        path.name: path.read_bytes() for path in (root / "configs").glob("*.yml")
    }
    config = model / "config.yml"
    config.write_text(config.read_text() + "  output_formats: [csv, parquet, gpkg]\n")

    result = init_from_inputs("project", root, model, data, None, invocation())

    assert result["status"] == "unchanged"
    assert result["kept"] == [f"configs/{name}.yml" for name in STARTERS]
    assert result["restored"] == []
    assert {
        path.name: path.read_bytes() for path in (root / "configs").glob("*.yml")
    } == before


def test_init_cli_creates_and_resumes_the_study_of_the_project_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    model, data = inputs(tmp_path)
    study = tmp_path / "my-study"
    project_file = _write_project_file(model, study, data)
    monkeypatch.chdir(model)

    status, payload = _init_cli(monkeypatch, capsys, "init")

    assert status == 0, payload
    assert payload["status"] == "initialized"
    assert payload["projectName"] == "my-study"
    grid = yaml.safe_load((study / "configs/01-grid.yml").read_text())
    assert grid["campaign"] == "my-study-grid"
    assert grid["model"]["root"] == os.path.join("..", "..", "model")
    assert grid["model"]["config"] == "config.yml"
    assert grid["execution"]["machine_options"]["data_path"] == os.path.join("..", "..", "data")
    assert grid["execution"]["scratch"] == os.path.join("..", "scratch")
    assert grid["execution"]["invocation"] == list(invocation())
    assert (study / "scratch").is_dir() and (study / "manifest.json").is_file()
    snapshot = {
        path: path.read_bytes() for path in study.rglob("*") if path.is_file()
    }

    # Rerun: nothing to do.
    status, payload = _init_cli(monkeypatch, capsys, "init")
    assert (status, payload["status"], payload["restored"]) == (0, "unchanged", [])
    assert {path: path.read_bytes() for path in study.rglob("*") if path.is_file()} == snapshot

    # Rerun: a deleted generated file is restored, an edited one is kept.
    (study / "README.md").unlink()
    edited = study / "configs/02-discrete-oat.yml"
    edited.write_text(edited.read_text() + "# mine\n")
    status, payload = _init_cli(monkeypatch, capsys, "init")
    assert (status, payload["status"]) == (0, "unchanged")
    assert payload["restored"] == ["README.md"]
    assert payload["kept"] == ["configs/02-discrete-oat.yml"]

    # Rerun: a project file value the starters record differently is refused.
    other_data = tmp_path / "other-data"
    shutil.copytree(data, other_data)
    _write_project_file(model, study, other_data)
    status, payload = _init_cli(monkeypatch, capsys, "init")
    assert status == 1
    assert payload["error"] == (
        "init inputs changed: execution.machine_options.data_path in "
        "configs/00-calibration.yml"
    )
    assert payload["projectName"] == "my-study"

    # Back to the recorded values: the manifest can be regenerated.
    _write_project_file(model, study, data)
    (data / "input.txt").write_text("second\n")
    status, payload = _init_cli(monkeypatch, capsys, "init", "--regenerate-data-manifest")
    assert (status, payload["status"]) == (0, "initialized")
    assert project_file.is_file()


def test_init_cli_reads_model_config_scratch_and_absolute_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    model, data = inputs(tmp_path)
    shutil.copy(model / "config.yml", model / "config_local.yml")
    study = tmp_path / "studies" / "nantes-sa"
    study.parent.mkdir()
    scratch = tmp_path / "fast-disk" / "scratch"
    _write_project_file(
        model, study, data,
        f"model_config: config_local.yml\nscratch: {json.dumps(str(scratch))}\n",
        relative=False,
    )
    monkeypatch.chdir(model)

    status, payload = _init_cli(monkeypatch, capsys, "init")

    assert status == 0, payload
    assert payload["projectName"] == "nantes-sa"
    grid = yaml.safe_load((study / "configs/01-grid.yml").read_text())
    assert grid["model"]["config"] == "config_local.yml"
    # Written absolute in the project file: recorded absolute in the starters.
    assert grid["execution"]["scratch"] == str(scratch.resolve())
    assert grid["execution"]["machine_options"]["data_path"] == str(data.resolve())
    # The model root is not a key of the project file: relative as before.
    assert grid["model"]["root"] == os.path.relpath(model, study / "configs")
    assert scratch.is_dir() and not (study / "scratch").exists()
    assert "`model.config` is `config_local.yml`" in " ".join(
        (study / "README.md").read_text().split()
    )

    status, payload = _init_cli(monkeypatch, capsys, "init")
    assert (status, payload["status"], payload["kept"]) == (0, "unchanged", [])


def test_init_cli_refuses_a_path_written_relative_after_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    model, data = inputs(tmp_path)
    study = tmp_path / "study"
    _write_project_file(model, study, data, relative=False)
    monkeypatch.chdir(model)
    assert _init_cli(monkeypatch, capsys, "init")[0] == 0

    # Same folders, now written relative: the starters record them otherwise.
    _write_project_file(model, study, data)
    status, payload = _init_cli(monkeypatch, capsys, "init")

    assert status == 1
    assert payload["error"] == (
        "init inputs changed: execution.machine_options.data_path in "
        "configs/00-calibration.yml"
    )


def test_starter_paths_on_another_drive_stay_absolute(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Windows: os.path.relpath raises ValueError across drives; a path written
    # relative in the project file is then recorded absolute, and one written
    # absolute never reaches relpath.
    from eqasim_sa.adapters import templates

    calls = []

    def other_drive(path, start=None):  # type: ignore[no-untyped-def]
        calls.append(Path(path).name)
        raise ValueError("path is on mount 'D:', start on mount 'C:'")

    monkeypatch.setattr(templates.os.path, "relpath", other_drive)
    rendered = templates.render_project(
        tmp_path / "study", "study", tmp_path / "model", tmp_path / "data",
        tmp_path / "scratch", invocation(), {}, data_absolute=True,
    )

    grid = yaml.safe_load(rendered["01-grid.yml"].decode())
    assert grid["execution"]["machine_options"]["data_path"] == str(tmp_path / "data")
    assert grid["execution"]["scratch"] == str(tmp_path / "scratch")
    assert "data" not in calls and "scratch" in calls


def test_init_cli_names_a_missing_model_config_and_the_project_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    model, data = inputs(tmp_path)
    _write_project_file(model, tmp_path / "study", data, "model_config: absent.yml\n")
    monkeypatch.chdir(model)

    status, payload = _init_cli(monkeypatch, capsys, "init")

    assert status == 1
    resolved = str(model.resolve() / "absent.yml")
    # init redacts POSIX absolute paths; a Windows path is shown as is.
    shown = "<path>" if resolved.startswith("/") else resolved
    assert payload["error"] == (
        f"key 'model_config' in project file eqasim-sa.yml: 'absent.yml' is "
        f"{shown}, which does not exist"
    )
    assert not (tmp_path / "study").exists()


def test_init_cli_names_the_config_option_file_for_a_missing_model_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    model, data = inputs(tmp_path)
    project_file = _write_project_file(
        model, tmp_path / "study", data, "model_config: absent.yml\n"
    )
    project_file.rename(model / "nantes.yml")
    monkeypatch.chdir(tmp_path)
    given = os.path.join("model", "nantes.yml")

    status, payload = _init_cli(monkeypatch, capsys, "--config", given, "init")

    assert status == 1
    assert payload["error"].startswith(
        f"key 'model_config' in project file {given}: 'absent.yml' is "
    )


@pytest.mark.parametrize("kind", ["folder", "symlink"])
def test_init_names_a_model_config_that_is_not_a_plain_file(
    tmp_path: Path, kind: str
) -> None:
    model, data = inputs(tmp_path)
    selected = model / "local.yml"
    if kind == "folder":
        selected.mkdir()
        problem = "is not a regular file"
    else:
        make_symlink(selected, model / "config.yml")
        problem = "is a symlink (name the file itself)"

    with pytest.raises(ValueError) as caught:
        init_from_inputs(
            "study", tmp_path / "study", model, data, None, invocation(),
            Path("local.yml"),
        )

    assert str(caught.value) == (
        f"key 'model_config' in project file eqasim-sa.yml: 'local.yml' is "
        f"{model.resolve() / 'local.yml'}, which {problem}"
    )


def test_init_cli_config_option_reads_another_project_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    model, data = inputs(tmp_path)
    project_file = _write_project_file(model, tmp_path / "study", data)
    project_file.rename(model / "nantes.yml")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    status, payload = _init_cli(
        monkeypatch, capsys, "--config", os.path.join("..", "model", "nantes.yml"), "init"
    )

    assert status == 0, payload
    assert (tmp_path / "study/configs/01-grid.yml").is_file()
    assert not (elsewhere / "study").exists()


def test_init_cli_refuses_a_study_inside_the_eqasim_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    model, data = inputs(tmp_path)
    _write_project_file(model, model / "study", data)
    monkeypatch.chdir(model)

    status, payload = _init_cli(monkeypatch, capsys, "init")

    assert status == 1
    assert "must not overlap the model root" in payload["error"]
    assert not (model / "study").exists()


def test_init_cli_names_a_missing_data_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    model, _ = inputs(tmp_path)
    _write_project_file(model, tmp_path / "study", tmp_path / "absent")
    monkeypatch.chdir(model)

    status, payload = _init_cli(monkeypatch, capsys, "init")

    assert status == 1
    assert "data_path does not exist" in payload["error"]
