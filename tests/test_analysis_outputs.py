import json
from pathlib import Path

import pytest

from eqasim_sa.core.analysis_outputs import (
    _OUTPUTS,
    OUTPUT_FILENAMES,
    output_filename,
)
from eqasim_sa.core.analyze import AnalyzeResult, analyze
from tests.provenance_helpers import scientific_indicator
from tests.test_analyze import (
    _age_indicator,
    _discrete_oat_campaign,
    _grid_with_factor,
    _sobol_campaign,
)
from tests.test_canonical_morris_analyze import _completed_campaign
from tests.test_governed_reporting import _complete_multiscramble
from tests.test_multiscramble_sobol_plan import multiscramble_design

EVERY_METHOD = {"indicators", "outputSummary", "governedReport", "capturedRunSet"}
# What a complete campaign publishes; a canonical Morris pilot for that method.
PUBLISHED_ROLES = {
    "grid": EVERY_METHOD | {"dispersion", "levelSummary", "varianceShare"},
    "discrete_oat": EVERY_METHOD | {"dispersion", "sensitivity"},
    "sobol": EVERY_METHOD
    | {"sensitivity", "secondOrder", "sobolSummary", "levelSummary", "varianceShare"},
    "canonical_morris": EVERY_METHOD
    | {
        "dispersion",
        "sensitivity",
        "convergence",
        "rankReversals",
        "noiseFloor",
        "replicationAllocation",
        "convergenceEvidence",
    },
    "multiscramble_sobol": EVERY_METHOD
    | {
        "sensitivity",
        "convergence",
        "byScramble",
        "diagnostics",
        "levelSummary",
        "varianceShare",
        "convergenceEvidence",
    },
}
ROLES = set().union(*PUBLISHED_ROLES.values())


def _analyze_complete_campaign(tmp_path: Path, method: str) -> tuple[Path, AnalyzeResult]:
    options: dict = {"campaign": "test", "completeness_threshold": 1.0, "method": method}
    indicator = _age_indicator()
    if method == "grid":
        root = _grid_with_factor(tmp_path)
    elif method == "discrete_oat":
        root = _discrete_oat_campaign(tmp_path)
    elif method == "sobol":
        root = _sobol_campaign(tmp_path)
        options.update(seed_role="factor", bootstrap_resamples=7, confidence_level=0.9)
    elif method == "canonical_morris":
        design, indicator = _completed_campaign(tmp_path)
        root = design.campaign_root
        options.update(
            bootstrap_resamples=design.bootstrap_resamples,
            confidence_level=design.confidence_level,
            convergence_checkpoints=design.convergence_checkpoints,
            screening_top_k=design.screening_top_k,
        )
    else:
        design = multiscramble_design(tmp_path)
        _complete_multiscramble(design)
        root, indicator = design.campaign_root, scientific_indicator("age")
        options.update(seed_role="factor", confidence_level=design.confidence_level)
    return root, analyze(root, (indicator,), **options)


def test_catalogue_matches_the_published_file_names() -> None:
    assert OUTPUT_FILENAMES == {
        "indicators.parquet",
        "replication-dispersion.parquet",
        "discrete-oat-effects.parquet",
        "canonical-morris-ranking.parquet",
        "canonical-morris-convergence.parquet",
        "canonical-morris-rank-reversals.parquet",
        "noise-floor.parquet",
        "replication-allocation.json",
        "sobol-indices.parquet",
        "sobol-second-order.parquet",
        "sobol-summary.parquet",
        "multiscramble-sobol-indices.parquet",
        "multiscramble-sobol-by-scramble.parquet",
        "multiscramble-sobol-convergence.parquet",
        "multiscramble-sobol-diagnostics.parquet",
        "output-summary.parquet",
        "level-summary.parquet",
        "factor-variance-share.parquet",
        "convergence-evidence.parquet",
        "governed-report.json",
        "captured-run-set.json",
    }
    assert len(OUTPUT_FILENAMES) == 21
    assert output_filename("sensitivity", "sobol") == "sobol-indices.parquet"
    with pytest.raises(ValueError, match="sensitivity.*grid"):
        output_filename("sensitivity", "grid")
    with pytest.raises(ValueError, match="ranking.*sobol"):
        output_filename("ranking", "sobol")
    with pytest.raises(ValueError, match="indicators.*latin"):
        output_filename("indicators", "latin")


@pytest.mark.parametrize("method", PUBLISHED_ROLES)
def test_catalogue_declares_distinct_files_for_the_roles_of_a_method(method: str) -> None:
    roles = [role for role, files in _OUTPUTS.items() if method in files]

    assert set(roles) == PUBLISHED_ROLES[method]
    assert len({output_filename(role, method) for role in roles}) == len(roles)
    for role in set(_OUTPUTS) - set(roles):
        with pytest.raises(ValueError, match=f"{role}.*{method}"):
            output_filename(role, method)


@pytest.mark.usefixtures("synthetic_indicator")
@pytest.mark.parametrize(
    "method",
    ["grid", "discrete_oat", "sobol", "canonical_morris", "multiscramble_sobol"],
)
def test_manifest_and_result_name_the_same_outputs(tmp_path: Path, method: str) -> None:
    root, result = _analyze_complete_campaign(tmp_path, method)
    manifest = json.loads((root / "analysis-generation.json").read_text())

    assert manifest["version"] == 9
    duplicates = {
        f"{role}{suffix}" for role in ROLES | {"ranking"} for suffix in ("Path", "Sha256")
    }
    assert not duplicates & set(manifest)
    assert manifest["generationPath"] == (
        f"analysis/generations/{manifest['generationId']}"
    )
    assert set(manifest["outputs"]) == set(result.outputs) == PUBLISHED_ROLES[method]
    for role, path in result.outputs.items():
        assert path.is_absolute() and path.is_file()
        assert path == root / manifest["outputs"][role]["path"]
        assert path.name == output_filename(role, method)
