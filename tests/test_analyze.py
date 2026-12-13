import hashlib
import json
import math
import multiprocessing
import os
import re
import statistics
import threading
import time
import copy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from scipy.stats import sobol_indices, t as student_t

from eqasim_sa.core import analysis_publication, campaign_folder
from eqasim_sa.core.analysis_publication import AnalysisPublication
from eqasim_sa.core.methods.common import MAX_BOOTSTRAP_RESAMPLES
from eqasim_sa.adapters.application import analyze_from_meta_config
from eqasim_sa.adapters.fake.simulator import FakeSimulator
from eqasim_sa.adapters.method_config.common import MethodConfig
from eqasim_sa.cli import dispatch
from eqasim_sa.core.analyze import (
    _dispersion_table,
    analyze,
)
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.methods.method import OpenedPlan
from eqasim_sa.core.methods.multiscramble_sobol import _finite_population_variance, MultiScrambleSobolOptions
from eqasim_sa.core.methods.sobol import (
    _sobol_bootstrap,
    _sobol_estimates,
    _sobol_interval,
    _sobol_resamples,
    _sobol_second_order,
    SobolOptions,
)
from eqasim_sa.core.indicators import ArtifactSet, TotalVariationIndicator
from eqasim_sa.utils import platform
from eqasim_sa.utils.filesystem import PublicationOutcomeUnknown, write_parquet_atomic
from eqasim_sa.core.campaign_snapshot import CampaignSnapshot
from eqasim_sa.core.ledger import RunRecord
from eqasim_sa.core.methods.discrete_oat import DiscreteOATOptions
from eqasim_sa.core.methods.grid import GridOptions
from eqasim_sa.core.plan import (
    DiscreteOATDesign,
    SobolDesign,
    build_plan,
    load_run_specs,
)
from eqasim_sa.core.run import execute_run
from eqasim_sa.core.sensitivity import multiscramble_engine_descriptor, sobol_symmetric_indices
from tests.test_canonical_morris_plan import canonical_design, discrete_design
from tests.test_multiscramble_sobol_plan import multiscramble_design
from tests.provenance_helpers import write_csv
from tests.provenance_helpers import (
    GRID_CONTEXT_HASH,
    context_hash,
    control_indicator,
    design_options,
    execution_evidence,
    grid_plan_table,
    scientific_context_descriptor,
    scientific_indicator,
    write_verified_run,
)
from tests.conftest import fail_directory_fsync, make_symlink
from tests.conftest import cli_project


AGE = "tv_distance(age, ref=reference)"
# tv_distance of the two completed runs of ``_campaign``: [2, 1] and [4, 1]
# against a uniform reference.
CAMPAIGN_VALUES = (1 / 6, 0.3)


def _age_indicator(reference: str = "reference") -> TotalVariationIndicator:
    return scientific_indicator("age", reference)


_write_verified_run = write_verified_run


def _analyze(root: Path, indicators=(), **changes):  # type: ignore[no-untyped-def]
    options = {
        "campaign": "test",
        "completeness_threshold": 0.0,
        "method": "grid",
        "options": GridOptions(),
        **changes,
    }
    return analyze(root, indicators, **options)


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()


def root_relative(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _tree_snapshot(root: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(root).as_posix(): None if path.is_dir() else path.read_bytes()
        for path in sorted((root, *root.rglob("*")))
    }


def _mutating_indicator(
    campaign: Path, monkeypatch: pytest.MonkeyPatch
) -> TotalVariationIndicator:
    def mutate(self, artifacts: ArtifactSet) -> float:  # type: ignore[no-untyped-def]
        assert artifacts.path("age").stat().st_mode & 0o222 == 0
        (campaign / "plan.parquet").write_bytes(b"damaged plan")
        (campaign / "runs" / ("f" * 32 + ".parquet")).write_bytes(b"foreign")
        (campaign / "indicators.parquet").write_bytes(b"damaged previous")
        return 1.0

    control_indicator(monkeypatch, mutate)
    return _age_indicator()


class ForbiddenSimulator:
    def simulate(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("analyze must not invoke a simulator")


def _campaign(tmp_path: Path) -> tuple[Path, tuple[str, str]]:
    root = tmp_path / "campaign"
    run_ids = ("1" * 32, "2" * 32)
    write_parquet_atomic(
        grid_plan_table(
            {
                "designId": ["d" * 32, "e" * 32, "f" * 32],
                "method": ["grid"] * 3,
                "role": ["point"] * 3,
                "runId": [run_ids[1], run_ids[0], "3" * 32],
                "seed": [1] * 3,
                "contextHash": [GRID_CONTEXT_HASH] * 3,
            }
        ),
        root / "plan.parquet",
    )
    for run_id, synthetic in zip(run_ids, (2.0, 4.0), strict=True):
        write_csv(
            pa.table(
                {
                    "class": ["x", "y"],
                    "synthetic": [synthetic, 1.0],
                    "reference": [1.0, 1.0],
                    "alternate": [1.0, 3.0],
                }
            ),
            root / "archives" / run_id / "age.csv",
        )
        _write_verified_run(
            root, RunRecord(run_id, "test", 1, GRID_CONTEXT_HASH, "node", 1.0, {})
        )
    write_csv(
        pa.table({"class": ["x"], "synthetic": [99.0], "reference": [1.0]}),
        root / "archives" / ("3" * 32) / "age.csv",
    )
    return root, run_ids


def _discrete_oat_campaign(tmp_path: Path, seeds: tuple[int, ...] = (11, 12)) -> Path:
    root = tmp_path / "discrete_oat"
    descriptor = {
        "eqasimSourceSha256": "a",
        "dataManifestSha256": "b",
        "lockfileSha256": "c",
        "eqasimSaVersion": "0.1.0",
    }
    context_hash = hashlib.sha256(
        b"eqasim-sa:context:v3\0"
        + json.dumps(descriptor, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    design = DiscreteOATDesign(
        {"config": {"a": 0, "b": -1.0}},
        {"b": [-1.0, 1.0], "a": [0, 2, 5]},
        seeds,
        context_hash,
        descriptor,
        root,
        trajectories=2,
        design_seed=20260814,
    )
    build_plan(design)
    unique = {}
    for row in pq.read_table(root / "plan.parquet").to_pylist():
        unique.setdefault(row["runId"], row)
    for run_id, row in unique.items():
        coefficient = 2.0 if row["seed"] == seeds[0] else 4.0
        value = coefficient * row["a"] - 3.0 * row["b"]
        write_csv(
            pa.table({"synthetic": [value]}), root / "archives" / run_id / "age.csv"
        )
        _write_verified_run(
            root,
            RunRecord(
                run_id,
                "test",
                row["seed"],
                context_hash,
                "node",
                1.0,
                {"a": row["a"], "b": row["b"]},
            ),
        )
    return root


def _sobol_campaign(tmp_path: Path, n: int = 8) -> Path:
    root = tmp_path / "sobol"
    descriptor = {
        "eqasimSourceSha256": "a",
        "dataManifestSha256": "b",
        "lockfileSha256": "c",
        "eqasimSaVersion": "0.1.0",
    }
    context_hash = hashlib.sha256(
        b"eqasim-sa:context:v3\0"
        + json.dumps(descriptor, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    design = SobolDesign(
        {"config": {"a": 0}},
        {"a": [0, 1, 2]},
        (11, 12, 13),
        context_hash,
        descriptor,
        root,
        base_sample_size=n,
        design_seed=20260814,
    )
    build_plan(design)
    unique = {}
    for row in pq.read_table(root / "plan.parquet").to_pylist():
        unique.setdefault(row["runId"], row)
    for run_id, row in unique.items():
        value = float(row["a"] + row["seed"] / 10 + row["a"] * row["seed"] / 20)
        write_csv(
            pa.table({"synthetic": [value]}), root / "archives" / run_id / "age.csv"
        )
        _write_verified_run(
            root,
            RunRecord(
                run_id, "test", row["seed"], context_hash, "node", 1.0, {"a": row["a"]}
            ),
        )
    return root


def test_sobol_symmetric_estimators_equal_formulas_and_two_scipy_orientations() -> None:
    f_a = np.array([0.2, 1.1, -0.4, 2.0, 0.7, -1.2, 1.8, 0.1])
    f_b = np.array([1.3, -0.2, 0.5, 1.7, -0.8, 0.9, 2.1, -0.5])
    f_ab = np.array(
        [
            [0.8, 0.4, -0.1, 1.8, 0.2, -0.4, 2.0, -0.2],
            [1.0, 0.0, 0.3, 1.9, -0.3, 0.5, 1.9, -0.1],
        ]
    )
    f_ba = np.array(
        [
            [0.7, 0.6, 0.1, 1.6, -0.1, 0.2, 1.7, -0.3],
            [0.4, 0.9, -0.2, 1.5, 0.4, -0.1, 2.2, 0.0],
        ]
    )
    first, total = _sobol_estimates(f_a, f_b, f_ab, f_ba, "value")
    forward = sobol_indices(
        func={"f_A": f_a[None, :], "f_B": f_b[None, :], "f_AB": f_ab[:, None, :]}, n=8
    )
    reverse = sobol_indices(
        func={"f_A": f_b[None, :], "f_B": f_a[None, :], "f_AB": f_ba[:, None, :]}, n=8
    )
    assert first == pytest.approx((forward.first_order + reverse.first_order) / 2)
    assert total == pytest.approx((forward.total_order + reverse.total_order) / 2)


@pytest.mark.parametrize(
    "function,expected_first,expected_total",
    [
        (lambda values: values[:, 0] + values[:, 1], (0.5, 0.5), (0.5, 0.5)),
        (lambda values: values[:, 0] * values[:, 1], (3 / 7, 3 / 7), (4 / 7, 4 / 7)),
    ],
)
def test_sobol_estimators_match_independent_additive_and_interaction_analytics(
    function,
    expected_first: tuple[float, float],
    expected_total: tuple[float, float],  # type: ignore[no-untyped-def]
) -> None:
    sample = (
        __import__("scipy")
        .stats.qmc.Sobol(d=4, scramble=True, bits=64, rng=12345, optimization=None)
        .random_base2(m=14)
    )
    a, b = sample[:, :2], sample[:, 2:]
    ab, ba = [], []
    for index in range(2):
        forward, reverse = a.copy(), b.copy()
        forward[:, index], reverse[:, index] = b[:, index], a[:, index]
        ab.append(function(forward))
        ba.append(function(reverse))
    first, total = _sobol_estimates(
        function(a), function(b), np.array(ab), np.array(ba), "analytic"
    )
    assert first == pytest.approx(expected_first, abs=2e-4)
    assert total == pytest.approx(expected_total, abs=2e-4)


def test_sobol_bootstrap_matches_paired_seeded_percentile_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f_a = np.array([0.0, 1.0, 2.0, 4.0])
    f_b = np.array([1.0, 3.0, 2.0, 5.0])
    f_ab = np.array([[0.5, 2.0, 2.5, 4.5], [1.0, 1.5, 3.0, 4.0]])
    f_ba = np.array([[0.2, 2.5, 2.2, 4.8], [0.8, 2.8, 2.7, 4.2]])
    design, indicator, count, confidence = b'{"sealed":true}', "indicator", 7, 0.8
    expected_seed = int.from_bytes(
        hashlib.sha256(
            b"eqasim-sa:bootstrap:sobol:v1\0" + design + b"\0" + indicator.encode()
        ).digest()[:16],
        "big",
    )
    real_rng, draws = np.random.default_rng(expected_seed), []

    class TrackingRng:
        def integers(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            value = real_rng.integers(*args, **kwargs)
            draws.append(value.copy())
            return value

    monkeypatch.setattr(
        "eqasim_sa.core.methods.sobol.np.random.default_rng",
        lambda seed: (
            TrackingRng()
            if seed == expected_seed
            else (_ for _ in ()).throw(AssertionError(f"unexpected seed {seed}"))
        ),
    )
    first_ci, total_ci, attempts = _sobol_bootstrap(
        f_a, f_b, f_ab, f_ba, count, confidence, design, indicator
    )

    def reference(indices):  # type: ignore[no-untyped-def]
        values = [array[indices] for array in (f_a, f_b)]
        mean = np.mean(np.concatenate(values))
        a, b = values[0] - mean, values[1] - mean
        ab, ba = f_ab[:, indices] - mean, f_ba[:, indices] - mean
        variance = np.mean(np.concatenate((a, b)) ** 2)
        first = (np.mean(b * (ab - a), axis=1) + np.mean(a * (ba - b), axis=1)) / (
            2 * variance
        )
        total = (np.mean((a - ab) ** 2, axis=1) + np.mean((b - ba) ** 2, axis=1)) / (
            4 * variance
        )
        return first, total

    reference_values = [reference(indices) for indices in draws]
    alpha = 1 - confidence
    assert attempts == count == len(draws)
    assert first_ci == pytest.approx(
        np.quantile(
            [value[0] for value in reference_values], (alpha / 2, 1 - alpha / 2), axis=0
        )
    )
    assert total_ci == pytest.approx(
        np.quantile(
            [value[1] for value in reference_values], (alpha / 2, 1 - alpha / 2), axis=0
        )
    )


def test_sobol_second_order_matches_known_interaction() -> None:
    # f = x1 + x2 + x1*x2 with x1, x2, x3 uniform on {-1, 1} and x3 inert:
    # V = 3, S1 = (1/3, 1/3, 0), S2[0, 1] = 1/3, S2[0, 2] = S2[1, 2] = 0.
    def function(values):  # type: ignore[no-untyped-def]
        return values[:, 0] + values[:, 1] + values[:, 0] * values[:, 1]

    rng = np.random.default_rng(7)
    a = rng.choice((-1.0, 1.0), size=(4096, 3))
    b = rng.choice((-1.0, 1.0), size=(4096, 3))
    ab, ba = [], []
    for index in range(3):
        forward, reverse = a.copy(), b.copy()
        forward[:, index], reverse[:, index] = b[:, index], a[:, index]
        ab.append(function(forward))
        ba.append(function(reverse))
    f_a, f_b, f_ab, f_ba = function(a), function(b), np.array(ab), np.array(ba)
    first, _ = _sobol_estimates(f_a, f_b, f_ab, f_ba, "x")
    second = _sobol_second_order(f_a, f_b, f_ab, f_ba, first, "x")
    assert first == pytest.approx((1 / 3, 1 / 3, 0), abs=0.05)
    assert second.shape == (3, 3)
    assert abs(second[0, 1] - 1 / 3) < 0.05
    assert abs(second[0, 2]) < 0.05 and abs(second[1, 2]) < 0.05


def test_sobol_second_order_and_sum_skip_the_same_degenerate_resamples(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A and B are constant unless row 3 is drawn: about a third of the
    # resamples have zero variance and must be skipped by every statistic.
    f_a = np.array([0.0, 0.0, 0.0, 1.0])
    f_b = np.array([0.0, 0.0, 0.0, 2.0])
    f_ab = np.array([[0.0, 0.0, 0.0, 1.5], [0.0, 0.0, 0.0, 0.5], [0.0, 0.0, 0.0, 1.0]])
    f_ba = np.array([[0.0, 0.0, 0.0, 1.0], [0.0, 0.0, 0.0, 2.5], [0.0, 0.0, 0.0, 2.0]])
    design, indicator, count, confidence = b'{"sealed":true}', "indicator", 20, 0.8
    real_default_rng, draws = np.random.default_rng, []

    class TrackingRng:
        def __init__(self, seed: int) -> None:
            self.rng = real_default_rng(seed)

        def integers(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            value = self.rng.integers(*args, **kwargs)
            draws.append(value.copy())
            return value

    monkeypatch.setattr(
        "eqasim_sa.core.methods.sobol.np.random.default_rng", TrackingRng
    )
    first, total, second, attempts = _sobol_resamples(
        f_a, f_b, f_ab, f_ba, count, design, indicator, second_order=True
    )
    tracked = list(draws)
    draws.clear()
    first_ci, total_ci, reference_attempts = _sobol_bootstrap(
        f_a, f_b, f_ab, f_ba, count, confidence, design, indicator
    )
    assert [list(draw) for draw in draws] == [list(draw) for draw in tracked]
    assert attempts == reference_attempts == len(tracked) > count
    accepted = [
        indices
        for indices in tracked
        if np.var(np.concatenate((f_a[indices], f_b[indices]))) > 0
    ]
    assert len(accepted) == count
    alpha = 1 - confidence
    assert first_ci == pytest.approx(
        np.quantile(first, (alpha / 2, 1 - alpha / 2), axis=0)
    )
    assert total_ci == pytest.approx(
        np.quantile(total, (alpha / 2, 1 - alpha / 2), axis=0)
    )
    assert second is not None and second.shape == (count, 3)
    for position, indices in enumerate(accepted):
        arrays = (f_a[indices], f_b[indices], f_ab[:, indices], f_ba[:, indices])
        expected_first, expected_total = _sobol_estimates(*arrays, indicator)
        expected_second = _sobol_second_order(*arrays, expected_first, indicator)
        assert first[position] == pytest.approx(expected_first)
        assert total[position] == pytest.approx(expected_total)
        assert second[position] == pytest.approx(
            expected_second[np.triu_indices(3, k=1)]
        )


def test_constant_resamples_are_skipped() -> None:
    # Only row 0 varies: a resample without it is constant at 0.1, where
    # rounding leaves a tiny non-zero variance.
    f_a, f_b = np.full(32, 0.1), np.full(32, 0.1)
    f_ab, f_ba = np.full((2, 32), 0.1), np.full((2, 32), 0.1)
    f_a[0] = f_ab[1, 0] = f_ba[0, 0] = 0.2
    first, total = _sobol_estimates(f_a, f_b, f_ab, f_ba, "x")
    assert first == pytest.approx([64 / 63, 0])
    assert total == pytest.approx([64 / 63, 0])
    first_ci, total_ci, attempts = _sobol_bootstrap(
        f_a, f_b, f_ab, f_ba, 999, 0.95, b"d", "x"
    )
    assert attempts == 1553
    assert first_ci.max() < 1.1 and total_ci.max() < 1.1
    # Both lower bounds were 0 when constant resamples were kept.
    assert first_ci[0, 0] > 1 and total_ci[0, 0] > 1


def test_non_degenerate_bootstrap_is_unchanged() -> None:
    # Bounds recorded before constant resamples were detected exactly. They
    # involve no BLAS call, so they are compared bit for bit.
    rng = np.random.default_rng(7)
    f_a, f_b = rng.normal(size=32), rng.normal(size=32)
    f_ab, f_ba = rng.normal(size=(2, 32)), rng.normal(size=(2, 32))
    first_ci, total_ci, attempts = _sobol_bootstrap(
        f_a, f_b, f_ab, f_ba, 999, 0.95, b"d", "x"
    )
    assert attempts == 999
    assert first_ci.tolist() == [
        [-0.3104281760874519, -0.27693279926799796],
        [0.4601417626519336, 0.3607388095472074],
    ]
    assert total_ci.tolist() == [
        [0.7613337351492568, 0.5837582241444969],
        [1.4309472321412222, 1.0966271719419531],
    ]
    first, _, second, attempts = _sobol_resamples(
        f_a, f_b, f_ab, f_ba, 999, b"d", "x", second_order=True
    )
    assert attempts == 999
    assert _sobol_interval(second, 0.95).tolist() == [
        [-0.333028284419777],
        [0.49224896742651586],
    ]
    assert _sobol_interval(first.sum(axis=1), 0.95).tolist() == [
        -0.5060981283875704,
        0.7363534624159311,
    ]


def test_bootstrap_refuses_an_output_whose_resamples_are_all_constant() -> None:
    a, hybrids = np.full(32, 0.1), np.full((2, 32), 0.1)
    with pytest.raises(ValueError, match="'x' has degenerate bootstrap resamples"):
        _sobol_resamples(a, a, hybrids, hybrids, 5, b"d", "x")


def test_bootstrap_skips_only_degenerate_resamples() -> None:
    # The indicator name must not make another error look like a degenerate one.
    f_a, f_b = np.arange(8.0), np.arange(8.0)[::-1]
    hybrids = np.full((2, 8), np.nan)
    with pytest.raises(ValueError, match="contains a non-finite value"):
        _sobol_resamples(f_a, f_b, hybrids, hybrids, 5, b"d", "variance")


def _generation_output(root: Path, role: str) -> Path:
    manifest = json.loads((root / "analysis-generation.json").read_text())
    return root / manifest["outputs"][role]["path"]


@pytest.mark.usefixtures("synthetic_indicator")
def test_sobol_tables_publish_second_order_and_sum_without_changing_indices(
    tmp_path: Path,
) -> None:
    root = _sobol_campaign(tmp_path, n=8)
    options = dict(
        completeness_threshold=1.0,
        seed_role="factor",
        method="sobol",
        options=SobolOptions(bootstrap_resamples=7, confidence_level=0.9),
    )
    result = _analyze(root, (_age_indicator(),), **options)
    indices = pq.read_table(result.outputs["sensitivity"])
    rows = [
        (row["runId"], row["indicator"], row["value"])
        for row in pq.read_table(result.outputs["indicators"]).to_pylist()
    ]
    plan = pq.read_table(root / "plan.parquet")
    opened = METHODS["sobol"].open(plan, SobolOptions(7, 0.9))
    assert indices.equals(opened.tables(rows).outputs["sensitivity"])
    second_path = _generation_output(root, "secondOrder")
    summary_path = _generation_output(root, "sobolSummary")
    assert second_path.name == "sobol-second-order.parquet"
    assert summary_path.name == "sobol-summary.parquet"
    assert second_path.parent == summary_path.parent == result.outputs["sensitivity"].parent
    assert pq.ParquetFile(second_path).schema_arrow == pa.schema(
        [
            pa.field("indicator", pa.string(), False),
            pa.field("factor_a", pa.string(), False),
            pa.field("factor_b", pa.string(), False),
            pa.field("second_order", pa.float64(), False),
            pa.field("second_order_ci_low", pa.float64(), False),
            pa.field("second_order_ci_high", pa.float64(), False),
        ]
    )
    assert pq.ParquetFile(summary_path).schema_arrow == pa.schema(
        [
            pa.field("indicator", pa.string(), False),
            pa.field("sum_first_order", pa.float64(), False),
            pa.field("sum_first_order_ci_low", pa.float64(), False),
            pa.field("sum_first_order_ci_high", pa.float64(), False),
        ]
    )
    indicators = sorted({row["indicator"] for row in indices.to_pylist()})
    second = pq.read_table(second_path).to_pylist()
    assert [(row["indicator"], row["factor_a"], row["factor_b"]) for row in second] == [
        (indicator, "a", "seed") for indicator in indicators
    ]
    assert all(
        row["second_order_ci_low"] <= row["second_order_ci_high"] for row in second
    )
    summary = pq.read_table(summary_path).to_pylist()
    assert [row["indicator"] for row in summary] == indicators
    for row in summary:
        published = [
            entry["first_order"]
            for entry in indices.to_pylist()
            if entry["indicator"] == row["indicator"]
        ]
        assert abs(row["sum_first_order"] - sum(published)) < 1e-12
        assert row["sum_first_order_ci_low"] <= row["sum_first_order_ci_high"]
    expected = {
        path.name: path.read_bytes()
        for path in (result.outputs["sensitivity"], second_path, summary_path)
    }
    replay = _analyze(root, (_age_indicator(),), **options)
    assert {
        path.name: path.read_bytes()
        for path in (
            replay.outputs["sensitivity"],
            _generation_output(root, "secondOrder"),
            _generation_output(root, "sobolSummary"),
        )
    } == expected


def test_sobol_second_order_rows_follow_the_sealed_factor_order() -> None:
    # Four factors: D(D-1)/2 = 6 pairs per indicator, factor_a before factor_b.
    from eqasim_sa.core.methods.sobol import _sobol_pairs

    assert _sobol_pairs(("a", "b", "c", "seed")) == [
        ("a", "b"),
        ("a", "c"),
        ("a", "seed"),
        ("b", "c"),
        ("b", "seed"),
        ("c", "seed"),
    ]


@pytest.mark.usefixtures("synthetic_indicator")
def test_sobol_second_order_skipped_above_work_cap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # D = 2, N = 8, B = 7: the second order needs 1 * 8 * 8 = 64 work cells.
    monkeypatch.setattr("eqasim_sa.core.methods.sobol.MAX_BOOTSTRAP_WORK_CELLS", 63)
    root = _sobol_campaign(tmp_path, n=8)
    result = _analyze(
        root,
        (_age_indicator(),),
        completeness_threshold=1.0,
        seed_role="factor",
        method="sobol",
        options=SobolOptions(bootstrap_resamples=7, confidence_level=0.9),
    )
    manifest = json.loads((root / "analysis-generation.json").read_text())
    assert "secondOrder" not in manifest["outputs"]
    assert {"sensitivity", "sobolSummary"} <= set(manifest["outputs"])
    assert not (result.outputs["sensitivity"].parent / "sobol-second-order.parquet").exists()
    monkeypatch.setattr("eqasim_sa.core.methods.sobol.MAX_BOOTSTRAP_WORK_CELLS", 64)
    _analyze(
        root,
        (_age_indicator(),),
        completeness_threshold=1.0,
        seed_role="factor",
        method="sobol",
        options=SobolOptions(bootstrap_resamples=7, confidence_level=0.9),
    )
    manifest = json.loads((root / "analysis-generation.json").read_text())
    assert "secondOrder" in manifest["outputs"]


@pytest.mark.usefixtures("synthetic_indicator")
def test_sobol_analysis_is_deterministic_permutation_invariant_and_has_exact_schema(
    tmp_path: Path,
) -> None:
    root = _sobol_campaign(tmp_path)
    first = _analyze(
        root,
        (_age_indicator(),),
        completeness_threshold=1.0,
        seed_role="factor",
        method="sobol",
        options=SobolOptions(bootstrap_resamples=31, confidence_level=0.9),
    )
    ranking = first.outputs["sensitivity"]
    expected_schema = pa.schema(
        [
            pa.field("indicator", pa.string(), False),
            pa.field("factor", pa.string(), False),
            pa.field("rank", pa.int64(), False),
            pa.field("base_sample_size", pa.int64(), False),
            pa.field("bootstrap_resamples", pa.int64(), False),
            pa.field("bootstrap_attempts", pa.int64(), False),
            pa.field("first_order", pa.float64(), False),
            pa.field("first_order_ci_low", pa.float64(), False),
            pa.field("first_order_ci_high", pa.float64(), False),
            pa.field("total_order", pa.float64(), False),
            pa.field("total_order_ci_low", pa.float64(), False),
            pa.field("total_order_ci_high", pa.float64(), False),
        ]
    )
    assert first.sensitivity_method == "sobol"
    assert ranking.parent.parent.name == "generations"
    assert pq.ParquetFile(ranking).schema_arrow == expected_schema
    rows = pq.read_table(ranking).to_pylist()
    assert {row["factor"] for row in rows} == {"a", "seed"}
    assert all(
        row["bootstrap_resamples"] == 31 and row["bootstrap_attempts"] >= 31
        for row in rows
    )
    expected = ranking.read_bytes()
    plan = pq.read_table(root / "plan.parquet")
    write_parquet_atomic(
        plan.take(pa.array(list(reversed(range(len(plan)))))), root / "plan.parquet"
    )
    replay = _analyze(
        root,
        (_age_indicator(),),
        completeness_threshold=1.0,
        seed_role="factor",
        method="sobol",
        options=SobolOptions(bootstrap_resamples=31, confidence_level=0.9),
    )
    assert replay.outputs["sensitivity"].read_bytes() == expected
    manifest = json.loads((root / "analysis-generation.json").read_text())
    assert manifest["version"] == 9
    assert manifest["layout"] == "immutable-generation-v1"
    assert manifest["sensitivityMethod"] == "sobol"
    assert manifest["inferenceStatus"] == "demonstration_noninferential"
    assert manifest["completionRate"] == 1.0
    assert manifest["completed"] == replay.completed
    assert manifest["missing"] == manifest["failed"] == 0
    sensitivity = manifest["outputs"]["sensitivity"]
    assert sensitivity["path"] == root_relative(root, replay.outputs["sensitivity"])
    assert sensitivity["sha256"] == hashlib.sha256(
        replay.outputs["sensitivity"].read_bytes()
    ).hexdigest()
    assert manifest["provenance"]["analysisOptions"]["bootstrapResamples"] == 31
    frozen_plan = pq.read_table(root / "plan.parquet")
    assert manifest["provenance"]["plan"] == {
        "sha256": hashlib.sha256((root / "plan.parquet").read_bytes()).hexdigest(),
        "contextDescriptor": json.loads(
            frozen_plan.schema.metadata[b"contextDescriptor"]
        ),
    }


@pytest.mark.parametrize("damage", ["role", "design", "value", "run", "metadata"])
def test_sobol_sealed_validation_rejects_tampering_and_preserves_outputs(
    tmp_path: Path,
    damage: str,
) -> None:
    root = _sobol_campaign(tmp_path)
    outputs = {
        root / "indicators.parquet": b"old indicators",
        root / "discrete-oat-effects.parquet": b"old effects",
        root / "sobol-indices.parquet": b"old sobol",
        root / "analysis-generation.json": b"old manifest",
    }
    for path, value in outputs.items():
        path.write_bytes(value)
    table = pq.read_table(root / "plan.parquet")
    rows, metadata = table.to_pylist(), dict(table.schema.metadata)
    if damage == "role":
        rows[0]["role"] = "A:row:99"
    elif damage == "design":
        rows[0]["designId"] = "f" * 32
    elif damage == "value":
        rows[0]["a"] = 99
    elif damage == "run":
        rows[1]["runId"] = rows[0]["runId"]
    else:
        metadata[b"sobolDesignVersion"] = b"2"
    write_parquet_atomic(
        pa.Table.from_pylist(rows, schema=table.schema.with_metadata(metadata)),
        root / "plan.parquet",
    )
    with pytest.raises(ValueError, match="Sobol|role|design|metadata|runId|sealed"):
        _analyze(
            root,
            (_age_indicator(),),
            completeness_threshold=1.0,
            seed_role="factor",
            method="sobol",
            options=SobolOptions(bootstrap_resamples=7, confidence_level=0.9),
        )
    assert {path: path.read_bytes() for path in outputs} == outputs


@pytest.mark.parametrize(
    "method", ["canonical_morris", "multiscramble_sobol", "discrete_oat"]
)
def test_all_scientific_and_oat_plans_are_fully_validated_before_run_state_or_indicators(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
) -> None:
    descriptor = scientific_context_descriptor()
    sealed_context_hash = context_hash(descriptor)
    root = tmp_path / method
    if method == "canonical_morris":
        design = replace(
            canonical_design(root),
            context_descriptor=descriptor,
            context_hash=sealed_context_hash,
        )
    elif method == "multiscramble_sobol":
        design = multiscramble_design(root)
    else:
        design = replace(
            discrete_design(root),
            context_descriptor=descriptor,
            context_hash=sealed_context_hash,
        )
    build_plan(design)
    plan_path = root / "plan.parquet"
    plan = pq.read_table(plan_path)
    locations = plan.to_pylist()
    if method == "multiscramble_sobol":
        locations[0]["role"] = "scramble:0:A:row:999"
    else:
        locations[0]["a"] = 999
    write_parquet_atomic(pa.Table.from_pylist(locations, schema=plan.schema), plan_path)
    runs = root / "runs"
    runs.mkdir()
    (runs / "foreign").write_text("run state must not be consulted")
    calls = []
    control_indicator(
        monkeypatch, lambda self, artifacts: calls.append(artifacts) or 1.0
    )
    indicator = scientific_indicator("missing")
    options = {
        "campaign": "test",
        "completeness_threshold": 1.0,
        "method": method,
        "seed_role": "factor" if method == "multiscramble_sobol" else "replication",
        "options": (
            DiscreteOATOptions() if method == "discrete_oat" else design_options(design)
        ),
    }

    with pytest.raises(ValueError, match="canonical Morris|multi-scramble Sobol|Discrete OAT"):
        analyze(root, (indicator,), **options)

    assert calls == []
    assert not (root / "analysis").exists()
    assert not (root / "analysis-generation.json").exists()


@pytest.mark.parametrize("limit", ["resamples", "work"])
def test_sobol_bootstrap_caps_precede_qmc_artifact_capture_and_indicators(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
) -> None:

    root = _sobol_campaign(tmp_path)
    before = _tree_snapshot(root)
    calls = []
    control_indicator(
        monkeypatch, lambda self, artifacts: calls.append(artifacts) or 1.0
    )
    indicator = _age_indicator()
    bootstrap_resamples = 31
    if limit == "resamples":
        bootstrap_resamples = MAX_BOOTSTRAP_RESAMPLES + 1
    else:
        monkeypatch.setattr(
            "eqasim_sa.core.methods.sobol_plan.MAX_BOOTSTRAP_WORK_CELLS", 1
        )
        monkeypatch.setattr(
            "scipy.stats.qmc.Sobol",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("QMC allocated")
            ),
        )

    with pytest.raises(ValueError, match="operational safe cap"):
        analyze(
            root,
            (indicator,),
            campaign="test",
            completeness_threshold=1.0,
            seed_role="factor",
            method="sobol",
            options=SobolOptions(
                bootstrap_resamples=bootstrap_resamples,
                confidence_level=0.9,
            ),
        )

    assert calls == []
    assert _tree_snapshot(root) == before
    assert not (root / "analysis").exists()


def _open_multiscramble(plan: pa.Table, confidence_level: float) -> OpenedPlan:
    return METHODS["multiscramble_sobol"].open(
        plan, MultiScrambleSobolOptions(confidence_level)
    )


def _multiscramble_tables(
    plan: pa.Table, rows: list[tuple[str, str, float]], confidence_level: float
) -> list[pa.Table]:
    """The indices, then the estimates of each scramble, the convergence and the
    diagnostics."""

    outputs = _open_multiscramble(plan, confidence_level).tables(rows).outputs
    roles = ("sensitivity", "byScramble", "convergence", "diagnostics")
    return [outputs[role] for role in roles]


@pytest.mark.usefixtures("synthetic_indicator")
def test_multiscramble_descriptive_only_publishes_partial_campaign_without_inference(
    tmp_path: Path,
) -> None:
    design = multiscramble_design(tmp_path / "multiscramble-descriptive")
    build_plan(design)
    plan = pq.read_table(design.campaign_root / "plan.parquet")
    row = next(iter({item["runId"]: item for item in plan.to_pylist()}.values()))
    write_csv(
        pa.table({"synthetic": [float(row["a"] + row["seed"])]}),
        design.campaign_root / "archives" / row["runId"] / "age.csv",
    )
    _write_verified_run(
        design.campaign_root,
        RunRecord(
            row["runId"],
            "test",
            row["seed"],
            design.context_hash,
            "node",
            1.0,
            {"a": row["a"]},
        ),
    )
    options = {
        "campaign": "test",
        "completeness_threshold": 1.0,
        "seed_role": "factor",
        "method": "multiscramble_sobol",
        "options": design_options(design),
    }

    with pytest.raises(ValueError, match="below threshold"):
        analyze(design.campaign_root, (_age_indicator(),), **options)
    assert not (design.campaign_root / "analysis").exists()

    result = analyze(
        design.campaign_root,
        (_age_indicator(),),
        descriptive_only=True,
        **options,
    )

    assert result.completed == 1
    assert result.inference_status == "incomplete_noninferential"
    assert result.outputs.get("dispersion") is None
    assert result.sensitivity_method is None
    assert result.outputs.get("sensitivity") is None
    assert result.outputs.get("byScramble") is None
    assert result.outputs.get("convergence") is None
    assert result.outputs.get("diagnostics") is None
    assert result.outputs.get("convergenceEvidence") is None
    manifest = json.loads(
        (design.campaign_root / "analysis-generation.json").read_text()
    )
    assert set(manifest["outputs"]) == {
        "capturedRunSet",
        "indicators",
        "outputSummary",
        "governedReport",
    }
    assert manifest["provenance"]["analysisOptions"]["descriptiveOnly"] is True
    sealed = json.loads(
        plan.schema.metadata[b"multiScrambleSobolDesign"]
    )["numericalEngine"]
    assert manifest["provenance"]["numericalEngine"] == sealed
    report = json.loads(result.outputs["governedReport"].read_text())
    assert report["completion"]["complete"] is False
    assert report["claimAuthorized"] is False
    assert "incomplete_noninferential" in report["reasonCodes"]


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("metric", "rank_stability", "ci_width"),
        ("consecutive_checks", 3, "at most 2"),
    ],
)
def test_multiscramble_analyzer_revalidates_sealed_stopping_contract(
    tmp_path: Path,
    field: str,
    value: object,
    message: str,
) -> None:
    design = multiscramble_design(tmp_path / "multiscramble-stopping")
    build_plan(design)
    plan = pq.read_table(design.campaign_root / "plan.parquet")
    metadata = dict(plan.schema.metadata)
    sealed = json.loads(metadata[b"multiScrambleSobolDesign"])
    sealed["scientificContract"]["charter"]["stopping"][0][field] = value
    metadata[b"multiScrambleSobolDesign"] = json.dumps(
        sealed, sort_keys=True, separators=(",", ":")
    ).encode()

    with pytest.raises(ValueError, match=message):
        _open_multiscramble(
            plan.replace_schema_metadata(metadata), design.confidence_level
        )


@pytest.mark.parametrize("damage", ["engine", "estimator"])
def test_multiscramble_analyzer_rejects_v3_numerical_contract_tampering(
    tmp_path: Path, damage: str
) -> None:
    design = multiscramble_design(tmp_path / "multiscramble-numerical-contract")
    build_plan(design)
    plan = pq.read_table(design.campaign_root / "plan.parquet")
    metadata = dict(plan.schema.metadata)
    sealed = json.loads(metadata[b"multiScrambleSobolDesign"])
    if damage == "engine":
        sealed["numericalEngine"]["version"] = "0"
    else:
        sealed["saltelliEstimator"] = "symmetric-ab-ba-v1"
    metadata[b"multiScrambleSobolDesign"] = json.dumps(
        sealed, sort_keys=True, separators=(",", ":")
    ).encode()

    with pytest.raises(ValueError, match="sealed settings"):
        _open_multiscramble(
            plan.replace_schema_metadata(metadata), design.confidence_level
        )


def test_sobol_analysis_rejects_unplanned_degenerate_hybrid_contrasts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:

    root = tmp_path / "degenerate"
    descriptor = {
        "eqasimSourceSha256": "a",
        "dataManifestSha256": "b",
        "lockfileSha256": "c",
        "eqasimSaVersion": "0.1.0",
    }
    descriptor_bytes = json.dumps(
        descriptor, sort_keys=True, separators=(",", ":")
    ).encode()
    context_hash = hashlib.sha256(
        b"eqasim-sa:context:v3\0" + descriptor_bytes
    ).hexdigest()
    design = SobolDesign(
        {
            "config": {
                "sampling_rate": 0.001,
                "income_assignation_method": "uniform",
            }
        },
        {
            "sampling_rate": [0.001, 0.002],
            "income_assignation_method": ["uniform", "bhepop2"],
        },
        (1401, 1402),
        context_hash,
        descriptor,
        root,
        base_sample_size=2,
        design_seed=20260814,
    )
    with monkeypatch.context() as planning:
        planning.setattr(
            "eqasim_sa.core.methods.sobol_plan.validate_sobol_effective_hybrid_contrasts",
            lambda *args: None,
        )
        build_plan(design)
    unique = {}
    for row in pq.read_table(root / "plan.parquet").to_pylist():
        unique.setdefault(row["runId"], row)
    for run_id, row in unique.items():
        write_csv(
            pa.table({"synthetic": [float(row["seed"])]}),
            root / "archives" / run_id / "age.csv",
        )
        _write_verified_run(
            root,
            RunRecord(
                run_id,
                "test",
                row["seed"],
                context_hash,
                "node",
                1.0,
                {
                    "income_assignation_method": row["income_assignation_method"],
                    "sampling_rate": row["sampling_rate"],
                },
            ),
        )
    with pytest.raises(ValueError, match="no effective hybrid contrast"):
        _analyze(
            root,
            (_age_indicator(),),
            completeness_threshold=1.0,
            seed_role="factor",
            method="sobol",
            options=SobolOptions(bootstrap_resamples=7, confidence_level=0.9),
        )


def test_sobol_sealed_cardinality_is_rejected_before_qmc_allocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _sobol_campaign(tmp_path)
    table = pq.read_table(root / "plan.parquet")
    metadata = dict(table.schema.metadata)
    design = json.loads(metadata[b"sobolDesign"])
    design["baseSampleSize"] = 2**61
    metadata[b"sobolDesign"] = json.dumps(
        design, sort_keys=True, separators=(",", ":")
    ).encode()
    table = table.replace_schema_metadata(metadata)
    monkeypatch.setattr(
        "scipy.stats.qmc.Sobol",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("QMC allocated")),
    )
    with pytest.raises(ValueError, match=r"N\(2D\+2\).*int64"):
        METHODS["sobol"].open(table, SobolOptions(3, 0.95))


@pytest.mark.parametrize(
    "damage",
    [
        "fixed-type",
        "fixed-nullable",
        "factor-type",
        "unsafe-name",
        "duplicate-name",
        "bool-domain",
        "mixed-domain",
        "nonfinite-domain",
        "int64-domain",
        "context-missing",
        "context-extra",
    ],
)
def test_sobol_sealed_contract_rejects_schema_domain_name_and_context_damage_before_qmc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    root = _sobol_campaign(tmp_path)
    table = pq.read_table(root / "plan.parquet")
    metadata = dict(table.schema.metadata)
    arrays, fields = list(table.columns), list(table.schema)
    design = json.loads(metadata[b"sobolDesign"])
    descriptor = json.loads(metadata[b"contextDescriptor"])
    if damage == "fixed-type":
        index = table.schema.get_field_index("designId")
        arrays[index] = pa.array(range(len(table)), type=pa.int64())
        fields[index] = pa.field("designId", pa.int64(), False)
    elif damage == "fixed-nullable":
        index = table.schema.get_field_index("role")
        fields[index] = pa.field("role", pa.string(), True)
    elif damage == "factor-type":
        index = table.schema.get_field_index("a")
        arrays[index] = table["a"].cast(pa.float64())
        fields[index] = pa.field("a", pa.float64(), False)
    elif damage == "unsafe-name":
        design["factors"][0]["name"] = "bad-name"
    elif damage == "duplicate-name":
        design["factors"][1]["name"] = design["factors"][0]["name"]
    elif damage == "bool-domain":
        design["factors"][0]["values"] = [False, True]
    elif damage == "mixed-domain":
        design["factors"][0]["values"] = [0, "one"]
    elif damage == "nonfinite-domain":
        design["factors"][0]["values"] = [0.0, float("inf")]
    elif damage == "int64-domain":
        design["factors"][0]["values"] = [0, 2**63]
    elif damage == "context-missing":
        descriptor.pop("lockfileSha256")
    else:
        descriptor["extra"] = "x"
    metadata[b"sobolDesign"] = json.dumps(
        design, sort_keys=True, separators=(",", ":")
    ).encode()
    metadata[b"contextDescriptor"] = json.dumps(
        descriptor, sort_keys=True, separators=(",", ":")
    ).encode()
    damaged = pa.Table.from_arrays(arrays, schema=pa.schema(fields, metadata=metadata))
    monkeypatch.setattr(
        "scipy.stats.qmc.Sobol",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("QMC allocated")),
    )
    with pytest.raises((TypeError, ValueError), match="Sobol"):
        METHODS["sobol"].open(damaged, SobolOptions(3, 0.95))


def test_sobol_constant_output_is_named_and_transaction_restores_stale_views(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _sobol_campaign(tmp_path)
    stale = root / "discrete-oat-effects.parquet"
    stale.write_bytes(b"old effects")
    manifest = root / "analysis-generation.json"
    manifest.write_bytes(b"old manifest")
    control_indicator(monkeypatch, lambda self, artifacts: 1.0)
    with pytest.raises(
        ValueError, match=r"tv_distance\(age, ref=reference\).*constant.*variance"
    ):
        _analyze(
            root,
            (_age_indicator(),),
            completeness_threshold=1.0,
            seed_role="factor",
            method="sobol",
            options=SobolOptions(bootstrap_resamples=7, confidence_level=0.9),
        )
    assert (
        stale.read_bytes() == b"old effects" and manifest.read_bytes() == b"old manifest"
    )


def test_multiscramble_uses_independent_estimates_student_t_and_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    design = multiscramble_design(tmp_path / "multiscramble")
    build_plan(design)
    plan = pq.read_table(design.campaign_root / "plan.parquet")
    unique = {row["runId"]: row for row in plan.to_pylist()}
    rows = [
        (run_id, AGE, float(row["a"] + row["seed"] / 10 + row["a"] * row["seed"] / 20))
        for run_id, row in unique.items()
    ]
    monkeypatch.setattr(
        "eqasim_sa.core.methods.sobol._sobol_bootstrap",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("bootstrap called")),
    )
    indices, by_scramble, convergence, diagnostics = _multiscramble_tables(
        plan, rows, design.confidence_level
    )

    assert len(by_scramble) == 2 * 4 * 2
    assert len(convergence) == 2 * 2
    assert len(indices) == 2
    assert len(diagnostics) == 2 * 4
    assert set(by_scramble["scramble"].to_pylist()) == {0, 1, 2, 3}
    assert all(row["first_order_ci_width"] >= 0 for row in convergence.to_pylist())
    assert all(row["objective"] == "fp" for row in convergence.to_pylist())
    assert all(row["within_practical_tolerance"] is None for row in convergence.to_pylist())
    assert all(
        row["is_actionable"] == (row["factor"] != "seed")
        for row in by_scramble.to_pylist()
    )
    assert all(
        row["is_actionable"] == (row["factor"] != "seed")
        for row in convergence.to_pylist()
    )
    assert all(
        (row["rank"] is None) == (row["factor"] == "seed")
        for row in convergence.to_pylist()
    )
    assert all(row["maximum_multiplicity"] >= 1 for row in diagnostics.to_pylist())
    by_role = {row["role"]: row for row in plan.to_pylist()}
    observations = {run_id: value for run_id, _, value in rows}
    by_key = {
        (row["checkpoint"], row["scramble"], row["factor"]): row
        for row in by_scramble.to_pylist()
    }
    for checkpoint in design.base_sample_sizes:
        for scramble in range(len(design.scramble_seeds)):
            def role_values(prefix: str, factor: str | None = None) -> np.ndarray:
                roles = (
                    f"scramble:{scramble}:{prefix}:row:{row}"
                    if factor is None
                    else f"scramble:{scramble}:{prefix}:factor:{factor}:row:{row}"
                    for row in range(checkpoint)
                )
                return np.asarray([observations[by_role[role]["runId"]] for role in roles])

            first, total = sobol_symmetric_indices(
                ("a", "seed"),
                role_values("A"),
                role_values("B"),
                np.asarray([role_values("AB", factor) for factor in ("a", "seed")]),
                np.asarray([role_values("BA", factor) for factor in ("a", "seed")]),
                indicator=AGE,
            )
            for index, factor in enumerate(("a", "seed")):
                assert by_key[checkpoint, scramble, factor]["first_order"] == pytest.approx(
                    first[index]
                )
                assert by_key[checkpoint, scramble, factor]["total_order"] == pytest.approx(
                    total[index]
                )
    per_scramble = [
        row["first_order"]
        for row in by_scramble.to_pylist()
        if row["checkpoint"] == 4 and row["factor"] == "a"
    ]
    aggregate = next(
        row
        for row in convergence.to_pylist()
        if row["checkpoint"] == 4 and row["factor"] == "a"
    )
    mean = statistics.fmean(per_scramble)
    sd = statistics.stdev(per_scramble)
    se = sd / math.sqrt(4)
    critical = student_t.ppf(0.975, df=3)
    assert aggregate["first_order_mean"] == pytest.approx(mean)
    assert aggregate["first_order_sd"] == pytest.approx(sd)
    assert aggregate["first_order_se"] == pytest.approx(se)
    assert aggregate["first_order_ci_low"] == pytest.approx(mean - critical * se)
    assert aggregate["first_order_ci_high"] == pytest.approx(mean + critical * se)


def test_multiscramble_indices_are_invariant_for_low_amplitude_outputs(
    tmp_path: Path,
) -> None:
    design = multiscramble_design(tmp_path / "multiscramble-low-amplitude")
    build_plan(design)
    plan = pq.read_table(design.campaign_root / "plan.parquet")
    rows = [
        (
            run_id,
            AGE,
            float(row["a"] + row["seed"] / 10 + row["a"] * row["seed"] / 20),
        )
        for run_id, row in {row["runId"]: row for row in plan.to_pylist()}.items()
    ]

    baseline = _multiscramble_tables(plan, rows, design.confidence_level)
    scaled = _multiscramble_tables(
        plan,
        [(run_id, indicator, value * 1e-12) for run_id, indicator, value in rows],
        design.confidence_level,
    )

    for baseline_table, scaled_table in zip(baseline[:3], scaled[:3]):
        for column in baseline_table.column_names:
            if pa.types.is_floating(baseline_table.schema.field(column).type):
                if column == "output_variance":
                    assert scaled_table[column].to_pylist() == pytest.approx(
                        [value * 1e-24 for value in baseline_table[column].to_pylist()]
                    )
                    continue
                assert scaled_table[column].to_pylist() == pytest.approx(
                    baseline_table[column].to_pylist(), nan_ok=True
                )


def test_multiscramble_output_variance_handles_float64_limits_explicitly() -> None:
    assert _finite_population_variance(
        np.asarray([0.0, 0.0, 2.0]), "asymmetric"
    ) == pytest.approx(8 / 9)
    assert _finite_population_variance(
        np.asarray([-1e150, 1e150]), "large"
    ) == pytest.approx(1e300)

    with pytest.raises(ValueError, match="output variance exceeds float64 range"):
        _finite_population_variance(np.asarray([-1e308, 1e308]), "extreme")

    with pytest.raises(ValueError, match="output variance is below float64 range"):
        _finite_population_variance(np.asarray([-1e-162, 1e-162]), "subnormal")


def test_multiscramble_table_cell_cap_precedes_analyzer_salib_allocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    design = multiscramble_design(tmp_path / "multiscramble")
    build_plan(design)
    plan = pq.read_table(design.campaign_root / "plan.parquet")
    metadata = dict(plan.schema.metadata)
    sealed = json.loads(metadata[b"multiScrambleSobolDesign"])
    sealed["baseSampleSizes"] = [2]
    sealed["maximumBaseSampleSize"] = 2
    sealed["numericalEngine"] = multiscramble_engine_descriptor(
        sample_size=2,
        sample_seeds=sealed["scrambleSeeds"],
    )
    sealed["factors"] = [
        {
            "name": f"f{index:05d}",
            "support": [0, 1],
            "distribution": {
                "family": "discrete_uniform",
                "transform": "identity",
                "provenance": "test",
            },
        }
        for index in range(10_599)
    ] + [sealed["factors"][-1]]
    metadata[b"multiScrambleSobolDesign"] = json.dumps(
        sealed, sort_keys=True, separators=(",", ":")
    ).encode()
    damaged = plan.replace_schema_metadata(metadata)
    monkeypatch.setattr(
        "eqasim_sa.core.sensitivity.sobol_unit_positions",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("SALib sample allocated")
        ),
    )
    with pytest.raises(ValueError, match="table cells"):
        _open_multiscramble(damaged, design.confidence_level)


def test_multiscramble_ff_classifies_only_the_primary_indicator(tmp_path: Path) -> None:
    original = multiscramble_design(tmp_path / "unused")
    contract = copy.deepcopy(original.scientific_contract)
    contract["charter"]["decision"].update(objective="ff", practical_tolerance=1.0)
    design = replace(original, campaign_root=tmp_path / "ff", scientific_contract=contract)
    build_plan(design)
    plan = pq.read_table(design.campaign_root / "plan.parquet")
    unique = {row["runId"]: row for row in plan.to_pylist()}
    primary_rows = [
        (run_id, AGE, float(row["a"] + row["seed"] / 10 + row["a"] * row["seed"] / 20))
        for run_id, row in unique.items()
    ]
    rows = primary_rows + [
        (run_id, "diagnostic", value + 0.5) for run_id, _, value in primary_rows
    ]
    indices, _, convergence, _ = _multiscramble_tables(
        plan, rows, design.confidence_level
    )
    final = {
        (row["indicator"], row["factor"]): row for row in indices.to_pylist()
    }
    assert all(row["objective"] == "ff" for row in convergence.to_pylist())
    assert final[AGE, "a"]["within_practical_tolerance"] == (
        final[AGE, "a"]["total_order_ci_high"] <= 1.0
    )
    assert final[AGE, "seed"]["within_practical_tolerance"] is None
    assert final[AGE, "seed"]["rank"] is None
    assert final[AGE, "seed"]["is_actionable"] is False
    assert final[AGE, "a"]["is_actionable"] is True
    assert all(
        final["diagnostic", factor]["within_practical_tolerance"] is None
        for factor in ("a", "seed")
    )
    assert all(
        row["is_primary_indicator"] == (row["indicator"] == AGE)
        for row in convergence.to_pylist()
    )
    assert not indices.schema.field("is_primary_indicator").nullable
    assert not convergence.schema.field("is_primary_indicator").nullable
    primary = [
        row
        for row in final.values()
        if row["indicator"] == AGE and row["is_actionable"]
    ]
    ordered = sorted(primary, key=lambda row: (row["total_order_ci_high"], row["factor"]))
    assert [row["rank"] for row in ordered] == sorted(row["rank"] for row in ordered)


def test_multiscramble_analyzer_rejects_tampered_ff_tolerance_above_one(
    tmp_path: Path,
) -> None:
    design = multiscramble_design(tmp_path / "multiscramble")
    build_plan(design)
    plan = pq.read_table(design.campaign_root / "plan.parquet")
    metadata = dict(plan.schema.metadata)
    sealed = json.loads(metadata[b"multiScrambleSobolDesign"])
    sealed["scientificContract"]["charter"]["decision"].update(
        objective="ff", practical_tolerance=1.01
    )
    metadata[b"multiScrambleSobolDesign"] = json.dumps(
        sealed, sort_keys=True, separators=(",", ":")
    ).encode()

    with pytest.raises(ValueError, match=r"variance-share tolerance in \[0,1\]"):
        _open_multiscramble(
            plan.replace_schema_metadata(metadata), design.confidence_level
        )


@pytest.mark.usefixtures("synthetic_indicator")
def test_multiscramble_transactionally_publishes_outputs_and_manifest_v9(
    tmp_path: Path,
) -> None:
    design = multiscramble_design(tmp_path / "published")
    build_plan(design)
    plan = pq.read_table(design.campaign_root / "plan.parquet")
    unique = {row["runId"]: row for row in plan.to_pylist()}
    for run_id, row in unique.items():
        value = float(row["a"] + row["seed"] / 10 + row["a"] * row["seed"] / 20)
        write_csv(
            pa.table({"synthetic": [value]}),
            design.campaign_root / "archives" / run_id / "age.csv",
        )
        _write_verified_run(
            design.campaign_root,
            RunRecord(
                run_id, "test", row["seed"], design.context_hash, "node", 1.0,
                {"a": row["a"]},
            ),
            execution_evidence(design.context_hash),
        )
    result = analyze(
        design.campaign_root,
        (_age_indicator(),),
        campaign="test",
        completeness_threshold=1.0,
        seed_role="factor",
        method="multiscramble_sobol",
        options=design_options(design),
    )
    assert result.outputs["sensitivity"].name == "multiscramble-sobol-indices.parquet"
    assert result.outputs["byScramble"].name == "multiscramble-sobol-by-scramble.parquet"
    assert result.outputs["convergence"].name == "multiscramble-sobol-convergence.parquet"
    assert result.outputs["diagnostics"].name == "multiscramble-sobol-diagnostics.parquet"
    manifest = json.loads((design.campaign_root / "analysis-generation.json").read_text())
    assert manifest["version"] == 9
    for role in ("byScramble", "diagnostics"):
        assert manifest["outputs"][role]["path"] == root_relative(
            design.campaign_root, result.outputs[role]
        )


def test_scientific_analysis_refuses_evidence_from_other_eqasim_source(
    tmp_path: Path,
) -> None:
    design = multiscramble_design(tmp_path / "foreign-source")
    build_plan(design)
    plan = pq.read_table(design.campaign_root / "plan.parquet")
    unique = {row["runId"]: row for row in plan.to_pylist()}
    foreign = replace(
        execution_evidence(design.context_hash), model_source_sha256="f" * 64
    )
    for run_id, row in unique.items():
        write_csv(
            pa.table({"synthetic": [float(row["a"])]}),
            design.campaign_root / "archives" / run_id / "age.csv",
        )
        _write_verified_run(
            design.campaign_root,
            RunRecord(
                run_id, "test", row["seed"], design.context_hash, "node", 1.0,
                {"a": row["a"]},
            ),
            foreign,
        )

    with pytest.raises(ValueError, match="eqasim source does not match plan"):
        analyze(
            design.campaign_root,
            (_age_indicator(),),
            campaign="test",
            completeness_threshold=1.0,
            seed_role="factor",
            method="multiscramble_sobol",
            options=design_options(design),
        )


def test_sobol_bootstrap_refuses_excessive_degeneracy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class DegenerateRng:
        def integers(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            return np.zeros(4, dtype=int)

    monkeypatch.setattr(
        "eqasim_sa.core.methods.sobol.np.random.default_rng",
        lambda seed: DegenerateRng(),
    )
    with pytest.raises(ValueError, match="degenerate.*bootstrap"):
        _sobol_bootstrap(
            np.array([0.0, 1.0, 2.0, 3.0]),
            np.array([0.0, 2.0, 3.0, 4.0]),
            np.array([[1.0, 1.5, 2.5, 3.5]]),
            np.array([[0.5, 1.5, 2.5, 3.5]]),
            3,
            0.95,
            b"design",
            "degenerate",
        )


def _snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    paths = [root / "plan.parquet"]
    paths.extend(sorted((root / "runs").glob("*")))
    paths.extend(sorted((root / "archives").glob("*/*")))
    return {
        path.relative_to(root).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in paths
    }


def test_analyze_rebuilds_long_zstd_view_for_complete_runs_only(tmp_path: Path) -> None:
    root, run_ids = _campaign(tmp_path)
    before = _snapshot(root)

    result = _analyze(root, (_age_indicator(),))

    assert result.outputs["indicators"].name == "indicators.parquet"
    assert result.outputs["indicators"].parent.parent.name == "generations"
    assert result.runs == 2
    assert result.indicators == 1
    parquet = pq.ParquetFile(result.outputs["indicators"])
    assert parquet.schema_arrow == pa.schema(
        [("runId", pa.string()), ("indicator", pa.string()), ("value", pa.float64())]
    )
    rows = parquet.read().to_pylist()
    assert [(row["runId"], row["indicator"]) for row in rows] == [
        (run_ids[0], AGE),
        (run_ids[1], AGE),
    ]
    assert [row["value"] for row in rows] == pytest.approx(CAMPAIGN_VALUES)
    assert {
        parquet.metadata.row_group(group).column(column).compression
        for group in range(parquet.metadata.num_row_groups)
        for column in range(parquet.metadata.row_group(group).num_columns)
    } == {"ZSTD"}
    assert _snapshot(root) == before

    first = result.outputs["indicators"].read_bytes()
    rebuilt = _analyze(root, (_age_indicator(),))
    assert rebuilt.outputs["indicators"].read_bytes() == first
    assert rebuilt.outputs["indicators"] == result.outputs["indicators"]
    replayed = _analyze(root, (_age_indicator(),))
    assert replayed.outputs["indicators"].read_bytes() == first
    assert _snapshot(root) == before


def test_analyze_rejects_foreign_analysis_directory_without_modification(
    tmp_path: Path,
) -> None:
    root, _ = _campaign(tmp_path)
    state = root / "analysis"
    state.mkdir()
    note = state / "user-notes.txt"
    note.write_text("do not adopt\n")
    before = _tree_snapshot(root)

    with pytest.raises(ValueError, match="unexpected root content"):
        _analyze(root, (_age_indicator(),))

    assert _tree_snapshot(root) == before
    assert note.read_text() == "do not adopt\n"
    assert not (root / "analysis-generation.json").exists()


def test_analyze_rejects_nonempty_analysis_staging_before_creating_generations(
    tmp_path: Path,
) -> None:
    root, _ = _campaign(tmp_path)
    staging = root / "analysis/staging"
    staging.mkdir(parents=True)
    (staging / "user-work.txt").write_text("do not adopt\n")
    before = _tree_snapshot(root)

    with pytest.raises(ValueError, match="staging must be empty"):
        _analyze(root, (_age_indicator(),))

    assert _tree_snapshot(root) == before
    assert not (root / "analysis/generations").exists()


WORK_FOLDER = "0123456789abcdef" * 2


def _interrupted_staging(root: Path) -> tuple[Path, set[str]]:
    """``analysis/staging`` with the three kinds of leftovers of a killed
    ``analyze``, and their names. The campaign has a published analysis."""

    staging = root / "analysis/staging"
    capture = staging / WORK_FOLDER / "capture"
    capture.mkdir(parents=True)
    (capture / "x").write_text("captured\n")
    (staging / ".t01234567").write_text("half a manifest")
    os.link(root / "analysis-generation.json", staging / ".b01234567")
    return staging, {WORK_FOLDER, ".t01234567", ".b01234567"}


def test_analysis_removes_its_own_leftovers(tmp_path: Path) -> None:
    root, _ = _campaign(tmp_path)
    first = _analyze(root, (_age_indicator(),))
    staging, _ = _interrupted_staging(root)

    again = _analyze(root, (_age_indicator(),))

    assert again.outputs["indicators"] == first.outputs["indicators"]
    assert list(staging.iterdir()) == []
    assert (root / "analysis-generation.json").stat().st_nlink == 1


@pytest.mark.parametrize(
    "kind, name",
    [
        ("symlink", ".t01234568"),
        ("symlink to a folder", "f" * 32),
        ("folder", ".t01234568"),
        ("file", "f" * 32),
        ("linked elsewhere", ".t01234568"),
        ("holds a file linked elsewhere", "f" * 32),
        ("holds a symlink", "f" * 32),
    ],
)
def test_analyze_refuses_and_keeps_foreign_staging_content(
    tmp_path: Path, kind: str, name: str
) -> None:
    """Content that only looks like a leftover: nothing at all is removed."""

    root, _ = _campaign(tmp_path)
    _analyze(root, (_age_indicator(),))
    staging, _ = _interrupted_staging(root)
    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "notes.txt").write_text("do not adopt\n")
    entry = staging / name
    if kind == "symlink":
        make_symlink(entry, mine / "notes.txt")
    elif kind == "symlink to a folder":
        make_symlink(entry, mine, target_is_directory=True)
    elif kind == "file":
        entry.write_text("do not adopt\n")
    elif kind == "linked elsewhere":
        os.link(mine / "notes.txt", entry)
    else:
        entry.mkdir()
        if kind == "holds a file linked elsewhere":
            os.link(mine / "notes.txt", entry / "notes.txt")
        elif kind == "holds a symlink":
            make_symlink(entry / "notes.txt", mine / "notes.txt")
    before = _tree_snapshot(root)

    with pytest.raises(ValueError, match=f"staging must be empty .*/{re.escape(name)} "):
        _analyze(root, (_age_indicator(),))

    assert _tree_snapshot(root) == before
    assert (mine / "notes.txt").read_text() == "do not adopt\n"


def test_staging_content_added_after_the_check_is_never_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = _campaign(tmp_path)
    _analyze(root, (_age_indicator(),))
    staging, _ = _interrupted_staging(root)
    mine = [staging / "my-results", staging / ("e" * 32)]
    check = campaign_folder._owned_tree

    def check_then_add(path: Path) -> bool:
        result = check(path)
        for folder in mine:
            folder.mkdir(exist_ok=True)
            (folder / "x").write_text("do not delete\n")
        return result

    monkeypatch.setattr(campaign_folder, "_owned_tree", check_then_add)
    _analyze(root, (_age_indicator(),))

    assert set(staging.iterdir()) == set(mine)
    assert {(folder / "x").read_text() for folder in mine} == {"do not delete\n"}


def test_staging_leftover_that_changes_after_the_check_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = _campaign(tmp_path)
    _analyze(root, (_age_indicator(),))
    staging, _ = _interrupted_staging(root)
    mine = tmp_path / "notes.txt"
    mine.write_text("do not adopt\n")
    remove = platform.remove_file

    def remove_then_link(path: Path) -> None:
        remove(path)
        if path.name == ".b01234567":
            os.link(mine, staging / WORK_FOLDER / "notes.txt")

    monkeypatch.setattr(platform, "remove_file", remove_then_link)
    with pytest.raises(ValueError, match=f"staging must be empty .*/{WORK_FOLDER} "):
        _analyze(root, (_age_indicator(),))

    assert (staging / WORK_FOLDER / "notes.txt").samefile(mine)
    assert (staging / WORK_FOLDER / "capture" / "x").exists()


def test_analysis_staging_is_only_checked_before_the_lease(tmp_path: Path) -> None:
    """Until the lease is held, every entry may belong to a live analysis."""

    root, _ = _campaign(tmp_path)
    _analyze(root, (_age_indicator(),))
    with AnalysisPublication(root) as live:
        staging, names = _interrupted_staging(root)

        AnalysisPublication(root)

        assert {entry.name for entry in staging.iterdir()} == {live.work.name, *names}


def test_staging_entry_of_a_live_analysis_may_vanish_during_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = _campaign(tmp_path)
    _analyze(root, (_age_indicator(),))
    vanished = root / "analysis/staging" / WORK_FOLDER
    entries = analysis_publication._entries
    monkeypatch.setattr(
        analysis_publication,
        "_entries",
        lambda path: entries(path) + ((vanished,) if path == vanished.parent else ()),
    )

    AnalysisPublication(root)


@pytest.mark.parametrize("name", [WORK_FOLDER, ".t01234567", ".b01234567"])
def test_undeletable_staging_leftover_does_not_fail_the_analysis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    root, _ = _campaign(tmp_path)
    _analyze(root, (_age_indicator(),))
    staging, _ = _interrupted_staging(root)

    def refusing(remove):  # type: ignore[no-untyped-def]
        def call(path: Path) -> None:
            if path.name == name:
                raise PermissionError(f"in use: {path}")
            remove(path)

        return call

    with monkeypatch.context() as patch:
        for function in ("remove_file", "remove_tree"):
            patch.setattr(platform, function, refusing(getattr(platform, function)))
        _analyze(root, (_age_indicator(),))
        assert [entry.name for entry in staging.iterdir()] == [name]

    _analyze(root, (_age_indicator(),))
    assert list(staging.iterdir()) == []


def test_analyze_preflights_existing_analysis_children_before_creating_missing_ones(
    tmp_path: Path,
) -> None:
    root, _ = _campaign(tmp_path)
    state = root / "analysis"
    state.mkdir()
    (state / "generations").write_text("not a directory\n")
    before = _tree_snapshot(root)

    with pytest.raises(ValueError, match="regular non-symlink directory"):
        _analyze(root, (_age_indicator(),))

    assert _tree_snapshot(root) == before
    assert not (state / "staging").exists()


def test_analyze_rejects_foreign_generation_inventory_before_creating_staging(
    tmp_path: Path,
) -> None:
    root, _ = _campaign(tmp_path)
    foreign = root / "analysis/generations/user-data"
    foreign.mkdir(parents=True)
    (foreign / "notes.txt").write_text("do not adopt\n")
    before = _tree_snapshot(root)

    with pytest.raises(ValueError, match="generations contain unexpected content"):
        _analyze(root, (_age_indicator(),))

    assert _tree_snapshot(root) == before
    assert not (root / "analysis/staging").exists()


@pytest.mark.parametrize("name", [".DS_Store", "._indicators.parquet", "Thumbs.db", "Desktop.ini"])
def test_analyze_ignores_os_metadata_files_in_the_campaign_folder(
    tmp_path: Path, name: str
) -> None:
    """Finder and Explorer write these into every folder the user opens."""

    root, run_ids = _campaign(tmp_path)
    first = _analyze(root, (_age_indicator(),))
    generation = Path(first.outputs["indicators"]).parent
    folders = (
        root / "runs",
        root / "archives" / run_ids[0],
        root / "analysis",
        root / "analysis" / "staging",
        root / "analysis" / "generations",
        generation,
    )
    for folder in folders:
        (folder / name).write_bytes(b"\0\0\0\1Bud1")
    manifest = (root / "analysis-generation.json").read_bytes()

    again = _analyze(root, (_age_indicator(),))

    assert again.completed == 2
    assert Path(again.outputs["indicators"]).parent == generation
    assert (root / "analysis-generation.json").read_bytes() == manifest
    for folder in folders:
        assert (folder / name).read_bytes() == b"\0\0\0\1Bud1"
    published = json.loads(manifest)["outputs"]
    assert all(Path(record["path"]).name != name for record in published.values())


@pytest.mark.parametrize(
    ("name", "accepted"),
    [(".DS_Store", True), ("._age.csv", True), ("desktop.ini", True), ("extra.csv", False)],
)
def test_analyze_ignores_os_metadata_written_into_an_archive_during_the_analysis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, accepted: bool
) -> None:
    """Opening archives/<runId>/ in Finder while analyze computes writes a
    .DS_Store there and changes the folder's times; the archive still holds
    the archived files, so the analysis is published. Any other new file stops
    it."""

    root, run_ids = _campaign(tmp_path)
    original = TotalVariationIndicator.compute

    def open_in_finder(self, artifacts: ArtifactSet) -> float:  # type: ignore[no-untyped-def]
        for run_id in run_ids:
            archive = root / "archives" / run_id
            if not (archive / name).exists():
                (archive / name).write_bytes(b"\0\0\0\1Bud1")
                os.utime(archive, ns=(1, 1))
        return original(self, artifacts)

    control_indicator(monkeypatch, open_in_finder)
    if accepted:
        result = _analyze(root, (_age_indicator(),))
        assert result.completed == 2
        for run_id in run_ids:
            assert (root / "archives" / run_id / name).read_bytes() == b"\0\0\0\1Bud1"
    else:
        with pytest.raises(RuntimeError, match="selected analysis archive changed"):
            _analyze(root, (_age_indicator(),))
        assert not (root / "analysis-generation.json").exists()


def test_campaign_snapshot_archive_check_ignores_os_metadata_only(
    tmp_path: Path,
) -> None:
    """check measures disk space against the same captured archives."""

    root, run_ids = _campaign(tmp_path)
    snapshot = CampaignSnapshot.capture(root, root / "plan.parquet", "test")
    archive = root / "archives" / run_ids[0]
    assert all(path.is_file() for path, _ in snapshot.tracked_states)
    (archive / "Thumbs.db").write_bytes(b"Explorer")
    os.utime(archive, ns=(1, 1))

    assert snapshot.archives_unchanged()
    snapshot.verify()

    (archive / "notes.txt").write_bytes(b"mine")
    assert not snapshot.archives_unchanged()
    with pytest.raises(RuntimeError, match="selected analysis archive changed"):
        snapshot.verify()


@pytest.mark.parametrize("kind", ["symlink", "folder"])
def test_analyze_refuses_a_link_or_folder_named_like_os_metadata(
    tmp_path: Path, kind: str
) -> None:
    root, _ = _campaign(tmp_path)
    generation = Path(_analyze(root, (_age_indicator(),)).outputs["indicators"]).parent
    entry = generation / ".DS_Store"
    if kind == "folder":
        entry.mkdir()
    else:
        make_symlink(entry, generation / "indicators.parquet")

    with pytest.raises(ValueError, match="analysis generation has an invalid inventory"):
        _analyze(root, (_age_indicator(),))


def test_manifest_v9_seals_immutable_outputs_and_complete_provenance(
    tmp_path: Path,
) -> None:
    root, _ = _campaign(tmp_path)
    indicator = _age_indicator()

    result = _analyze(root, (indicator,), meta_config_sha256="a" * 64)
    manifest_path = root / "analysis-generation.json"
    manifest = json.loads(manifest_path.read_text())

    assert manifest["version"] == 9
    assert manifest["layout"] == "immutable-generation-v1"
    assert re.fullmatch(r"[0-9a-f]{64}", manifest["generationId"])
    assert manifest["generationPath"] == (
        f"analysis/generations/{manifest['generationId']}"
    )
    assert ".eqasim-sa-analysis/" not in json.dumps(manifest)
    assert result.outputs["indicators"].parent == root / manifest["generationPath"]
    assert set(manifest["outputs"]) == {
        "capturedRunSet",
        "dispersion",
        "governedReport",
        "indicators",
        "levelSummary",
        "outputSummary",
        "varianceShare",
    }
    for record in manifest["outputs"].values():
        relative = Path(record["path"])
        assert not relative.is_absolute() and ".." not in relative.parts
        output = root / relative
        assert output.parent == result.outputs["indicators"].parent
        assert output.stat().st_size == record["size"]
        assert hashlib.sha256(output.read_bytes()).hexdigest() == record["sha256"]
    provenance = manifest["provenance"]
    assert provenance["metaConfigSha256"] == "a" * 64
    assert provenance["plan"]["sha256"] == hashlib.sha256(
        (root / "plan.parquet").read_bytes()
    ).hexdigest()
    assert provenance["plan"]["contextDescriptor"] == scientific_context_descriptor()
    assert re.fullmatch(r"[0-9a-f]{64}", provenance["capturedRunSetSha256"])
    assert set(provenance["dependencies"]) == {
        "SALib",
        "eqasim-sa",
        "eqasim-sa-source",
        "numpy",
        "pyarrow",
        "python",
        "scipy",
    }
    [definition] = provenance["indicators"]
    implementation_sha256 = definition["implementation"]["sha256"]
    assert re.fullmatch(r"[0-9a-f]{64}", implementation_sha256)
    assert definition == {
        "schemaVersion": 1,
        "name": AGE,
        "kind": "builtin",
        "scalarizer": {"name": "tv_distance", "version": 1},
        "artifact": {
            "name": "age",
            "file": "age.csv",
            "separator": ",",
            "classColumn": "class",
            "syntheticColumn": "synthetic",
            "referenceColumns": ["reference"],
        },
        "implementation": {
            "identity": "eqasim_sa.core.indicators:TotalVariationIndicator",
            "sha256": implementation_sha256,
            "version": 1,
        },
    }
    expected_provenance_hash = hashlib.sha256(
        b"eqasim-sa:analysis-provenance:v1\0"
        + json.dumps(
            provenance,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
    ).hexdigest()
    assert manifest["provenanceSha256"] == expected_provenance_hash
    assert manifest["outputs"]["indicators"]["path"] == root_relative(
        root, result.outputs["indicators"]
    )
    assert not (root / "indicators.parquet").exists()


def test_additional_completion_after_capture_is_ignored_until_next_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = _campaign(tmp_path)
    entered, release = threading.Event(), threading.Event()
    results, errors = [], []
    compute = TotalVariationIndicator.compute

    def wait(self, artifacts: ArtifactSet) -> float:  # type: ignore[no-untyped-def]
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        return compute(self, artifacts)

    control_indicator(monkeypatch, wait)

    def run() -> None:
        try:
            results.append(_analyze(root, (_age_indicator(),)))
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    assert entered.wait(5)
    added = "3" * 32
    _write_verified_run(
        root, RunRecord(added, "test", 1, GRID_CONTEXT_HASH, "node", 1.0, {})
    )
    release.set()
    thread.join(5)

    assert not thread.is_alive() and errors == []
    captured = results[0]
    assert captured.completed == captured.runs == 2
    assert set(pq.read_table(captured.outputs["indicators"])["runId"].to_pylist()) == {
        "1" * 32,
        "2" * 32,
    }
    replay = _analyze(root, (_age_indicator(),))
    assert replay.completed == replay.runs == 3
    assert replay.outputs["indicators"] != captured.outputs["indicators"]


def test_selected_archive_mutation_aborts_without_changing_current_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, run_ids = _campaign(tmp_path)
    current = _analyze(root, (_age_indicator(),))
    pointer_before = (root / "analysis-generation.json").read_bytes()
    output_before = current.outputs["indicators"].read_bytes()
    entered, release = threading.Event(), threading.Event()
    errors = []
    compute = TotalVariationIndicator.compute

    def wait(self, artifacts: ArtifactSet) -> float:  # type: ignore[no-untyped-def]
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        return compute(self, artifacts)

    control_indicator(monkeypatch, wait)

    def run() -> None:
        try:
            _analyze(root, (_age_indicator("alternate"),))
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    assert entered.wait(5)
    source = root / "archives" / run_ids[0] / "age.csv"
    source.write_bytes(b"mutated source")
    release.set()
    thread.join(5)

    assert not thread.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], RuntimeError)
    assert "selected analysis source" in str(errors[0])
    assert source.read_bytes() == b"mutated source"
    assert (root / "analysis-generation.json").read_bytes() == pointer_before
    assert current.outputs["indicators"].read_bytes() == output_before

def test_analyze_accepts_partial_campaign_and_empty_result(tmp_path: Path) -> None:
    root, run_ids = _campaign(tmp_path)
    (root / "runs" / f"{run_ids[1]}.parquet").unlink()
    assert _analyze(root, (_age_indicator(),)).runs == 1
    (root / "runs" / f"{run_ids[0]}.parquet").unlink()
    result = _analyze(root, (_age_indicator(),))
    assert result.runs == 0
    assert pq.read_table(result.outputs["indicators"]).num_rows == 0


@pytest.mark.usefixtures("synthetic_indicator")
def test_analyze_writes_replication_dispersion_for_partial_groups(
    tmp_path: Path,
) -> None:
    root = tmp_path / "campaign"
    run_ids = tuple(str(index) * 32 for index in range(1, 5))
    write_parquet_atomic(
        grid_plan_table(
            {
                "designId": [chr(96 + index) * 32 for index in range(1, 6)],
                "method": ["grid"] * 5,
                "role": ["point"] * 5,
                "runId": [*run_ids, run_ids[0]],
                "seed": [11, 12, 13, 11, 11],
                "contextHash": [GRID_CONTEXT_HASH] * 5,
                "rate": [0.1, 0.1, 0.1, 0.2, 0.1],
            }
        ),
        root / "plan.parquet",
    )
    for run_id, seed, rate, value in zip(
        run_ids,
        (11, 12, 13, 11),
        (0.1, 0.1, 0.1, 0.2),
        (-1.0, 1.0, 99.0, 7.0),
        strict=True,
    ):
        write_csv(
            pa.table({"class": ["x"], "synthetic": [value], "reference": [1.0]}),
            root / "archives" / run_id / "age.csv",
        )
        if seed != 13:
            _write_verified_run(
                root,
                RunRecord(run_id, "test", seed, GRID_CONTEXT_HASH, "node", 1.0, {"rate": rate}),
            )
    before = _snapshot(root)

    result = _analyze(root, (_age_indicator(),))

    dispersion = result.outputs["dispersion"]
    assert dispersion.name == "replication-dispersion.parquet"
    schema = pq.ParquetFile(dispersion).schema_arrow
    assert schema.names == [
        "rate",
        "indicator",
        "n",
        "mean",
        "std",
        "cv",
        "ci95_low",
        "ci95_high",
    ]
    assert [field.nullable for field in schema] == [
        True,
        False,
        False,
        False,
        True,
        True,
        True,
        True,
    ]
    parquet = pq.ParquetFile(dispersion)
    assert {
        parquet.metadata.row_group(group).column(column).compression
        for group in range(parquet.metadata.num_row_groups)
        for column in range(parquet.metadata.row_group(group).num_columns)
    } == {"ZSTD"}
    rows = pq.read_table(dispersion).to_pylist()
    assert rows[0]["rate"] == 0.1 and rows[0]["n"] == 2
    assert rows[0]["mean"] == 0.0 and rows[0]["cv"] is None
    assert rows[0]["std"] == math.sqrt(2.0)
    margin = student_t.ppf(0.975, 1) * rows[0]["std"] / math.sqrt(2)
    assert rows[0]["ci95_low"] == pytest.approx(-margin)
    assert rows[0]["ci95_high"] == pytest.approx(margin)
    assert rows[1] == {
        "rate": 0.2,
        "indicator": AGE,
        "n": 1,
        "mean": 7.0,
        "std": None,
        "cv": None,
        "ci95_low": None,
        "ci95_high": None,
    }
    assert _snapshot(root) == before
    first = (result.outputs["indicators"].read_bytes(), dispersion.read_bytes())
    replayed = _analyze(root, (_age_indicator(),))
    assert (replayed.outputs["indicators"].read_bytes(), dispersion.read_bytes()) == first


def _dispersion_rows(root: Path, groups: list[list[float]]) -> list[dict]:
    """Dispersion rows of a grid with one level per group and one seed per value."""

    runs = [
        (level, seed, value)
        for level, values in enumerate(groups)
        for seed, value in enumerate(values)
    ]
    run_ids = [f"{index:032x}" for index in range(len(runs))]
    plan = root / "plan.parquet"
    write_parquet_atomic(
        grid_plan_table(
            {
                "designId": run_ids,
                "method": ["grid"] * len(runs),
                "role": ["point"] * len(runs),
                "runId": run_ids,
                "seed": [seed for _, seed, _ in runs],
                "contextHash": [GRID_CONTEXT_HASH] * len(runs),
                "level": [level for level, _, _ in runs],
            }
        ),
        plan,
    )
    return _dispersion_table(
        plan,
        [(run_id, "x", value) for run_id, (_, _, value) in zip(run_ids, runs)],
    ).to_pylist()


@pytest.mark.parametrize("n", [2, 3, 5])
def test_dispersion_interval_covers_the_mean(tmp_path: Path, n: int) -> None:
    draws = np.random.default_rng(1).normal(size=(4000, n))
    rows = _dispersion_rows(tmp_path, draws.tolist())
    assert [row["n"] for row in rows] == [n] * 4000
    covered = statistics.fmean(row["ci95_low"] <= 0 <= row["ci95_high"] for row in rows)
    assert 0.94 <= covered <= 0.96


def test_dispersion_interval_uses_the_number_of_values_of_its_group(
    tmp_path: Path,
) -> None:
    # A partial campaign can leave a different number of seeds at each level.
    single, three, two, constant = _dispersion_rows(
        tmp_path, [[4.0], [1.0, 2.0, 3.0], [1.0, 3.0], [0.1] * 3]
    )
    assert single["ci95_low"] is None and single["ci95_high"] is None
    # Critical values of the Student table: 4.303 (2 df) and 12.706 (1 df).
    assert three["ci95_high"] - 2 == pytest.approx(4.303 / math.sqrt(3), rel=1e-3)
    assert two["ci95_high"] - 2 == pytest.approx(12.706, rel=1e-3)
    for row in (three, two):
        assert row["mean"] - row["ci95_low"] == pytest.approx(
            row["ci95_high"] - row["mean"]
        )
    assert constant["std"] == 0
    assert constant["ci95_low"] == constant["mean"] == constant["ci95_high"]


@pytest.mark.usefixtures("synthetic_indicator")
def test_discrete_oat_ranking_has_exact_effects_schema_order_and_manifest(
    tmp_path: Path,
) -> None:
    root = _discrete_oat_campaign(tmp_path)

    result = _analyze(
        root, (_age_indicator(),), completeness_threshold=1.0, method="discrete_oat",
        options=DiscreteOATOptions(),
    )

    ranking = result.outputs["sensitivity"]
    assert result.sensitivity_method == "discrete_oat"
    assert ranking.name == "discrete-oat-effects.parquet"
    schema = pq.ParquetFile(ranking).schema_arrow
    assert schema == pa.schema(
        [
            pa.field("indicator", pa.string(), nullable=False),
            pa.field("factor", pa.string(), nullable=False),
            pa.field("rank", pa.int64(), nullable=False),
            pa.field("trajectories", pa.int64(), nullable=False),
            pa.field("replications", pa.int64(), nullable=False),
            pa.field("n", pa.int64(), nullable=False),
            pa.field("mu", pa.float64(), nullable=False),
            pa.field("mu_star", pa.float64(), nullable=False),
            pa.field("sigma", pa.float64()),
            pa.field("seed_std", pa.float64()),
        ]
    )
    rows = pq.read_table(ranking).to_pylist()
    assert [row["factor"] for row in rows] == ["a", "b"]
    assert rows[0] == pytest.approx(
        {
            "indicator": AGE,
            "factor": "a",
            "rank": 1,
            "trajectories": 2,
            "replications": 2,
            "n": 4,
            "mu": 15.0,
            "mu_star": 15.0,
            "sigma": math.sqrt(100 / 3),
            "seed_std": math.sqrt(50),
        }
    )
    assert rows[1] == pytest.approx(
        {
            "indicator": AGE,
            "factor": "b",
            "rank": 2,
            "trajectories": 2,
            "replications": 2,
            "n": 4,
            "mu": -6.0,
            "mu_star": 6.0,
            "sigma": 0.0,
            "seed_std": 0.0,
        }
    )
    manifest = json.loads((root / "analysis-generation.json").read_text())
    assert manifest["version"] == 9
    assert manifest["sensitivityMethod"] == "discrete_oat"
    assert (
        manifest["outputs"]["sensitivity"]["sha256"]
        == __import__("hashlib").sha256(ranking.read_bytes()).hexdigest()
    )


@pytest.mark.parametrize(
    "damage",
    [
        "metadata-extra",
        "metadata-version",
        "factor-order",
        "mixed-domain",
        "context",
        "descriptor",
        "design-format",
        "design-duplicate",
        "too-many",
    ],
)
def test_discrete_oat_ranking_rejects_incoherent_sealed_plan(
    tmp_path: Path, damage: str
) -> None:
    root = _discrete_oat_campaign(tmp_path)
    table = pq.read_table(root / "plan.parquet")
    rows = table.to_pylist()
    metadata = dict(table.schema.metadata)
    design = json.loads(metadata[b"discreteOatDesign"])
    if damage == "metadata-extra":
        metadata[b"extra"] = b"1"
    elif damage == "metadata-version":
        metadata[b"planSchemaVersion"] = b"2"
    elif damage == "factor-order":
        design["factors"].reverse()
    elif damage == "mixed-domain":
        design["factors"][0]["values"][1] = 2.0
    elif damage == "context":
        rows[0]["contextHash"] = "f" * 64
    elif damage == "descriptor":
        metadata[b"contextDescriptor"] = b"{}"
    elif damage == "design-format":
        rows[0]["designId"] = "bad"
    elif damage == "design-duplicate":
        rows[1]["designId"] = rows[0]["designId"]
    elif damage == "too-many":
        design["trajectories"] = 10_000
    if damage in {"factor-order", "mixed-domain", "too-many"}:
        metadata[b"discreteOatDesign"] = json.dumps(
            design, sort_keys=True, separators=(",", ":")
        ).encode()
    table = pa.Table.from_pylist(rows, schema=table.schema.with_metadata(metadata))

    with pytest.raises(
        ValueError, match="Discrete OAT|metadata|context|design|factor|traject"
    ):
        METHODS["discrete_oat"].open(table, None)


@pytest.mark.usefixtures("synthetic_indicator")
def test_discrete_oat_ranking_is_independent_of_plan_and_run_order(tmp_path: Path) -> None:
    root = _discrete_oat_campaign(tmp_path)
    first = _analyze(
        root, (_age_indicator(),), completeness_threshold=1.0, method="discrete_oat",
        options=DiscreteOATOptions(),
    )
    expected = first.outputs["sensitivity"].read_bytes()
    plan = pq.read_table(root / "plan.parquet")
    shuffled = plan.take(pa.array(list(reversed(range(len(plan))))))
    write_parquet_atomic(shuffled, root / "plan.parquet")

    replay = _analyze(
        root, (_age_indicator(),), completeness_threshold=1.0, method="discrete_oat",
        options=DiscreteOATOptions(),
    )

    assert replay.outputs["sensitivity"].read_bytes() == expected


@pytest.mark.usefixtures("synthetic_indicator")
def test_discrete_oat_single_replication_uses_null_sample_statistics(tmp_path: Path) -> None:
    root = _discrete_oat_campaign(tmp_path, (11,))
    result = _analyze(
        root, (_age_indicator(),), completeness_threshold=1.0, method="discrete_oat",
        options=DiscreteOATOptions(),
    )
    rows = pq.read_table(result.outputs["sensitivity"]).to_pylist()
    assert all(row["n"] == 2 and row["sigma"] == 0.0 for row in rows)
    assert all(row["seed_std"] is None for row in rows)


@pytest.mark.parametrize("damage", ["role", "rank", "domain", "run"])
def test_discrete_oat_invalid_structure_preserves_all_previous_outputs(
    tmp_path: Path,
    damage: str,
) -> None:
    root = _discrete_oat_campaign(tmp_path)
    outputs = {
        root / "indicators.parquet": b"old indicators",
        root / "replication-dispersion.parquet": b"old dispersion",
        root / "discrete-oat-effects.parquet": b"old ranking",
        root / "analysis-generation.json": b"old manifest",
    }
    for path, content in outputs.items():
        path.write_bytes(content)
    plan = pq.read_table(root / "plan.parquet")
    rows = plan.to_pylist()
    if damage == "role":
        rows[0]["role"] = "trajectory:bad"
    elif damage == "rank":
        rows[1]["role"] = rows[0]["role"]
    elif damage == "domain":
        rows[1]["a"] = 99
    else:
        rows[0]["runId"] = "f" * 32
    write_parquet_atomic(
        pa.Table.from_pylist(rows, schema=plan.schema), root / "plan.parquet"
    )

    with pytest.raises(
        ValueError, match="Discrete OAT|role|rank|domain|runId|indicator|complet|marker"
    ):
        _analyze(
            root, (_age_indicator(),), completeness_threshold=1.0, method="discrete_oat",
            options=DiscreteOATOptions(),
        )
    assert {path: path.read_bytes() for path in outputs} == outputs


def test_analysis_refuses_grid_discrete_oat_method_mismatch_before_publication(
    tmp_path: Path,
) -> None:
    root, _ = _campaign(tmp_path)
    with pytest.raises(ValueError, match="grid.*discrete_oat"):
        _analyze(
            root,
            (_age_indicator(),),
            method="discrete_oat",
            options=DiscreteOATOptions(),
        )
    assert not (root / "indicators.parquet").exists()

    discrete_oat = _discrete_oat_campaign(tmp_path)
    with pytest.raises(ValueError, match="discrete_oat.*grid"):
        _analyze(
            discrete_oat, (_age_indicator(),), completeness_threshold=1.0, method="grid",
            options=GridOptions(),
        )
    assert not (discrete_oat / "indicators.parquet").exists()


@pytest.mark.parametrize(
    "indicators,seed_role,message",
    [
        ((), "replication", "indicator"),
        ((_age_indicator(),), "factor", "replication"),
    ],
)
def test_discrete_oat_analysis_requires_indicator_and_replication_seed_role(
    tmp_path: Path,
    indicators,
    seed_role: str,
    message: str,  # type: ignore[no-untyped-def]
) -> None:
    root = _discrete_oat_campaign(tmp_path)
    with pytest.raises(ValueError, match=message):
        _analyze(
            root,
            indicators,
            completeness_threshold=1.0,
            method="discrete_oat",
            options=DiscreteOATOptions(),
            seed_role=seed_role,
        )
    assert not (root / "indicators.parquet").exists()


@pytest.mark.usefixtures("synthetic_indicator")
def test_discrete_oat_restores_all_views_if_ranking_publication_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import eqasim_sa.core.analysis_publication as publication_module

    root = _discrete_oat_campaign(tmp_path)
    outputs = {
        root / "indicators.parquet": b"old indicators",
        root / "replication-dispersion.parquet": b"old dispersion",
        root / "discrete-oat-effects.parquet": b"old ranking",
        root / "analysis-generation.json": b"old manifest",
    }
    for path, content in outputs.items():
        path.write_bytes(content)
    real_write = publication_module.write_parquet_exclusive

    def fail_ranking(
        table: pa.Table, destination: Path, *, staging_directory: Path | None = None
    ) -> Path:
        if destination.name == "discrete-oat-effects.parquet":
            raise OSError("injected ranking publication failure")
        return real_write(table, destination, staging_directory=staging_directory)

    monkeypatch.setattr(publication_module, "write_parquet_exclusive", fail_ranking)
    with pytest.raises(OSError, match="injected ranking"):
        _analyze(
            root, (_age_indicator(),), completeness_threshold=1.0, method="discrete_oat",
            options=DiscreteOATOptions(),
        )
    assert {path: path.read_bytes() for path in outputs} == outputs


def test_analysis_publication_rejects_undeclared_roles_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import eqasim_sa.core.analysis_publication as publication_module

    root, _ = _campaign(tmp_path)
    real_publish = publication_module.AnalysisPublication.publish
    written = []

    def inject_undeclared_role(  # type: ignore[no-untyped-def]
        self, outputs, *arguments, **options
    ):
        try:
            return real_publish(
                self,
                {**outputs, "sensitivity": outputs["indicators"]},
                *arguments,
                **options,
            )
        finally:
            written.extend(self.generation_staging.iterdir())

    monkeypatch.setattr(
        publication_module.AnalysisPublication, "publish", inject_undeclared_role
    )
    with pytest.raises(ValueError, match="sensitivity.*grid"):
        _analyze(root, (_age_indicator(),))

    assert written == []
    assert not (root / "analysis-generation.json").exists()


def test_analysis_publication_rejects_owned_role_and_never_overwrites_owned_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import eqasim_sa.core.analysis_publication as publication_module

    root, _ = _campaign(tmp_path)
    real_publish = publication_module.AnalysisPublication.publish

    def inject_reserved_role(  # type: ignore[no-untyped-def]
        self, outputs, *arguments, **options
    ):
        contaminated = dict(outputs)
        contaminated["governedReport"] = b"owned"
        return real_publish(self, contaminated, *arguments, **options)

    monkeypatch.setattr(
        publication_module.AnalysisPublication, "publish", inject_reserved_role
    )
    with pytest.raises(ValueError, match="owns governed"):
        _analyze(root, (_age_indicator(),))

    monkeypatch.setattr(publication_module.AnalysisPublication, "publish", real_publish)

    def precreate_owned_document(  # type: ignore[no-untyped-def]
        self, outputs, *arguments, **options
    ):
        owned = self.generation_staging / "governed-report.json"
        owned.write_bytes(b"foreign")
        return real_publish(self, outputs, *arguments, **options)

    monkeypatch.setattr(
        publication_module.AnalysisPublication,
        "publish",
        precreate_owned_document,
    )
    with pytest.raises(FileExistsError):
        _analyze(root, (_age_indicator(),))


def test_grid_analysis_manifest_records_no_sensitivity_output(
    tmp_path: Path,
) -> None:
    root, _ = _campaign(tmp_path)

    _analyze(root, (_age_indicator(),))

    manifest = json.loads((root / "analysis-generation.json").read_text())
    assert manifest["sensitivityMethod"] is None
    assert "sensitivity" not in manifest["outputs"]


def test_manifest_failure_keeps_previous_pointer_and_leaves_only_immutable_orphan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import eqasim_sa.core.analysis_publication as publication_module
    root, _ = _campaign(tmp_path)
    current = _analyze(root, (_age_indicator(),))
    pointer = (root / "analysis-generation.json").read_bytes()
    stale = root / "discrete-oat-effects.parquet"
    stale.write_bytes(b"stale ranking")
    monkeypatch.setattr(
        publication_module,
        "write_bytes_atomic",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            OSError("injected manifest failure")
        ),
    )

    with pytest.raises(OSError, match="manifest"):
        _analyze(
            root,
            (_age_indicator("alternate"),),
        )
    assert (root / "analysis-generation.json").read_bytes() == pointer
    assert current.outputs["indicators"].is_file()
    assert stale.read_bytes() == b"stale ranking"
    assert not any((root / "analysis/staging").iterdir())
    assert len(tuple((root / "analysis/generations").iterdir())) == 2


def test_manifest_post_replace_fsync_failure_restores_previous_pointer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, _ = _campaign(tmp_path)
    _analyze(root, (_age_indicator(),))
    pointer = root / "analysis-generation.json"
    before = pointer.read_bytes()
    failed = fail_directory_fsync(
        monkeypatch,
        OSError("injected post-replace fsync failure"),
        when=lambda path: path == root and pointer.read_bytes() != before,
    )

    with pytest.raises(OSError, match="post-replace"):
        _analyze(
            root,
            (_age_indicator("alternate"),),
        )

    assert failed()
    assert pointer.read_bytes() == before


def test_manifest_post_replace_fsync_failure_removes_new_pointer_when_none_existed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, _ = _campaign(tmp_path)
    pointer = root / "analysis-generation.json"
    failed = fail_directory_fsync(
        monkeypatch,
        OSError("injected post-replace fsync failure"),
        when=lambda path: path == root and pointer.exists(),
    )

    with pytest.raises(OSError, match="post-replace"):
        _analyze(root, (_age_indicator(),))

    assert failed() and not pointer.exists()


def test_manifest_failed_rollback_raises_distinct_outcome_unknown_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import eqasim_sa.utils.filesystem as durable_module

    root, _ = _campaign(tmp_path)
    _analyze(root, (_age_indicator(),))
    pointer = root / "analysis-generation.json"
    before = pointer.read_bytes()
    real_replace = durable_module.os.replace

    def fail_rollback(source, destination, **options):  # type: ignore[no-untyped-def]
        if re.fullmatch(r"\.b[0-9a-f]{8}", Path(source).name):
            raise OSError("injected rollback failure")
        return real_replace(source, destination, **options)

    fsync_failed = fail_directory_fsync(
        monkeypatch,
        OSError("injected post-replace fsync failure"),
        when=lambda path: path == root and pointer.read_bytes() != before,
    )
    monkeypatch.setattr(durable_module.os, "replace", fail_rollback)

    with pytest.raises(PublicationOutcomeUnknown):
        _analyze(
            root,
            (_age_indicator("alternate"),),
        )

    assert fsync_failed()
    assert tuple((root / "analysis/staging").glob(".b????????"))


def test_generation_rename_failure_keeps_previous_pointer_and_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, _ = _campaign(tmp_path)
    current = _analyze(root, (_age_indicator(),))
    pointer = (root / "analysis-generation.json").read_bytes()
    real_rename = os.rename

    def fail_generation_rename(source, destination):  # type: ignore[no-untyped-def]
        if Path(source).name == "generation":
            raise OSError("injected generation rename failure")
        return real_rename(source, destination)

    monkeypatch.setattr(os, "rename", fail_generation_rename)
    with pytest.raises(OSError, match="generation rename"):
        _analyze(
            root,
            (_age_indicator("alternate"),),
        )

    assert (root / "analysis-generation.json").read_bytes() == pointer
    assert current.outputs["indicators"].is_file()
    assert not any((root / "analysis/staging").iterdir())
    assert tuple((root / "analysis/generations").iterdir()) == (
        current.outputs["indicators"].parent,
    )


@pytest.mark.usefixtures("synthetic_indicator")
def test_discrete_oat_fake_pipeline_end_to_end_deduplicates_runs_and_ranks(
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
    context_hash = hashlib.sha256(
        b"eqasim-sa:context:v3\0"
        + json.dumps(descriptor, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    design = DiscreteOATDesign(
        {"config": {"a": 0}},
        {"a": [0, 1]},
        (7,),
        context_hash,
        descriptor,
        root,
        trajectories=2,
        design_seed=7,
    )
    planned = build_plan(design)
    specs = load_run_specs(root / "plan.parquet", design, "test")

    results = [execute_run(spec, FakeSimulator(), root, workdir) for spec in specs]
    # The fake pipeline writes one row: its "value" cell is the OAT output.
    indicator = scientific_indicator(
        "population", "seed", class_column="person_id", synthetic_column="value"
    )
    analyzed = _analyze(
        root,
        (indicator,),
        completeness_threshold=1.0,
        method="discrete_oat",
        options=DiscreteOATOptions(),
    )

    assert planned.design_positions == 4 and planned.unique_runs == len(specs) == 2
    assert all(result.status == "completed" for result in results)
    ranking = pq.read_table(analyzed.outputs["sensitivity"]).to_pylist()
    assert len(ranking) == 1 and ranking[0]["factor"] == "a" and ranking[0]["n"] == 2


def test_analyze_keeps_previous_commit_if_dispersion_writer_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import eqasim_sa.core.analysis_publication as publication_module

    root, _ = _campaign(tmp_path)
    indicators = root / "indicators.parquet"
    dispersion = root / "replication-dispersion.parquet"
    indicators.write_bytes(b"old indicators")
    dispersion.write_bytes(b"old dispersion")
    real_write = publication_module.write_parquet_exclusive

    def fail_second(
        table: pa.Table, destination: Path, *, staging_directory: Path | None = None
    ) -> Path:
        if destination.name == dispersion.name:
            raise OSError("injected dispersion publication failure")
        return real_write(table, destination, staging_directory=staging_directory)

    monkeypatch.setattr(publication_module, "write_parquet_exclusive", fail_second)
    with pytest.raises(OSError, match="injected dispersion"):
        _analyze(root, (_age_indicator(),))
    assert indicators.read_bytes() == b"old indicators"
    assert dispersion.read_bytes() == b"old dispersion"


def test_seed_factor_produces_no_replication_dispersion(tmp_path: Path) -> None:
    root, _ = _campaign(tmp_path)
    result = _analyze(root, (_age_indicator(),), seed_role="factor")
    assert result.outputs.get("dispersion") is None
    assert not (root / "replication-dispersion.parquet").exists()


def test_missing_artifact_names_run_indicator_and_preserves_previous(
    tmp_path: Path,
) -> None:
    root, run_ids = _campaign(tmp_path)
    output = root / "indicators.parquet"
    output.write_bytes(b"previous")
    before = _snapshot(root)
    (root / "archives" / run_ids[0] / "age.csv").unlink()
    after_removal = _snapshot(root)

    with pytest.raises(
        ValueError,
        match=rf"invalid completion marker.*{run_ids[0]}.*artifact manifest",
    ):
        _analyze(root, (_age_indicator(),))

    assert output.read_bytes() == b"previous"
    assert _snapshot(root) == after_removal
    assert set(before) - set(after_removal) == {f"archives/{run_ids[0]}/age.csv"}
    assert not tuple(root.glob(".t????????"))


def test_cli_analyze_uses_injected_core_path_without_simulation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    meta = cli_project(tmp_path, monkeypatch, "meta") / "meta.yml"
    meta.write_text("test", encoding="utf-8")
    called = []

    def factory(path: Path) -> dict:
        called.append(path)
        return {
            "status": "completed",
            "outputs": {
                "indicators": "campaign/indicators.parquet",
                "dispersion": "campaign/replication-dispersion.parquet",
                "sensitivity": "campaign/discrete-oat-effects.parquet",
            },
            "runs": 2,
            "indicators": 1,
            "values": 2,
            "sensitivityMethod": "discrete_oat",
            "error": None,
        }

    monkeypatch.setattr(
        "sys.argv", ["eqasim-sa", "analyze", "meta"]
    )
    assert dispatch(ForbiddenSimulator(), object(), analyze_factory=factory) == 0
    assert called == [meta]
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "completed"
    assert payload["sensitivityMethod"] == "discrete_oat"


def test_adapter_preflights_current_plan_and_uses_committed_generation_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = _campaign(tmp_path)
    plan_before = (root / "plan.parquet").read_bytes()
    meta = type(
        "Meta",
        (),
        {
            "campaign_root": root,
            "campaign": "test",
            "indicators": (_age_indicator(),),
            "seed_role": "replication",
            "method": "grid",
            "method_config": MethodConfig(None, GridOptions()),
            "completeness_threshold": 0.0,
        },
    )()
    monkeypatch.setattr(
        "eqasim_sa.adapters.application.load_meta_config", lambda path, **kwargs: meta
    )
    design, validated = object(), []
    monkeypatch.setattr("eqasim_sa.adapters.application._design", lambda current: design)
    monkeypatch.setattr(
        "eqasim_sa.adapters.application.load_run_specs",
        lambda *args: validated.append(args),
    )
    payload = analyze_from_meta_config(tmp_path / "changed-meta.yml")
    assert payload["values"] == 2
    # The payload reports a native path: compare its components, not separators.
    dispersion = Path(payload["outputs"]["dispersion"])
    assert dispersion.name == "replication-dispersion.parquet"
    assert dispersion.parent.parent.parts[-2:] == ("analysis", "generations")
    assert payload["sensitivityMethod"] is None and "sensitivity" not in payload["outputs"]
    assert payload | {} == {
        **payload,
        "completionRate": 2 / 3,
        "expected": 3,
        "completed": 2,
        "missing": 1,
        "failed": 0,
    }
    assert validated == [(root / "plan.parquet", design, "test")]
    assert (root / "plan.parquet").read_bytes() == plan_before


def test_analyze_rejects_invalid_completion_marker_without_publication(
    tmp_path: Path,
) -> None:
    root, run_ids = _campaign(tmp_path)
    marker = root / "runs" / f"{run_ids[0]}.parquet"
    pq.write_table(pa.table({"runId": [run_ids[0]], "status": ["completed"]}), marker)

    with pytest.raises(ValueError, match="invalid completion marker"):
        _analyze(root, (_age_indicator(),))

    assert not (root / "indicators.parquet").exists()


def test_analyze_rejects_foreign_and_full_contract_invalid_markers(
    tmp_path: Path,
) -> None:
    root, run_ids = _campaign(tmp_path)
    marker = root / "runs" / f"{run_ids[0]}.parquet"
    table = pq.read_table(marker).set_column(
        pq.read_table(marker).schema.get_field_index("contextHash"),
        "contextHash",
        pa.array(["wrong"]),
    )
    pq.write_table(table, marker, compression="zstd")
    with pytest.raises(ValueError, match="invalid completion marker.*context"):
        _analyze(root, (_age_indicator(),))

    marker.unlink()
    _write_verified_run(
        root, RunRecord(run_ids[0], "test", 1, GRID_CONTEXT_HASH, "node", 1.0, {})
    )
    write_parquet_atomic(
        pa.table({"runId": ["f" * 32], "status": ["completed"]}),
        root / "runs" / ("f" * 32 + ".parquet"),
    )
    with pytest.raises(ValueError, match="invalid completion marker names.*ffffffff"):
        _analyze(root, (_age_indicator(),))


def test_indicator_requires_declared_artifact(
    tmp_path: Path,
) -> None:
    root, run_ids = _campaign(tmp_path)
    indicator = scientific_indicator("missing")
    with pytest.raises(
        ValueError,
        match=rf"run {run_ids[0]}.*tv_distance\(missing, ref=reference\)"
        r".*output 'missing' is not available",
    ):
        _analyze(root, (indicator,))


def test_indicator_receives_read_only_copy_and_source_mutation_aborts_without_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = _campaign(tmp_path)
    output = root / "indicators.parquet"
    output.write_bytes(b"previous")
    with pytest.raises(RuntimeError, match="selected analysis source changed"):
        _analyze(root, (_mutating_indicator(root, monkeypatch),))
    assert (root / "plan.parquet").read_bytes() == b"damaged plan"
    assert output.read_bytes() == b"damaged previous"
    assert (root / "runs" / ("f" * 32 + ".parquet")).read_bytes() == b"foreign"
    assert not (root / "analysis-generation.json").exists()


def test_analyze_rejects_duplicate_resolved_names_and_identities(
    tmp_path: Path,
) -> None:
    root, _ = _campaign(tmp_path)
    duplicate = (_age_indicator(), _age_indicator())
    with pytest.raises(ValueError, match=r"duplicate indicator name.*tv_distance\(age, ref=reference\)"):
        _analyze(root, duplicate)


def test_completeness_boundary_failures_duplicates_and_rate_report(
    tmp_path: Path,
) -> None:
    root, run_ids = _campaign(tmp_path)
    plan = pq.read_table(root / "plan.parquet")
    duplicate = plan.slice(0, 1).set_column(
        0, "designId", pa.array(["a" * 32])
    )
    write_parquet_atomic(
        pa.concat_tables((plan, duplicate)), root / "plan.parquet"
    )
    (root / "runs" / f"{run_ids[1]}.parquet").unlink()
    failed = "3" * 32
    log = root / "logs" / f"{failed}.log"
    log.parent.mkdir()
    log.write_text("pipeline failed\n")
    (root / "logs" / "foreign.log").write_text("ignored\n")
    (root / "logs" / f"{run_ids[0]}.log").write_text("stale failure\n")

    with pytest.raises(ValueError, match=r"missing=1.*failed=1"):
        _analyze(root, (_age_indicator(),), completeness_threshold=0.34)
    result = _analyze(root, (_age_indicator(),), completeness_threshold=1 / 3)
    assert (result.expected, result.completed, result.missing, result.failed) == (
        3,
        1,
        1,
        1,
    )
    assert result.completion_rate == pytest.approx(1 / 3)
    assert result.inference_status == "incomplete_noninferential"
    manifest = json.loads((root / "analysis-generation.json").read_text())
    assert manifest | {} == {
        **manifest,
        "completionRate": result.completion_rate,
        "expected": 3,
        "completed": 1,
        "missing": 1,
        "failed": 1,
    }


def test_completeness_refusal_calls_no_indicator_and_preserves_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, run_ids = _campaign(tmp_path)
    (root / "runs" / f"{run_ids[1]}.parquet").unlink()
    outputs = {
        root / "indicators.parquet": b"old indicators",
        root / "replication-dispersion.parquet": b"old dispersion",
        root / "analysis-generation.json": b"old generation",
    }
    for path, content in outputs.items():
        path.write_bytes(content)
    before = _tree_snapshot(root)

    def forbidden(self, artifacts: ArtifactSet) -> float:  # type: ignore[no-untyped-def]
        raise AssertionError("indicator called")

    control_indicator(monkeypatch, forbidden)
    with pytest.raises(ValueError, match=r"missing=2.*failed=0"):
        analyze(
            root,
            (_age_indicator(),),
            campaign="test",
            completeness_threshold=0.5,
            method="grid",
            options=GridOptions(),
        )
    assert _tree_snapshot(root) == before
    assert not (root / "analysis").exists()
    assert {path: path.read_bytes() for path in outputs} == outputs


@pytest.mark.parametrize("kind", ["empty", "symlink", "directory"])
def test_expected_invalid_failure_log_is_rejected(tmp_path: Path, kind: str) -> None:
    root, run_ids = _campaign(tmp_path)
    (root / "runs" / f"{run_ids[1]}.parquet").unlink()
    log = root / "logs" / f"{run_ids[1]}.log"
    log.parent.mkdir()
    if kind == "empty":
        log.write_bytes(b"")
    elif kind == "symlink":
        make_symlink(log, root / "plan.parquet")
    else:
        log.mkdir()
    with pytest.raises(ValueError, match=rf"invalid failure log.*{run_ids[1]}"):
        _analyze(root, completeness_threshold=0.0)


def test_zero_threshold_accepts_no_completed_runs_but_empty_plan_is_rejected(
    tmp_path: Path,
) -> None:
    root, run_ids = _campaign(tmp_path)
    for run_id in run_ids:
        (root / "runs" / f"{run_id}.parquet").unlink()
    result = _analyze(root, completeness_threshold=0.0)
    assert (result.expected, result.completed, result.completion_rate) == (3, 0, 0.0)
    assert pq.read_table(result.outputs["indicators"]).num_rows == 0

    empty = tmp_path / "empty"
    table = pq.read_table(root / "plan.parquet").slice(0, 0)
    write_parquet_atomic(table, empty / "plan.parquet")
    with pytest.raises(ValueError, match="no expected runs"):
        _analyze(empty, completeness_threshold=0.0)


def _hold_analysis(root: str, entered, release) -> None:  # type: ignore[no-untyped-def]
    # Runs in a spawned child process, which owns its own class object.
    def wait_for_release(self, artifacts: ArtifactSet) -> float:  # type: ignore[no-untyped-def]
        entered.set()
        release.wait(5)
        return 1.0

    TotalVariationIndicator.compute = wait_for_release  # type: ignore[method-assign]
    analyze(
        Path(root),
        (_age_indicator(),),
        campaign="test",
        completeness_threshold=0.0,
        method="grid",
        options=GridOptions(),
    )


def test_analyze_serializes_concurrent_publications(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Spawned children unpickle targets by module name (tests.test_analyze);
    # they inherit sys.path from the parent.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    root, _ = _campaign(tmp_path)
    context = multiprocessing.get_context("spawn")
    entered, release = context.Event(), context.Event()
    process = context.Process(target=_hold_analysis, args=(str(root), entered, release))
    process.start()
    assert entered.wait(5)
    started = time.monotonic()

    second = context.Process(
        target=analyze,
        args=(root, (_age_indicator(),)),
        kwargs={
            "campaign": "test",
            "completeness_threshold": 0.0,
            "method": "grid",
            "options": GridOptions(),
        },
    )
    second.start()
    time.sleep(0.2)
    assert second.is_alive()
    release.set()
    process.join(5)
    second.join(5)
    assert process.exitcode == second.exitcode == 0
    assert time.monotonic() - started >= 0.2


def test_cli_analyze_reports_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_project(tmp_path, monkeypatch, "meta")
    monkeypatch.setattr("sys.argv", ["eqasim-sa", "analyze", "meta.yml"])
    status = dispatch(
        None,
        None,
        analyze_factory=lambda path: (_ for _ in ()).throw(ValueError("missing age")),
    )
    assert status == 1
    assert json.loads(capsys.readouterr().out) == {
        "status": "failed",
        "outputs": {},
        "runs": 0,
        "indicators": 0,
        "values": 0,
        "completionRate": None,
        "expected": 0,
        "completed": 0,
        "missing": 0,
        "failed": 0,
        "sensitivityMethod": None,
        "inferenceStatus": None,
        "analyses": {},
        "warnings": [],
        "error": "missing age",
    }


def test_cli_analyze_passes_descriptive_only_explicitly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configs = cli_project(tmp_path, monkeypatch, "meta")
    monkeypatch.setattr(
        "sys.argv", ["eqasim-sa", "analyze", "meta", "--descriptive-only"]
    )
    seen = {}

    def factory(path: Path, *, descriptive_only: bool = False) -> dict:
        seen.update(path=path, descriptive_only=descriptive_only)
        return {"status": "completed"}

    assert dispatch(None, None, analyze_factory=factory) == 0
    assert seen == {"path": configs / "meta.yml", "descriptive_only": True}
    assert json.loads(capsys.readouterr().out) == {"status": "completed"}


def test_cli_analyze_reports_complete_keyboard_interrupt_payload_and_returns_130(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli_project(tmp_path, monkeypatch, "meta")
    monkeypatch.setattr(
        "sys.argv", ["eqasim-sa", "analyze", "meta"]
    )
    status = dispatch(
        None,
        None,
        analyze_factory=lambda path: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    assert status == 130
    assert json.loads(capsys.readouterr().out) == {
        "status": "failed",
        "outputs": {},
        "runs": 0,
        "indicators": 0,
        "values": 0,
        "completionRate": None,
        "expected": 0,
        "completed": 0,
        "missing": 0,
        "failed": 0,
        "sensitivityMethod": None,
        "inferenceStatus": None,
        "analyses": {},
        "warnings": [],
        "error": "KeyboardInterrupt",
    }


def test_analyze_adapter_passes_requested_method_and_exposes_sensitivity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "campaign"
    seen = {}
    meta = SimpleNamespace(
        campaign_root=root,
        indicators=(),
        campaign="demo",
        completeness_threshold=1.0,
        seed_role="replication",
        method="discrete_oat",
        method_config=MethodConfig(None, DiscreteOATOptions()),
    )
    result = SimpleNamespace(
        outputs={
            "indicators": root / "indicators.parquet",
            "dispersion": root / "replication-dispersion.parquet",
            "sensitivity": root / "discrete-oat-effects.parquet",
        },
        sensitivity_method="discrete_oat",
        runs=2,
        indicators=1,
        values=2,
        completion_rate=1.0,
        expected=2,
        completed=2,
        missing=0,
        failed=0,
    )
    monkeypatch.setattr(
        "eqasim_sa.adapters.application.load_meta_config", lambda path, **kwargs: meta
    )
    monkeypatch.setattr("eqasim_sa.adapters.application._design", lambda current: object())
    monkeypatch.setattr(
        "eqasim_sa.adapters.application.load_run_specs", lambda *args: ()
    )

    def capture(*args, **kwargs):  # type: ignore[no-untyped-def]
        seen.update(kwargs)
        return result

    monkeypatch.setattr("eqasim_sa.adapters.application.analyze", capture)
    payload = analyze_from_meta_config(Path("meta.yml"))

    assert seen["method"] == "discrete_oat"
    assert payload["outputs"]["dispersion"] == str(result.outputs["dispersion"])
    assert payload["sensitivityMethod"] == "discrete_oat"
    assert payload["outputs"]["sensitivity"] == str(result.outputs["sensitivity"])


def test_analyze_adapter_requires_boolean_descriptive_mode() -> None:
    with pytest.raises(TypeError, match="descriptive_only must be a bool"):
        analyze_from_meta_config(Path("meta.yml"), descriptive_only=1)  # type: ignore[arg-type]


def test_analyze_adapter_passes_sobol_bootstrap_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, seen = tmp_path / "campaign", {}
    meta = SimpleNamespace(
        campaign_root=root,
        indicators=(),
        campaign="demo",
        completeness_threshold=1.0,
        seed_role="factor",
        method="sobol",
        method_config=MethodConfig(None, SobolOptions(999, 0.95)),
    )
    result = SimpleNamespace(
        outputs={
            "indicators": root / "indicators.parquet",
            "sensitivity": root / "sobol-indices.parquet",
        },
        sensitivity_method="sobol",
        runs=1,
        indicators=1,
        values=1,
        completion_rate=1.0,
        expected=1,
        completed=1,
        missing=0,
        failed=0,
    )
    monkeypatch.setattr(
        "eqasim_sa.adapters.application.load_meta_config", lambda path, **kwargs: meta
    )
    monkeypatch.setattr("eqasim_sa.adapters.application._design", lambda current: object())
    monkeypatch.setattr(
        "eqasim_sa.adapters.application.load_run_specs", lambda *args: ()
    )
    monkeypatch.setattr(
        "eqasim_sa.adapters.application.analyze",
        lambda *args, **kwargs: seen.update(kwargs) or result,
    )
    payload = analyze_from_meta_config(Path("meta.yml"))
    assert seen["options"] == SobolOptions(999, 0.95)
    assert "dispersion" not in payload["outputs"]
    assert payload["sensitivityMethod"] == "sobol"
    assert payload["outputs"]["sensitivity"] == str(root / "sobol-indices.parquet")


def _grid_with_factor(tmp_path: Path) -> Path:
    root = tmp_path / "grid-factor"
    run_ids = [f"{i:032x}" for i in range(1, 5)]
    levels = [0, 0, 1, 1]
    write_parquet_atomic(
        grid_plan_table(
            {
                "designId": [f"{i:032x}" for i in range(11, 15)],
                "method": ["grid"] * 4,
                "role": ["point"] * 4,
                "runId": run_ids,
                "seed": [1, 2, 1, 2],
                "contextHash": [GRID_CONTEXT_HASH] * 4,
                "a": levels,
            }
        ),
        root / "plan.parquet",
    )
    for index, (run_id, level) in enumerate(zip(run_ids, levels)):
        write_csv(
            pa.table({"synthetic": [float(level) + index / 10]}),
            root / "archives" / run_id / "age.csv",
        )
        _write_verified_run(
            root,
            RunRecord(
                run_id, "test", 1 + index % 2, GRID_CONTEXT_HASH, "node", 1.0,
                {"a": level},
            ),
        )
    return root


def _published_level_tables(root: Path, result) -> tuple[list, list]:
    manifest = json.loads((root / "analysis-generation.json").read_text())
    outputs = manifest["outputs"]
    paths = {}
    for role, name in (
        ("levelSummary", "level-summary.parquet"),
        ("varianceShare", "factor-variance-share.parquet"),
    ):
        path = root / outputs[role]["path"]
        assert path.name == name
        assert outputs[role]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        paths[role] = pq.read_table(path).to_pylist()
    return paths["levelSummary"], paths["varianceShare"]


@pytest.mark.usefixtures("synthetic_indicator")
@pytest.mark.parametrize("method", ["grid", "sobol", "multiscramble_sobol"])
def test_analysis_publishes_level_tables(tmp_path: Path, method: str) -> None:
    kwargs: dict = {"completeness_threshold": 1.0, "method": method}
    if method == "grid":
        root = _grid_with_factor(tmp_path)
    elif method == "sobol":
        root = _sobol_campaign(tmp_path)
        kwargs.update(seed_role="factor", options=SobolOptions(31, 0.9))
    else:
        design = multiscramble_design(tmp_path / "ms-levels")
        build_plan(design)
        root = design.campaign_root
        for run_id, row in {
            r["runId"]: r for r in pq.read_table(root / "plan.parquet").to_pylist()
        }.items():
            value = float(row["a"] + row["seed"] / 10 + row["a"] * row["seed"] / 20)
            write_csv(pa.table({"synthetic": [value]}), root / "archives" / run_id / "age.csv")
            _write_verified_run(
                root,
                RunRecord(
                    run_id, "test", row["seed"], design.context_hash, "node", 1.0,
                    {"a": row["a"]},
                ),
                execution_evidence(design.context_hash),
            )
        kwargs.update(seed_role="factor", options=design_options(design))
    result = _analyze(root, (_age_indicator(),), **kwargs)
    summary, shares = _published_level_tables(root, result)
    assert summary and {r["factor"] for r in summary} >= {"a"}
    assert {r["factor"] for r in shares} >= {"a"}
    ci = [(r["eta2"], r["eta2_ci_low"], r["eta2_ci_high"]) for r in shares]
    if method == "sobol":
        assert any(
            eta2 is not None and low is not None and high is not None
            for eta2, low, high in ci
        )
        assert all((eta2 is None) or (low is None) == (high is None) for eta2, low, high in ci)
    else:
        assert all(low is None and high is None for _, low, high in ci)


@pytest.mark.usefixtures("synthetic_indicator")
@pytest.mark.parametrize("method", ["canonical_morris", "discrete_oat"])
def test_morris_and_oat_publish_no_level_tables(tmp_path: Path, method: str) -> None:
    if method == "canonical_morris":
        # Imported here: that module imports this one.
        from tests.test_canonical_morris_analyze import _completed_campaign

        design, indicator = _completed_campaign(tmp_path)
        root = design.campaign_root
        _analyze(
            root,
            (indicator,),
            completeness_threshold=1.0,
            method="canonical_morris",
            options=design_options(design),
        )
    else:
        root = _discrete_oat_campaign(tmp_path)
        _analyze(
            root, (_age_indicator(),), completeness_threshold=1.0, method="discrete_oat",
            options=DiscreteOATOptions(),
        )
    outputs = json.loads((root / "analysis-generation.json").read_text())["outputs"]
    assert "sensitivity" in outputs
    assert "levelSummary" not in outputs and "varianceShare" not in outputs
