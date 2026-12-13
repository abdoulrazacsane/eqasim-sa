import json
import math
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pyarrow.parquet as pq
import pytest

from eqasim_sa.adapters import estimate as estimate_service
from eqasim_sa.adapters.method_config.common import MethodConfig
from eqasim_sa.adapters.method_config.discrete_oat import DiscreteOATExperiment
from eqasim_sa.adapters.method_config.grid import GridExperiment
from eqasim_sa.adapters.method_config.sobol import SobolExperiment
from eqasim_sa.core.ledger import RunRecord
from eqasim_sa.core.methods.discrete_oat import DiscreteOATOptions
from eqasim_sa.core.methods.grid import GridOptions
from eqasim_sa.core.methods.sobol import SobolOptions
from eqasim_sa.core.plan import (
    GridDesign,
    DiscreteOATDesign,
    SobolDesign,
    build_plan,
    estimate_plan,
    load_run_specs,
)
from eqasim_sa.core.run import compute_run_id
from tests.provenance_helpers import context_hash, write_verified_run
from tests.conftest import make_symlink
from tests.conftest import cli_project


def test_estimate_plan_uses_unique_runs_and_observed_arithmetic_means() -> None:
    payload = estimate_plan(
        design_positions=3,
        run_ids=("run-a", "run-a", "run-b"),
        plan_bytes=100,
        observations=((2.0, 10, 40), (4.0, 20, 60)),
        workers=3,
        method="grid",
        formula_inputs={"R": 1, "L": {"rate": 3}},
    )

    assert payload == {
        "status": "estimated",
        "estimateVersion": 2,
        "method": "grid",
        "formula": "R*prod(L)",
        "formulaInputs": {"R": 1, "L": {"rate": 3}},
        "designPositions": 3,
        "runs": 2,
        "calibrationRuns": 2,
        "meanDurationSeconds": 3.0,
        "meanDurableBytesPerRun": 15.0,
        "estimatedComputeHours": 2 * 3.0 / 3600,
        "estimatedDiskBytes": 130,
        "workers": 3,
        "observedScratchBytesPerWorker": 60,
        "estimatedScratchBytes": 180,
        "error": None,
    }


GRID_ONE = {"R": 1, "L": {"rate": 1}}


def test_estimate_plan_exposes_and_validates_grid_formula() -> None:
    inputs = {"R": 2, "L": {"rate": 3, "mode": 2}}
    payload = estimate_plan(12, ("a", "b"), 7, ((1.0, 3, 5),), 1, "grid", inputs)

    assert payload["formula"] == "R*prod(L)"
    assert payload["formulaInputs"] == inputs
    with pytest.raises(ValueError, match="designPositions"):
        estimate_plan(11, ("a",), 7, ((1.0, 3, 5),), 1, "grid", inputs)
    invalid_inputs = (
        None,
        {"R": 2},
        {"R": 0, "L": {"rate": 3}},
        {"R": 2, "L": {}},
        {"R": 2, "L": {"rate": 0}},
        {"R": 2, "L": {"rate": True}},
    )
    for invalid in invalid_inputs:
        with pytest.raises(ValueError, match="Grid formula inputs"):
            estimate_plan(6, ("a",), 7, ((1.0, 3, 5),), 1, "grid", invalid)


def test_application_estimate_passes_grid_formula_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from eqasim_sa.adapters import application

    target = campaign(tmp_path / "target")
    monkeypatch.setattr(estimate_service, "load_meta_config", lambda path: target)

    payload = application.estimate_from_meta_config(Path("target.yml"), ())

    assert payload["method"] == "grid"
    assert payload["formula"] == "R*prod(L)"
    assert payload["formulaInputs"] == {"R": 1, "L": {"rate": 2}}
    assert payload["designPositions"] == 2


def test_estimate_plan_rounds_fractional_disk_bytes_up() -> None:
    payload = estimate_plan(
        2, ("a", "b"), 10, ((1.0, 1, 3), (1.0, 2, 4)), 2, "grid", {"R": 2, "L": {"rate": 1}}
    )

    assert payload["meanDurableBytesPerRun"] == 1.5
    assert payload["estimatedDiskBytes"] == 13
    assert type(payload["estimatedDiskBytes"]) is int


@pytest.mark.parametrize(
    "observation",
    [(-1.0, 1, 1), (math.nan, 1, 1), (math.inf, 1, 1), (1.0, -1, 1), (1.0, 1, -1)],
)
def test_estimate_plan_rejects_invalid_observations(
    observation: tuple[float, int, int],
) -> None:
    with pytest.raises(ValueError, match="observation"):
        estimate_plan(1, ("run",), 1, (observation,), 1, "grid", GRID_ONE)


def test_estimate_plan_requires_the_method_and_its_formula_inputs() -> None:
    with pytest.raises(TypeError):
        estimate_plan(1, ("run",), 1, ((1.0, 2, 3),), 1)  # type: ignore[call-arg]


def test_estimate_plan_requires_calibration() -> None:
    with pytest.raises(ValueError, match="^no completed calibration run yet$"):
        estimate_plan(1, ("run",), 1, (), 1, "grid", GRID_ONE)


@pytest.mark.parametrize(
    ("calibrations", "message"),
    [
        ((), "no completed calibration run yet: run campaign demo first"),
        (
            ("cal-a",),
            "no completed calibration run yet: run the calibration campaign cal-a first",
        ),
        (
            ("cal-a", "cal-b"),
            "no completed calibration run yet: "
            "run one of the calibration campaigns cal-a, cal-b first",
        ),
    ],
)
def test_estimate_without_completed_run_says_which_campaign_to_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    calibrations: tuple[str, ...],
    message: str,
) -> None:
    from eqasim_sa.adapters.application import estimate_from_meta_config

    metas = {Path("target.yml"): campaign(tmp_path / "target", completed=False)}
    for name in calibrations:
        metas[Path(f"{name}.yml")] = campaign(
            tmp_path / name, completed=False, name=name
        )
    monkeypatch.setattr(
        "eqasim_sa.adapters.estimate.load_meta_config", metas.__getitem__
    )

    with pytest.raises(ValueError) as caught:
        estimate_from_meta_config(
            Path("target.yml"), tuple(Path(f"{name}.yml") for name in calibrations)
        )

    assert str(caught.value) == message


def test_estimate_plan_exposes_and_validates_sobol_formula() -> None:
    payload = estimate_plan(
        12, ("a", "a", "b"), 7, ((1.0, 3, 5),), 1, "sobol", {"D": 2, "N": 2}
    )

    assert payload["formula"] == "N(2D+2)"
    assert payload["formulaInputs"] == {"D": 2, "N": 2}
    assert payload["runs"] == 2
    with pytest.raises(ValueError, match="designPositions"):
        estimate_plan(11, ("a",), 7, ((1.0, 3, 5),), 1, "sobol", {"D": 2, "N": 2})


def test_estimate_plan_exposes_discrete_oat_formula_and_counts_unique_runs() -> None:
    payload = estimate_plan(
        24, ("a", "a", "b"), 7, ((1.0, 3, 5),), 1, "discrete_oat", {"D": 2, "T": 4, "R": 2}
    )
    assert payload["formula"] == "T(D+1)R"
    assert payload["formulaInputs"] == {"D": 2, "T": 4, "R": 2}
    assert payload["designPositions"] == 24 and payload["runs"] == 2
    with pytest.raises(ValueError, match="designPositions"):
        estimate_plan(23, ("a",), 7, ((1.0, 3, 5),), 1, "discrete_oat", {"D": 2, "T": 4, "R": 2})


def test_application_estimate_passes_discrete_oat_formula_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from eqasim_sa.adapters import application

    target = campaign(tmp_path / "target", discrete_oat=True)
    monkeypatch.setattr(estimate_service, "load_meta_config", lambda path: target)
    seen = {}
    original = estimate_service.estimate_plan

    def capture(*args, **kwargs):  # type: ignore[no-untyped-def]
        seen.update(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(estimate_service, "estimate_plan", capture)
    payload = application.estimate_from_meta_config(Path("target.yml"), ())

    assert payload["method"] == "discrete_oat"
    assert payload["formula"] == "T(D+1)R"
    assert payload["formulaInputs"] == {"D": 1, "T": 2, "R": 1}


def test_application_estimate_passes_sobol_formula_inputs_and_unique_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from eqasim_sa.adapters import application

    root = tmp_path / "target"
    descriptor = {
        "eqasimSourceSha256": "a",
        "dataManifestSha256": "b",
        "lockfileSha256": "c",
        "eqasimSaVersion": "0.1.0",
    }
    sealed_context_hash = context_hash(descriptor)
    design = SobolDesign(
        {"config": {"rate": 0}},
        {"rate": [0, 1]},
        (7, 8),
        sealed_context_hash,
        descriptor,
        root,
        base_sample_size=8,
        design_seed=7,
    )
    built = build_plan(design)
    spec = load_run_specs(root / "plan.parquet", design, "demo")[0]
    run_id = compute_run_id(spec.resolved_config, spec.seed)
    marker = write_verified_run(
        root,
        RunRecord(
            run_id,
            "demo",
            spec.seed,
            sealed_context_hash,
            "node",
            2.0,
            spec.parameters,
        ),
    )
    target = SimpleNamespace(
        campaign="demo",
        campaign_root=root,
        model_document=design.base_config,
        factors=design.factors,
        seeds=design.seeds,
        context_hash=design.context_hash,
        context_descriptor=descriptor,
        marker=marker,
        execution=SimpleNamespace(workers=3),
        calibration_meta_configs=(),
        outputs={},
        method="sobol",
        method_config=MethodConfig(SobolExperiment(8, 7), SobolOptions(999, 0.95)),
    )
    monkeypatch.setattr(estimate_service, "load_meta_config", lambda path: target)

    payload = application.estimate_from_meta_config(Path("target.yml"), ())

    assert built.design_positions == 48
    assert payload["formula"] == "N(2D+2)"
    assert payload["formulaInputs"] == {"D": 2, "N": 8}
    assert payload["designPositions"] == 48
    assert payload["runs"] == built.unique_runs


def campaign(
    root: Path,
    duration: float = 2.5,
    discrete_oat: bool = False,
    completed: bool = True,
    name: str = "demo",
) -> SimpleNamespace:
    descriptor = {
        "eqasimSourceSha256": "a",
        "dataManifestSha256": "b",
        "lockfileSha256": "c",
        "eqasimSaVersion": "0.1.0",
    }
    sealed_context_hash = context_hash(descriptor)
    common = (
        {"config": {"rate": 0}},
        {"rate": [0, 1] if discrete_oat else [1, 1]},
        (7,),
        sealed_context_hash,
        descriptor,
        root,
    )
    design = (
        DiscreteOATDesign(*common, trajectories=2, design_seed=7)
        if discrete_oat
        else GridDesign(*common)
    )
    build_plan(design)
    spec = load_run_specs(root / "plan.parquet", design, "demo")[0]
    run_id = compute_run_id(spec.resolved_config, spec.seed)
    marker = (
        write_verified_run(
            root,
            RunRecord(
                run_id,
                "demo",
                7,
                sealed_context_hash,
                "node",
                duration,
                spec.parameters,
                100,
            ),
        )
        if completed
        else None
    )
    return SimpleNamespace(
        campaign=name,
        campaign_root=root,
        model_document=design.base_config,
        factors=design.factors,
        seeds=design.seeds,
        context_hash=design.context_hash,
        context_descriptor=descriptor,
        marker=marker,
        execution=SimpleNamespace(workers=3),
        calibration_meta_configs=(),
        outputs={},
        method=design.method,
        method_config=(
            MethodConfig(DiscreteOATExperiment(2, 7), DiscreteOATOptions())
            if discrete_oat
            else MethodConfig(GridExperiment(), GridOptions())
        ),
    )


def test_application_estimate_collects_complete_runs_once_and_is_read_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from eqasim_sa.adapters.application import estimate_from_meta_config

    target, calibration = (
        campaign(tmp_path / "target"),
        campaign(tmp_path / "calibration", 7.5),
    )
    metas = {
        Path("target.yml"): target,
        Path("calibration.yml"): calibration,
        Path("same.yml"): calibration,
    }
    monkeypatch.setattr(
        "eqasim_sa.adapters.estimate.load_meta_config", metas.__getitem__
    )
    before = {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for root in (target.campaign_root, calibration.campaign_root)
        for path in root.rglob("*")
        if path.is_file()
    }

    payload = estimate_from_meta_config(
        Path("target.yml"), (Path("calibration.yml"), Path("same.yml"))
    )

    expected_bytes = (
        sum(
            path.stat().st_size
            for path in (
                target.marker,
                next((target.campaign_root / "archives").rglob("output.csv")),
                calibration.marker,
                next((calibration.campaign_root / "archives").rglob("output.csv")),
            )
        )
        / 2
    )
    assert payload["designPositions"] == 2 and payload["runs"] == 1
    assert payload["calibrationRuns"] == 2 and payload["meanDurationSeconds"] == 5.0
    assert payload["meanDurableBytesPerRun"] == expected_bytes
    assert {
        path: (path.read_bytes(), path.stat().st_mtime_ns) for path in before
    } == before


def test_application_estimate_finishes_an_interrupted_plan_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from eqasim_sa.adapters.application import estimate_from_meta_config

    meta = campaign(tmp_path / "campaign")
    monkeypatch.setattr(
        "eqasim_sa.adapters.estimate.load_meta_config", lambda path: meta
    )
    second_name = meta.campaign_root / ".eqasim-sa" / "transactions" / ".taaaaaaaa"
    os.link(meta.campaign_root / "plan.parquet", second_name)

    assert estimate_from_meta_config(Path("meta.yml"), ())["calibrationRuns"] == 1
    assert not second_name.exists()


@pytest.mark.parametrize(
    "damage", ["missing", "empty", "directory", "foreign", "symlink", "truncated"]
)
def test_application_estimate_rejects_unsafe_archive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    from eqasim_sa.adapters.application import estimate_from_meta_config

    meta = campaign(tmp_path / "campaign")
    archive = next((meta.campaign_root / "archives").iterdir())
    parquet = archive / "output.csv"
    if damage == "missing":
        __import__("shutil").rmtree(archive)
    elif damage == "empty":
        parquet.unlink()
    elif damage == "directory":
        (archive / "nested").mkdir()
    elif damage == "foreign":
        (archive / "notes.txt").write_text("x")
    elif damage == "truncated":
        parquet.write_bytes(b"val")
    else:
        parquet.unlink()
        make_symlink(parquet, meta.marker)
    monkeypatch.setattr(
        "eqasim_sa.adapters.estimate.load_meta_config", lambda path: meta
    )
    with pytest.raises(ValueError, match="archive"):
        estimate_from_meta_config(Path("meta.yml"), ())


def test_application_estimate_rejects_archive_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from eqasim_sa.adapters.application import estimate_from_meta_config

    meta = campaign(tmp_path / "campaign")
    monkeypatch.setattr(
        "eqasim_sa.adapters.estimate.load_meta_config", lambda path: meta
    )
    from eqasim_sa.core import campaign_snapshot

    original = campaign_snapshot.completion_state
    mutated = False

    def mutate_after_verification(campaign_root, record):  # type: ignore[no-untyped-def]
        nonlocal mutated
        result = original(campaign_root, record)
        if result is not None and not mutated:
            mutated = True
            (result.archive / "added.csv").write_bytes(b"value\n2\n")
        return result

    monkeypatch.setattr(
        campaign_snapshot, "completion_state", mutate_after_verification
    )
    with pytest.raises(RuntimeError, match="mutated"):
        estimate_from_meta_config(Path("meta.yml"), ())
    assert mutated


def test_application_estimate_rejects_target_plan_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from eqasim_sa.adapters.application import estimate_from_meta_config

    meta = campaign(tmp_path / "campaign")
    monkeypatch.setattr(
        "eqasim_sa.adapters.estimate.load_meta_config", lambda path: meta
    )
    original = pq.ParquetFile
    plan_reads = 0

    def replace_after_validation(path: Path):  # type: ignore[no-untyped-def]
        # The swap lands after inspect_plan captured the plan's stable identity
        # and before the parquet is opened: replacing a file that is already
        # open is refused on Windows, so swapping after the open would make the
        # test's own mutation fail there instead of exercising the check.
        nonlocal plan_reads
        if isinstance(path, (str, Path)) and Path(path).name == "plan.parquet":
            plan_reads += 1
            if plan_reads == 1:
                replacement = Path(path).with_suffix(".replacement")
                replacement.write_bytes(Path(path).read_bytes())
                replacement.replace(path)
        return original(path)

    monkeypatch.setattr(
        "eqasim_sa.core.campaign_snapshot.pq.ParquetFile", replace_after_validation
    )
    with pytest.raises(RuntimeError, match="plan mutated"):
        estimate_from_meta_config(Path("meta.yml"), ())


def test_estimate_cli_serializes_exact_success_and_failure_schema(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from eqasim_sa.cli import dispatch

    expected = estimate_plan(1, ("run",), 1, ((1.0, 2, 3),), 1, "grid", GRID_ONE)
    cli_project(tmp_path, monkeypatch, "target", "calibration")
    monkeypatch.setattr(
        sys,
        "argv",
        ["eqasim-sa", "estimate", "target", "--calibration", "calibration"],
    )
    assert dispatch(None, None, estimate_factory=lambda target, sources: expected) == 0
    first = capsys.readouterr().out
    assert (
        json.loads(first) == expected
        and first == json.dumps(expected, sort_keys=True) + "\n"
    )

    monkeypatch.setattr(
        sys, "argv", ["eqasim-sa", "estimate", "target.yml"]
    )
    assert (
        dispatch(
            None,
            None,
            estimate_factory=lambda target, sources: (_ for _ in ()).throw(Exception()),
        )
        == 1
    )
    failure = json.loads(capsys.readouterr().out)
    assert set(failure) == set(expected)
    assert failure == {
        "status": "failed",
        "estimateVersion": 2,
        "method": None,
        "formula": None,
        "formulaInputs": None,
        "designPositions": None,
        "runs": None,
        "calibrationRuns": None,
        "meanDurationSeconds": None,
        "meanDurableBytesPerRun": None,
        "estimatedComputeHours": None,
        "estimatedDiskBytes": None,
        "workers": None,
        "observedScratchBytesPerWorker": None,
        "estimatedScratchBytes": None,
        "error": "Exception",
    }


def test_estimate_before_plan_says_to_run_plan_first(tmp_path: Path) -> None:
    from eqasim_sa.adapters.application import estimate_from_meta_config
    from tests.test_campaign_run import meta_fixture

    meta, _, _, _ = meta_fixture(tmp_path)

    with pytest.raises(
        ValueError, match=r"^campaign demo has no plan yet: run plan first$"
    ):
        estimate_from_meta_config(meta, ())
