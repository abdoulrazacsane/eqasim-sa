import json
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.csv as pa_csv
import pytest

from eqasim_sa.adapters import checks as check_service
from eqasim_sa.adapters.eqasim.artifacts import ANALYSIS, KNOWN_OUTPUTS, POPULATION
from eqasim_sa.adapters.method_config.common import MethodConfig
from eqasim_sa.adapters.method_config.discrete_oat import DiscreteOATExperiment
from eqasim_sa.adapters.method_config.grid import GridExperiment
from eqasim_sa.adapters.method_config.sobol import SobolExperiment
from eqasim_sa.core.indicators import (
    OutputDeclaration,
    TableArtifact,
    TotalVariationIndicator,
)
from eqasim_sa.core.methods.discrete_oat import DiscreteOATOptions
from eqasim_sa.core.methods.grid import GridOptions
from eqasim_sa.core.methods.sobol import SobolOptions
from eqasim_sa.core.plan import GridDesign, unique_config_seed_pairs
from eqasim_sa.core.software_identity import read_software_identity
from eqasim_sa.ports.simulator import Artifact, Manifest
from eqasim_sa.utils import platform
from tests.provenance_helpers import context_hash
from tests.conftest import cli_project


def design(
    root: Path, factors: dict[str, list], seeds: tuple[int, ...] = (1,)
) -> GridDesign:
    descriptor = {
        "eqasimSourceSha256": "a",
        "dataManifestSha256": "b",
        "lockfileSha256": "c",
        "eqasimSaVersion": "0.1.0",
    }
    return GridDesign(
        {
            "working_directory": "/ignored",
            "run": ["synthesis.output", "analysis.synthesis.population"],
            "config": {"rate": 1, "sampling_rate": 1},
        },
        factors,
        seeds,
        context_hash(descriptor),
        descriptor,
        root,
    )


def test_core_reports_repeated_canonical_configuration_seed_pairs(
    tmp_path: Path,
) -> None:
    assert not unique_config_seed_pairs(design(tmp_path, {"rate": [1, 1]}))
    assert unique_config_seed_pairs(design(tmp_path, {"rate": [1, 2]}))


@pytest.mark.parametrize("method", ["discrete_oat", "sobol"])
def test_static_check_accepts_sealed_structural_coincidences_but_grid_still_rejects_them(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
) -> None:
    from eqasim_sa.adapters import application
    root = tmp_path / "campaign"
    root.mkdir()
    (root / "plan.parquet").write_bytes(b"plan")
    meta = SimpleNamespace(
        campaign="demo",
        campaign_root=root,
        model_document={"config": {"rate": 0, "sampling_rate": 1}},
        factors={"rate": [0, 1]},
        seeds=(1, 2),
        method=method,
        method_config={
            "discrete_oat": MethodConfig(DiscreteOATExperiment(2, 7), DiscreteOATOptions()),
            "sobol": MethodConfig(SobolExperiment(2, 7), SobolOptions(999, 0.95)),
        }[method],
        context_hash="c" * 64,
        context_descriptor={"version": "test"},
        execution=SimpleNamespace(invocation=("spy",), scratch=tmp_path, workers=1),
        model_root=tmp_path,
        calibration_meta_configs=(),
        outputs={},
        software_identity=read_software_identity(),
    )
    monkeypatch.setattr(check_service, "load_meta_config", lambda *args, **kwargs: meta)
    monkeypatch.setattr(check_service, "load_run_specs", lambda *args: ())
    monkeypatch.setattr(check_service, "unique_config_seed_pairs", lambda design: False)
    monkeypatch.setattr(
        check_service,
        "_estimate_state",
        lambda *args: ({"estimatedDiskBytes": 0}, meta, (), 0),
    )

    payload = application.check_from_meta_config(Path("meta.yml"), (), False)

    duplicate = next(
        item for item in payload["checks"] if item["name"] == "uniqueConfigSeedPairs"
    )
    assert duplicate == {
        "name": "uniqueConfigSeedPairs",
        "status": "passed",
        "error": None,
    }


def test_discrete_oat_position_check_fails_when_sealed_plan_validation_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from eqasim_sa.adapters import application

    root = tmp_path / "campaign"
    root.mkdir()
    (root / "plan.parquet").write_bytes(b"damaged")
    meta = SimpleNamespace(
        campaign="demo",
        campaign_root=root,
        model_document={"config": {"rate": 0}},
        factors={"rate": [0, 1]},
        seeds=(1,),
        method="discrete_oat",
        method_config=MethodConfig(DiscreteOATExperiment(1, 7), DiscreteOATOptions()),
        context_hash="c" * 64,
        context_descriptor={"version": "test"},
        execution=None,
        model_root=tmp_path,
        calibration_meta_configs=(),
        outputs={},
    )
    monkeypatch.setattr(check_service, "load_meta_config", lambda *args, **kwargs: meta)
    monkeypatch.setattr(
        check_service,
        "load_run_specs",
        lambda *args: (_ for _ in ()).throw(ValueError("damaged sealed plan")),
    )

    payload = application.check_from_meta_config(Path("meta.yml"), (), False)

    checks = {item["name"]: item for item in payload["checks"]}
    assert checks["sealedPlan"]["status"] == "failed"
    assert checks["uniqueConfigSeedPairs"]["status"] == "failed"
    assert "sealedPlan" in checks["uniqueConfigSeedPairs"]["error"]


def test_check_cli_has_exact_deterministic_schema(tmp_path, monkeypatch, capsys) -> None:
    from eqasim_sa.cli import dispatch

    payload = {
        "status": "valid",
        "checkVersion": 1,
        "elapsedSeconds": 0.1,
        "checks": [
            {"name": name, "status": "passed", "error": None}
            for name in (
                "metaConfig",
                "sealedPlan",
                "uniqueConfigSeedPairs",
                "diskSpace",
            )
        ],
        "estimatedDiskBytes": 10,
        "requiredDiskBytes": 4,
        "freeDiskBytes": 5,
        "missingDiskBytes": 0,
        "error": None,
    }
    seen = []
    configs = cli_project(tmp_path, monkeypatch, "target", "cal")
    monkeypatch.setattr(
        sys,
        "argv",
        ["eqasim-sa", "check", "target", "--calibration", "cal"],
    )
    assert (
        dispatch(
            None,
            None,
            check_factory=lambda path, calibrations, smoke: (
                seen.append((path, calibrations, smoke)) or payload
            ),
        )
        == 0
    )
    output = capsys.readouterr().out
    # The same formatting as every other command's JSON response.
    assert output == json.dumps(payload, sort_keys=True, allow_nan=False) + "\n"
    assert seen == [(configs / "target.yml", (configs / "cal.yml",), False)]


def test_check_aggregates_duplicate_and_disk_errors(
    tmp_path: Path, monkeypatch
) -> None:
    from eqasim_sa.adapters import application

    root = tmp_path / "campaign"
    root.mkdir()
    plan = root / "plan.parquet"
    meta = SimpleNamespace(
        campaign="demo",
        campaign_root=root,
        model_document=design(root, {"rate": [1]}).base_config,
        factors={"rate": [1, 1]},
        seeds=(1,),
        method="grid",
        method_config=MethodConfig(GridExperiment(), GridOptions()),
        context_hash="c" * 64,
        context_descriptor=design(root, {"rate": [1]}).context_descriptor,
        execution=SimpleNamespace(invocation=("missing",), scratch=tmp_path, workers=1),
        model_root=tmp_path,
        model_config=tmp_path / "config.yml",
        model_bytes=b"config: {}",
        calibration_meta_configs=(),
        outputs={},
    )
    monkeypatch.setattr(
        check_service,
        "load_meta_config",
        lambda path, validate_factors=True, deadline=None: meta,
    )
    monkeypatch.setattr(check_service, "load_run_specs", lambda *args: ())
    monkeypatch.setattr(check_service, "unique_config_seed_pairs", lambda value: False)
    monkeypatch.setattr(
        check_service,
        "_estimate_state",
        lambda *args: (_ for _ in ()).throw(ValueError("no calibration")),
    )
    plan.write_bytes(b"plan")

    payload = application.check_from_meta_config(Path("meta.yml"), (), False)

    assert payload["status"] == "invalid"
    errors = {item["name"]: item["error"] for item in payload["checks"]}
    assert "duplicate" in errors["uniqueConfigSeedPairs"]
    assert "calibration" in errors["diskSpace"]
    assert payload["elapsedSeconds"] < 60


def test_check_captures_indicator_on_undeclared_output_as_structured_diagnostic(
    tmp_path: Path,
) -> None:
    from eqasim_sa.adapters import application
    from tests.test_campaign_run import meta_fixture

    meta, _, _, _ = meta_fixture(tmp_path)
    meta.write_text(
        meta.read_text()
        + "indicators:\n  - tv_distance: {output: unknown, reference: r}\n"
    )

    payload = application.check_from_meta_config(meta, (), False)

    assert payload["status"] == "invalid"
    diagnostic = next(
        item for item in payload["checks"] if item["name"] == "metaConfig"
    )
    assert diagnostic["status"] == "failed"
    assert "tv_distance(unknown" in diagnostic["error"]


def test_check_reports_disk_measurements_when_space_is_insufficient(
    tmp_path: Path, monkeypatch
) -> None:
    from eqasim_sa.adapters import application

    root = tmp_path / "campaign"
    root.mkdir()
    plan = root / "plan.parquet"
    plan.write_bytes(b"plan")
    meta = SimpleNamespace(
        campaign="demo",
        campaign_root=root,
        model_document=design(root, {"rate": [1]}).base_config,
        factors={"rate": [1]},
        seeds=(1,),
        method="grid",
        method_config=MethodConfig(GridExperiment(), GridOptions()),
        context_hash="c" * 64,
        context_descriptor=design(root, {"rate": [1]}).context_descriptor,
        execution=SimpleNamespace(invocation=("spy",), scratch=tmp_path, workers=1),
        model_root=tmp_path,
        control_states=(),
        calibration_meta_configs=(),
        outputs={},
    )
    monkeypatch.setattr(check_service, "load_meta_config", lambda *args, **kwargs: meta)
    monkeypatch.setattr(check_service, "load_run_specs", lambda *args: ())
    monkeypatch.setattr(check_service, "probe_environment", lambda *args: None)
    monkeypatch.setattr(
        check_service,
        "_estimate_state",
        lambda *args: (
            {"estimatedDiskBytes": 100, "estimatedScratchBytes": 20},
            meta,
            (),
            10,
        ),
    )
    monkeypatch.setattr(
        check_service.shutil, "disk_usage", lambda path: SimpleNamespace(free=40)
    )

    payload = application.check_from_meta_config(Path("meta.yml"), (), False)

    assert payload["status"] == "invalid"
    assert (
        payload["estimatedDiskBytes"],
        payload["requiredDiskBytes"],
        payload["freeDiskBytes"],
        payload["missingDiskBytes"],
        payload["estimatedScratchBytes"],
        payload["freeScratchBytes"],
        payload["missingScratchBytes"],
    ) == (100, 90, 40, 50, 20, 40, 20)
    assert payload["checks"][-1]["error"] == (
        "insufficient disk space: durable missing 50 bytes; scratch missing 20 bytes"
    )


def test_check_reports_a_skipped_synpp_probe(
    tmp_path: Path, monkeypatch
) -> None:
    from eqasim_sa.adapters import application

    root = tmp_path / "campaign"
    root.mkdir()
    plan = root / "plan.parquet"
    plan.write_bytes(b"plan")
    meta = SimpleNamespace(
        campaign="demo",
        campaign_root=root,
        model_document=design(root, {"rate": [1]}).base_config,
        factors={"rate": [1]},
        seeds=(1,),
        method="grid",
        method_config=MethodConfig(GridExperiment(), GridOptions()),
        context_hash="c" * 64,
        context_descriptor=design(root, {"rate": [1]}).context_descriptor,
        execution=SimpleNamespace(invocation=("spy",), scratch=tmp_path, workers=1),
        model_root=tmp_path,
        control_states=(),
        calibration_meta_configs=(),
        outputs={},
    )
    monkeypatch.setattr(check_service, "load_meta_config", lambda *args, **kwargs: meta)
    monkeypatch.setattr(check_service, "load_run_specs", lambda *args: ())
    monkeypatch.setattr(
        check_service,
        "_estimate_state",
        lambda *args: (
            {"estimatedDiskBytes": 100, "estimatedScratchBytes": 20},
            meta,
            (),
            10,
        ),
    )
    monkeypatch.setattr(
        check_service.shutil, "disk_usage", lambda path: SimpleNamespace(free=40)
    )

    payload = application.check_from_meta_config(Path("meta.yml"), (), False)

    environment = next(
        item for item in payload["checks"] if item["name"] == "eqasimEnvironment"
    )
    assert environment == {
        "name": "eqasimEnvironment",
        "status": "skipped",
        "error": None,
        "note": "synpp probe skipped: invocation does not end with -m synpp",
    }


def test_smoke_requires_static_success_and_exactly_two_distinct_seeds(
    monkeypatch,
) -> None:
    from eqasim_sa.adapters import application

    invalid = {"status": "invalid", "checks": []}
    monkeypatch.setattr(check_service, "_static_check", lambda *args: (invalid, None, ()))
    monkeypatch.setattr(
        check_service, "_smoke", lambda *args: (_ for _ in ()).throw(AssertionError())
    )
    assert application.check_from_meta_config(Path("meta.yml"), (), True) is invalid


def test_static_check_never_touches_referenced_data(
    tmp_path: Path, monkeypatch
) -> None:
    from eqasim_sa.adapters import application

    root = tmp_path / "campaign"
    root.mkdir()
    plan = root / "plan.parquet"
    plan.write_bytes(b"plan")
    sentinel = tmp_path / "eleven-gigabytes.csv"
    base = design(root, {"rate": [1]})
    base.base_config["config"]["data_path"] = str(sentinel)
    meta = SimpleNamespace(
        campaign="demo",
        campaign_root=root,
        model_document=base.base_config,
        factors={"rate": [1]},
        seeds=(1,),
        method="grid",
        method_config=MethodConfig(GridExperiment(), GridOptions()),
        context_hash=base.context_hash,
        context_descriptor=base.context_descriptor,
        execution=SimpleNamespace(invocation=("spy",), scratch=tmp_path, workers=1),
        model_root=tmp_path,
        calibration_meta_configs=(),
        outputs={},
        software_identity=read_software_identity(),
    )
    monkeypatch.setattr(
        check_service,
        "load_meta_config",
        lambda path, validate_factors=True, deadline=None: meta,
    )
    monkeypatch.setattr(check_service, "load_run_specs", lambda *args: ())
    monkeypatch.setattr(check_service, "probe_environment", lambda *args: None)
    monkeypatch.setattr(
        check_service,
        "_estimate_state",
        lambda *args: (
            {"estimatedDiskBytes": 4, "estimatedScratchBytes": 0},
            meta,
            (),
            4,
        ),
    )
    original_open, original_stat = Path.open, Path.stat
    original_iterdir, original_read = Path.iterdir, Path.read_bytes

    def forbid(method):  # type: ignore[no-untyped-def]
        return lambda path, *args, **kwargs: (
            (_ for _ in ()).throw(AssertionError(f"data access through {method}"))
            if path == sentinel
            else {
                "open": original_open,
                "stat": original_stat,
                "iterdir": original_iterdir,
                "read_bytes": original_read,
            }[method](path, *args, **kwargs)
        )

    for method in ("open", "stat", "iterdir", "read_bytes"):
        monkeypatch.setattr(Path, method, forbid(method))

    payload = application.check_from_meta_config(Path("meta.yml"), (), False)

    assert payload["status"] == "valid"


@pytest.mark.parametrize("indicator_case", [None, "missing-column", "duplicate-class"])
def test_smoke_applies_run_overrides_and_computes_every_indicator(
    tmp_path: Path, monkeypatch, indicator_case: str | None
) -> None:
    from eqasim_sa.adapters.eqasim import execution as eqasim_execution
    from eqasim_sa.core.run import RunSpec

    target = tmp_path / "target"
    target.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    config = {
        "working_directory": "/ignored",
        "run": ["synthesis.output", "analysis.synthesis.population"],
        "config": {
            "rate": 1,
            "sampling_rate": 1,
            "random_seed": 1,
            "data_path": "sealed-data",
        },
    }
    spec = RunSpec("demo", config, 1, "c" * 64, {"rate": 1})
    override_data = tmp_path / "override-data"
    override_data.mkdir()
    indicators = (
        ()
        if indicator_case is None
        else (
            TotalVariationIndicator(
                TableArtifact(
                    "age", OutputDeclaration("age.csv", ","), "class", "synthetic", ("reference",)
                ),
                "reference",
            ),
        )
    )
    meta = SimpleNamespace(
        seeds=(1, 2, 3),
        model_config=tmp_path / "config.yml",
        campaign_root=target,
        model_root=tmp_path,
        execution=SimpleNamespace(
            invocation=("spy",),
            overrides={"data_path": override_data},
            data_path=None,
            scratch=scratch,
        ),
        model_document=config,
        model_bytes=b"x",
        structured_factors={},
        outputs={
            name: OutputDeclaration(known.default_file(), known.separator)
            for name, known in KNOWN_OUTPUTS.items()
            if name in (*POPULATION, *ANALYSIS)
        },
        indicators=indicators,
        software_identity=read_software_identity(),
        context_hash="c" * 64,
    )
    (tmp_path / "config.yml").write_text("config: {}")
    seen, simulators = [], []

    class Simulator:
        def __init__(self, settings, *args, **kwargs):
            self.settings = settings
            self.workspace = SimpleNamespace(
                root=settings.workspace(0).root,
                session=lambda: nullcontext(self),
            )
            self.interrupted = False
            simulators.append(self)

        def interrupt(self):
            self.interrupted = True

        def simulate(self, resolved, seed, workdir):
            seen.append(
                (
                    seed,
                    resolved["config"]["sampling_rate"],
                    resolved["config"]["data_path"],
                    workdir,
                )
            )
            attempt = workdir / f"attempt-{seed}"
            attempt.mkdir(parents=True)
            names = (
                "persons",
                "households",
                "activities",
                "trips",
                "vehicle_types",
                "vehicles",
                "age",
                "age_purpose",
                "distance",
                "license",
                "nbr_vehicle",
                "travel",
            )
            artifacts = []
            for name in names:
                artifact = attempt / f"{name}.csv"
                if name == "age" and indicator_case == "duplicate-class":
                    table = pa.table(
                        {
                            "class": ["same", "same"],
                            "synthetic": [1.0, 0.0],
                            "reference": [0.0, 1.0],
                        }
                    )
                else:
                    table = pa.table({"value": [seed]})
                pa_csv.write_csv(table, artifact)
                artifacts.append(Artifact(name, artifact, f"{name}.csv"))
            return Manifest(tuple(artifacts), attempt)

    monkeypatch.setattr(eqasim_execution, "EqasimSimulator", Simulator)

    if indicator_case is None:
        check_service._smoke(meta, (spec,))
    else:
        message = "missing declared column" if indicator_case == "missing-column" else "duplicate class labels"
        with pytest.raises(ValueError, match=message):
            check_service._smoke(meta, (spec,))

    assert [(seed, rate, data) for seed, rate, data, _ in seen] == [
        (1, 0.001, str(override_data)),
        (2, 0.001, str(override_data)),
    ]
    assert len(simulators) == 1 and simulators[0].interrupted
    # The smoke runs below execution.scratch, where path_length estimated them,
    # and leave nothing behind.
    assert all(
        workdir.relative_to(scratch).parts[0].startswith(".smoke-")
        for _, _, _, workdir in seen
    )
    assert all(not workdir.parents[2].exists() for _, _, _, workdir in seen)
    assert not tuple(target.iterdir())
    assert not tuple(scratch.iterdir())


def _static_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scratch: Path, backend: str = "local"
) -> dict:
    root = tmp_path / "campaign"
    root.mkdir(exist_ok=True)
    (root / "plan.parquet").write_bytes(b"plan")
    meta = SimpleNamespace(
        campaign="demo",
        campaign_root=root,
        model_document={"config": {"rate": 0, "sampling_rate": 1}},
        factors={"rate": [0, 1]},
        seeds=(1, 2),
        method="grid",
        method_config=MethodConfig(GridExperiment(), GridOptions()),
        context_hash="c" * 64,
        context_descriptor={"version": "test"},
        execution=SimpleNamespace(
            invocation=("spy",), scratch=scratch, workers=1, backend=backend
        ),
        model_root=tmp_path,
        calibration_meta_configs=(),
        outputs={},
        software_identity=read_software_identity(),
    )
    monkeypatch.setattr(check_service, "load_meta_config", lambda *args, **kwargs: meta)
    monkeypatch.setattr(check_service, "load_run_specs", lambda *args: ())
    monkeypatch.setattr(check_service, "unique_config_seed_pairs", lambda design: True)
    monkeypatch.setattr(check_service, "probe_environment", lambda *args: None)
    monkeypatch.setattr(
        check_service,
        "_estimate_state",
        lambda *args: (
            {"estimatedDiskBytes": 0, "estimatedScratchBytes": 0},
            meta,
            (),
            0,
        ),
    )
    return check_service.check_from_meta_config(Path("meta.yml"), (), False)


def _entry(payload: dict, name: str) -> dict:
    return next(item for item in payload["checks"] if item["name"] == name)


def _deep_scratch(tmp_path: Path) -> Path:
    deep = tmp_path / ("x" * 200)
    deep.mkdir()
    return deep


def test_path_length_fails_on_windows_without_long_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(check_service, "_host_platform", lambda: "win32")
    monkeypatch.setattr(platform, "windows_long_paths_enabled", lambda: False)
    payload = _static_payload(tmp_path, monkeypatch, _deep_scratch(tmp_path))
    item = _entry(payload, "path_length")
    assert item["status"] == "failed"
    assert "exceeds the Windows limit of 260 characters" in item["error"]
    assert payload["status"] == "invalid"


def test_path_length_says_no_windows_scratch_fits_the_eqasim_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(check_service, "_host_platform", lambda: "win32")
    monkeypatch.setattr(platform, "windows_long_paths_enabled", lambda: False)
    monkeypatch.setattr(check_service, "resolve_root", lambda path, name: Path("C:\\"))
    item = _entry(_static_payload(tmp_path, monkeypatch, tmp_path), "path_length")
    # "C:\\" + "/.smoke-<8 hex>/s/esa/smoke/w9999/a<12 hex>" (the smoke layout is
    # longer than "/esa/demo/...") + eqasim's 240-character cache budget.
    assert item["status"] == "failed"
    assert item["error"].startswith("estimated path length 291 exceeds")
    assert "no execution.scratch can fit" in item["error"]
    assert "LongPathsEnabled, a one-time administrator action" in item["error"]
    assert "shorter paths" in item["error"]
    assert "choose an execution.scratch" not in item["error"]


def test_path_length_suggests_a_scratch_only_when_one_fits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(check_service, "_host_platform", lambda: "win32")
    monkeypatch.setattr(platform, "windows_long_paths_enabled", lambda: False)
    monkeypatch.setattr(check_service, "EQASIM_RELATIVE_PATH_BUDGET", 200)
    payload = _static_payload(tmp_path, monkeypatch, _deep_scratch(tmp_path))
    item = _entry(payload, "path_length")
    # 260 - (len("/.smoke-<8 hex>/s/esa/smoke/w9999/a<12 hex>") = 48) - 200 = 12.
    assert item["status"] == "failed"
    assert item["error"].endswith("choose an execution.scratch of at most 12 characters.")
    assert "LongPathsEnabled" not in item["error"]


def test_path_length_estimate_uses_the_campaign_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(check_service, "resolve_root", lambda path, name: Path("C:\\esa"))
    short = check_service.estimate_max_path_length(tmp_path, "a" * 40)
    long = check_service.estimate_max_path_length(tmp_path, "a" * 64)
    assert long - short == 24
    assert long == len("C:\\esa") + len("/esa/" + "a" * 64 + "/w9999/a") + 12 + 240


def test_path_length_estimate_covers_the_smoke_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(check_service, "resolve_root", lambda path, name: Path("C:\\esa"))
    smoke = "/.smoke-12345678/s/esa/smoke/w9999/a" + "0" * 12
    for campaign in ("a", "demo"):
        assert check_service.estimate_max_path_length(tmp_path, campaign) == (
            len("C:\\esa") + len(smoke) + 240
        )


def test_path_length_passes_on_windows_with_long_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(check_service, "_host_platform", lambda: "win32")
    monkeypatch.setattr(platform, "windows_long_paths_enabled", lambda: True)
    payload = _static_payload(tmp_path, monkeypatch, _deep_scratch(tmp_path))
    item = _entry(payload, "path_length")
    assert item["status"] == "passed"
    assert item["error"] is None
    assert "long paths are enabled" in item["note"]


def test_path_length_warns_on_posix_above_linux_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(check_service, "_host_platform", lambda: "linux")
    monkeypatch.setattr(
        check_service, "resolve_root", lambda path, name: Path("/" + "d" * 4100)
    )
    payload = _static_payload(tmp_path, monkeypatch, tmp_path)
    item = _entry(payload, "path_length")
    assert item["status"] == "warning"
    assert "platform limit of 4096" in item["error"]
    assert payload["status"] == "valid"


def test_path_length_warns_on_darwin_above_1024(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(check_service, "_host_platform", lambda: "darwin")
    monkeypatch.setattr(
        check_service, "resolve_root", lambda path, name: Path("/" + "d" * 1000)
    )
    payload = _static_payload(tmp_path, monkeypatch, tmp_path)
    item = _entry(payload, "path_length")
    assert item["status"] == "warning"
    assert "platform limit of 1024" in item["error"]


def test_path_length_passes_on_posix_within_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(check_service, "_host_platform", lambda: "linux")
    payload = _static_payload(tmp_path, monkeypatch, _deep_scratch(tmp_path))
    item = _entry(payload, "path_length")
    assert item["status"] == "passed"
    assert item["error"] is None
    assert "within the limit of 4096" in item["note"]


def test_path_length_passes_on_windows_within_260_with_a_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(check_service, "_host_platform", lambda: "win32")
    monkeypatch.setattr(check_service, "EQASIM_RELATIVE_PATH_BUDGET", 100)
    monkeypatch.setattr(check_service, "resolve_root", lambda path, name: Path("C:\\"))
    item = _entry(_static_payload(tmp_path, monkeypatch, tmp_path), "path_length")
    assert item["status"] == "passed"
    assert item["error"] is None
    assert item["note"] == "estimated path length 151 is within the limit of 260"


def test_only_failed_or_warning_items_carry_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A passed or skipped item explains itself in "note", never in "error".
    monkeypatch.setattr(check_service, "_host_platform", lambda: "linux")
    payload = _static_payload(tmp_path, monkeypatch, _deep_scratch(tmp_path))
    assert payload["status"] == "valid"
    for item in payload["checks"]:
        if item["status"] in {"passed", "skipped"}:
            assert item["error"] is None, item


def test_smoke_elapsed_seconds_covers_the_whole_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = iter([100.0, 273.0])
    monkeypatch.setattr(check_service.time, "monotonic", lambda: next(clock))
    static = {"status": "valid", "elapsedSeconds": 0.25, "checks": []}
    monkeypatch.setattr(
        check_service, "_static_check", lambda *args: (static, object(), ())
    )
    monkeypatch.setattr(check_service, "_smoke", lambda *args: None)

    payload = check_service.check_from_meta_config(Path("meta.yml"), (), True)

    assert payload["checks"] == [
        {"name": "smoke", "status": "passed", "error": None}
    ]
    assert payload["elapsedSeconds"] == 173.0


def test_run_rejects_slurm_off_linux_before_importing_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from eqasim_sa.adapters import application

    meta_file = tmp_path / "meta.yml"
    meta_file.write_text("x", encoding="utf-8")
    meta = SimpleNamespace(execution=SimpleNamespace(backend="slurm"))
    monkeypatch.setattr(application, "load_meta_config", lambda *args, **kw: meta)
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(ValueError, match="requires Linux"):
        application.run_from_meta_config(meta_file)


def test_slurm_backend_rejected_off_linux(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(check_service, "_host_platform", lambda: "win32")
    payload = _static_payload(tmp_path, monkeypatch, tmp_path, backend="slurm")
    item = _entry(payload, "backend")
    assert item["status"] == "failed"
    assert item["error"] == "the slurm backend requires Linux; run eqasim-sa on the cluster"
    assert payload["status"] == "invalid"


def test_slurm_backend_accepted_on_linux(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(check_service, "_host_platform", lambda: "linux")
    payload = _static_payload(tmp_path, monkeypatch, tmp_path, backend="slurm")
    assert _entry(payload, "backend")["status"] == "passed"


@pytest.mark.parametrize("campaign_folder", [False, True])
def test_check_before_plan_says_to_run_plan_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, campaign_folder: bool
) -> None:
    from eqasim_sa.adapters import application
    from tests.test_campaign_run import add_execution, meta_fixture

    meta, _, _, _ = meta_fixture(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    add_execution(meta, scratch)
    if campaign_folder:
        (tmp_path / "campaign").mkdir()
    monkeypatch.setattr(check_service, "probe_environment", lambda *args: None)

    payload = application.check_from_meta_config(meta, (), False)

    checks = {item["name"]: item for item in payload["checks"]}
    expected = "campaign demo has no plan yet: run plan first"
    assert checks["sealedPlan"] == {
        "name": "sealedPlan", "status": "failed", "error": expected,
    }
    assert checks["diskSpace"] == {
        "name": "diskSpace", "status": "failed", "error": expected,
    }
