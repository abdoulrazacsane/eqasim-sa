"""The ``canonical_morris`` method behind its interface."""

import copy
import json
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import eqasim_sa.core.analyze as analyze_module
import eqasim_sa.core.methods.canonical_morris as morris_module
import eqasim_sa.core.methods.canonical_morris_plan as morris_plan_module
import eqasim_sa.core.sensitivity as sensitivity_module
from eqasim_sa.core.methods.common import design_id
from eqasim_sa.core.methods.method import Position, SettingError
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.plan import build_plan
from eqasim_sa.utils.arrow import read_parquet
from tests.method_helpers import (
    ENGINE,
    GRID_REFUSALS,
    MORRIS_ANALYSIS,
    MORRIS_CHECKPOINTS,
    MORRIS_POSITION,
    MORRIS_TOP_K,
    NO_FACTOR,
    OPTIONS,
    STRUCTURED,
    Tamper,
    _analyze,
    _b,
    _canonical_morris,
    _column,
    _completed_campaign,
    _first,
    _install_salib,
    _merge_runs,
    _open,
    _published,
    _resealed,
    _sealed,
    _swap,
)
from tests.test_canonical_morris_plan import canonical_design


def _morris_contract(change: Callable[[dict], object]) -> dict:
    contract = copy.deepcopy(canonical_design(Path("unused")).scientific_contract)
    change(contract)
    return {"scientific_contract": contract}


def _morris_distributions(**changes: object) -> dict:
    """Change the distribution of the factor ``a``."""

    original = canonical_design(Path("unused"))
    distributions = copy.deepcopy(original.distributions)
    distributions["a"].update(changes)
    return {
        "distributions": distributions, "scientific_contract": original.scientific_contract
    }


MORRIS_LEVELS = (
    "levels must be an even integer greater than or equal to 4 and at most 1024"
)
MORRIS_TRAJECTORIES = "trajectories must be an integer at least 2"
MORRIS_CANDIDATES = (
    "candidate_trajectories must be an integer strictly greater than trajectories "
    "and at most 500"
)
MORRIS_UNIVERSE = "candidate_trajectories exceeds canonical candidate count 32"
MORRIS_BUDGET = (
    "canonical Morris candidate selection exceeds the deterministic "
    "distance-computation budget"
)
MORRIS_WORK = (
    "canonical Morris bootstrap work exceeds the operational safe cap of 50000000 work cells"
)


# What planning says about one mistake, whichever check finds it.
PLANNING_REFUSALS: dict[str, tuple[Callable, dict, type[Exception], str]] = {
    "morris-no-factor": (canonical_design, {"factors": {}}, ValueError, NO_FACTOR),
    "morris-structured": (
        canonical_design,
        STRUCTURED,
        ValueError,
        "canonical_morris does not support structured factors",
    ),
    "morris-one-level": (
        canonical_design, _b(1), ValueError, "factor 'b' needs two or more values"
    ),
    "morris-equal-levels": (
        canonical_design, _b(1, 1), ValueError, "factor 'b' values must be distinct"
    ),
    "morris-levels": (canonical_design, {"levels": 5}, SettingError, MORRIS_LEVELS),
    "morris-levels-type": (canonical_design, {"levels": 4.0}, SettingError, MORRIS_LEVELS),
    "morris-levels-odd-above-cap": (
        canonical_design, {"levels": 1025}, SettingError, MORRIS_LEVELS
    ),
    "morris-levels-above-cap": (
        canonical_design, {"levels": 1026}, SettingError, MORRIS_LEVELS
    ),
    "morris-levels-huge": (canonical_design, {"levels": 2**64}, SettingError, MORRIS_LEVELS),
    "morris-trajectories": (
        canonical_design, {"trajectories": 1}, SettingError, MORRIS_TRAJECTORIES
    ),
    "morris-trajectories-type": (
        canonical_design, {"trajectories": 3.0}, SettingError, MORRIS_TRAJECTORIES
    ),
    # Beyond the candidates too: the caps come first.
    "morris-cap": (
        canonical_design,
        {
            "trajectories": 400,
            "candidate_trajectories": 500,
            "seeds": tuple(range(1000)),
        },
        ValueError,
        "canonical_morris allocation exceeds the safe cap of 1000000 design positions",
    ),
    "morris-cells": (
        canonical_design,
        {
            "factors": {f"f{index}": [0, 1] for index in range(20)},
            "trajectories": 400,
            "candidate_trajectories": 500,
            "seeds": tuple(range(110)),
        },
        ValueError,
        "canonical_morris allocation exceeds the safe cap of 20000000 table cells",
    ),
    "morris-candidates": (
        canonical_design, {"candidate_trajectories": 3}, SettingError, MORRIS_CANDIDATES
    ),
    "morris-candidates-type": (
        canonical_design, {"candidate_trajectories": 12.0}, SettingError, MORRIS_CANDIDATES
    ),
    "morris-candidates-universe": (
        canonical_design, {"candidate_trajectories": 33}, SettingError, MORRIS_UNIVERSE
    ),
    "morris-distances": (
        canonical_design,
        {
            "factors": {f"f{index}": [0, 1] for index in range(10)},
            "candidate_trajectories": 500,
        },
        ValueError,
        MORRIS_BUDGET,
    ),
    "morris-design-seed": (
        canonical_design,
        {"design_seed": 2**63},
        SettingError,
        "design_seed must be a signed int64",
    ),
    "morris-distributions": (
        canonical_design,
        {**_morris_contract(dict), "distributions": {}},
        ValueError,
        "distributions must exactly match canonical Morris factors",
    ),
    "morris-distribution-keys": (
        canonical_design,
        _morris_distributions(extra=1),
        ValueError,
        "distribution for factor 'a' has invalid keys",
    ),
    "morris-distribution-family": (
        canonical_design,
        _morris_distributions(family="normal"),
        ValueError,
        "distribution for factor 'a' must be discrete_uniform/identity with provenance",
    ),
    "morris-contract-type": (
        canonical_design,
        {"scientific_contract": []},
        TypeError,
        "scientific_contract must be a mapping",
    ),
    "morris-contract-objective": (
        canonical_design,
        _morris_contract(lambda contract: contract["charter"]["decision"].update(objective="fp")),
        ValueError,
        "scientific_contract decision objective must be screening",
    ),
    "morris-contract-software": (
        canonical_design,
        _morris_contract(lambda contract: contract["software"].update(eqasimSaVersion="0.0")),
        ValueError,
        "scientific contract software version does not match the plan context descriptor",
    ),
    "morris-contract-target": (
        canonical_design,
        _morris_contract(
            lambda contract: contract["charter"].update(
                stochastic={
                    "target": "finite_seed_factor",
                    "random_source": "simulator_seed",
                    "intrinsic_variance": "not_identified",
                    "common_random_numbers": "none",
                    "support_interpretation": "declared_finite_nuisance",
                }
            )
        ),
        ValueError,
        "canonical Morris scientific_contract requires conditional_mean",
    ),
    "morris-pilot-seeds": (
        canonical_design,
        {"seeds": (41,)},
        ValueError,
        "canonical_morris pilot replication seed count must be at least minimum_replications",
    ),
    "morris-production-seeds": (
        canonical_design,
        _morris_contract(
            lambda contract: contract["charter"]["stochastic"]["allocation"].update(
                phase="production", selected_replications=3, provenance="Pilot campaign"
            )
        ),
        ValueError,
        "canonical_morris production replication seed count must equal selected_replications",
    ),
    "morris-resamples": (
        canonical_design,
        {"bootstrap_resamples": 99},
        SettingError,
        "bootstrap_resamples must be a signed-int64 integer between 100 "
        "and the operational safe cap 100000",
    ),
    "morris-confidence": (
        canonical_design,
        {"confidence_level": 1.0},
        SettingError,
        "confidence_level must be a finite float in (0,1)",
    ),
    "morris-checkpoints": (
        canonical_design,
        {"convergence_checkpoints": (2,)},
        SettingError,
        MORRIS_CHECKPOINTS,
    ),
    "morris-top-k": (canonical_design, {"screening_top_k": 3}, SettingError, MORRIS_TOP_K),
    "morris-work": (
        canonical_design,
        {"bootstrap_resamples": 100_000, "seeds": tuple(range(50))},
        ValueError,
        MORRIS_WORK,
    ),
    "morris-stopping": (
        canonical_design,
        {"convergence_checkpoints": (3,)},
        ValueError,
        "canonical_morris stopping consecutive_checks must be at most 0 for 1 checkpoints",
    ),
    "morris-budget": (
        canonical_design,
        _morris_contract(lambda contract: contract["charter"]["budget"].update(maximum_runs=19)),
        ValueError,
        "canonical Morris design positions 18 exceed scientific execution budget 17",
    ),
}


@pytest.mark.parametrize("case", PLANNING_REFUSALS)
def test_planning_names_the_mistake(case: str, tmp_path: Path) -> None:
    factory, changes, kind, message = PLANNING_REFUSALS[case]
    current = factory(tmp_path / "campaign", **changes)

    with pytest.raises(kind) as caught:
        build_plan(current)

    assert type(caught.value) is kind and str(caught.value) == message
    assert not (tmp_path / "campaign").exists()


def test_planning_accepts_1024_levels_and_opens_the_plan(tmp_path: Path) -> None:
    root = tmp_path / "campaign"
    build_plan(replace(_canonical_morris(root), levels=1024))
    plan = read_parquet(root / "plan.parquet")

    assert json.loads(plan.schema.metadata[b"canonicalMorrisDesign"])["p"] == 1024
    _open("canonical_morris", plan)


PRIMARY = "tv_distance(value, ref=reference)"


def _morris(change: Callable[[dict], object], canonical: bool = True) -> Tamper:
    """Change the sealed design of a canonical Morris plan."""

    return _resealed(b"canonicalMorrisDesign", change, canonical)


def _morris_forged(change: Callable[[dict], object]) -> Tamper:
    """Change the sealed design, then compute each designId again to match."""

    def tamper(plan: pa.Table) -> pa.Table:
        changed = _morris(change)(plan)
        design = json.loads(changed.schema.metadata[b"canonicalMorrisDesign"])
        identifiers = [
            design_id(
                morris_plan_module.CANONICAL_MORRIS_DOMAIN,
                {"design": design, "replicationIndex": index // 4 % 2, "role": role},
            )
            for index, role in enumerate(plan["role"].to_pylist())
        ]
        return _column("designId", lambda values: identifiers)(changed)

    return tamper


def _morris_settings(**changes: object) -> Tamper:
    return _morris(lambda sealed: sealed.update(changes))


def _morris_candidates(**changes: object) -> Tamper:
    return _morris(lambda sealed: sealed["candidateDefinition"].update(changes))


def _morris_factor(**changes: object) -> Tamper:
    """Change the sealed factor ``a``, whose support is 20 and 10."""

    return _morris(lambda sealed: sealed["factors"][0].update(changes))


def _morris_charter(change: Callable[[dict], object]) -> Tamper:
    return _morris(lambda sealed: change(sealed["scientificContract"]["charter"]))


def _morris_support(values: list) -> Tamper:
    """Change the support of ``a`` wherever the plan seals it."""

    def change(sealed: dict) -> None:
        sealed["factors"][0]["support"] = values
        sealed["candidateDefinition"]["factors"][0]["support"] = values
        sealed["scientificContract"]["parameters"][0]["support"] = values

    return _morris(change)


def _morris_size(trajectories: int, candidates: int) -> Tamper:
    """Change the number of trajectories or candidates wherever the plan seals it."""

    def change(sealed: dict) -> None:
        sealed["trajectories"] = trajectories
        sealed["convergenceCheckpoints"] = [2, trajectories]
        sealed["candidateDefinition"]["candidateTrajectories"] = candidates
        sealed["numericalEngine"]["sampleCalls"][0].update(
            N=candidates, optimal_trajectories=trajectories
        )

    return _morris(change)


def _morris_levels(levels: int) -> Tamper:
    """Change the number of levels wherever the plan seals it."""

    def change(sealed: dict) -> None:
        sealed["p"] = levels
        sealed["candidateDefinition"]["levels"] = levels
        sealed["numericalEngine"]["analyzeOptions"]["num_levels"] = levels
        sealed["numericalEngine"]["sampleCalls"][0]["num_levels"] = levels

    return _morris(change)


MORRIS_METADATA = "canonical Morris plan metadata is missing or unsupported"
MORRIS_JSON = "canonical Morris metadata is invalid"
MORRIS_CANONICAL = "canonical Morris metadata is not canonical"
MORRIS_CONTEXT = "canonical Morris contextDescriptor must contain exactly four string keys"
MORRIS_KEYS = "canonical Morris design metadata keys are invalid"
MORRIS_FACTORS = "canonical Morris factors or distributions are invalid"
MORRIS_FACTOR = "canonical Morris factor definition is invalid"
MORRIS_SUPPORT = "canonical Morris factor support is invalid"
MORRIS_SCALARS = "canonical Morris supports must contain distinct finite scalars"
MORRIS_DISTRIBUTION = "canonical Morris distribution definition is invalid"
MORRIS_DEFINITION = "canonical Morris candidate definition is invalid"
MORRIS_SETTINGS = "canonical Morris sealed analysis settings are invalid"
MORRIS_REQUEST = "canonical Morris requested analysis settings do not match the plan"
MORRIS_ENGINE = "canonical Morris algorithm versions or delta are invalid"
MORRIS_SELECTED = "canonical Morris SALib-selected trajectories are invalid"
MORRIS_SCHEMA = "canonical Morris plan schema does not match sealed supports"
MORRIS_ROWS = "canonical Morris plan cardinality is inconsistent"
MORRIS_DESIGN_ID = "canonical Morris designId is missing, duplicate or invalid"
MORRIS_RUN = "canonical Morris runId relation is inconsistent"
# What the canonical Morris plan validation refuses, with its whole message. Each
# of the 4 trajectories has 4 rows per seed.
MORRIS_REFUSALS: dict[str, tuple[Tamper, str]] = {
    "designId": (_first("designId", "f" * 32), MORRIS_DESIGN_ID),
    "designId-duplicate": (
        _column("designId", lambda values: [values[0], values[0], *values[2:]]),
        MORRIS_DESIGN_ID,
    ),
    "designId-swapped": (_swap("designId", 0, 1), MORRIS_POSITION),
    "designId-other-seed": (_swap("designId", 0, 4), MORRIS_POSITION),
    "role": (_first("role", "trajectory:1:rank:0:start"), MORRIS_POSITION),
    "runId": (_column("runId", lambda values: [values[1], *values[1:]]), MORRIS_RUN),
    "runId-uppercase": (_first("runId", "A" * 32), MORRIS_POSITION),
    "runId-merged": (_merge_runs, MORRIS_RUN),
    "seed": (_first("seed", 7), MORRIS_POSITION),
    "contextHash": (_first("contextHash", "f" * 64), MORRIS_POSITION),
    "a": (_first("a", 99), MORRIS_POSITION),
    "b": (_first("b", "w"), MORRIS_POSITION),
    "row-missing": (lambda plan: plan.slice(1), MORRIS_ROWS),
    "row-added": (lambda plan: pa.concat_tables([plan, plan.slice(0, 1)]), MORRIS_ROWS),
    "row-twice": (
        lambda plan: pa.concat_tables([plan.slice(0, 1), plan.slice(0, len(plan) - 1)]),
        MORRIS_DESIGN_ID,
    ),
    "column-extra": (
        lambda plan: plan.append_column(
            pa.field("z", pa.int64(), False), pa.array([1] * len(plan))
        ),
        MORRIS_SCHEMA,
    ),
    "column-missing": (lambda plan: plan.drop_columns(["a"]), MORRIS_SCHEMA),
    "seed-type": (
        _column("seed", lambda values: [1] * len(values), pa.int32()), MORRIS_SCHEMA
    ),
    "a-type": (_column("a", list, pa.int32()), MORRIS_SCHEMA),
    "a-null": (_first("a", None), MORRIS_SCHEMA),
    "metadata-extra": (_sealed(b"extra", b"1"), MORRIS_METADATA),
    "metadata-missing": (_sealed(b"modelDocument", None), MORRIS_METADATA),
    "metadata-schema": (_sealed(b"planSchemaVersion", b"1"), MORRIS_METADATA),
    "metadata-canonicalization": (_sealed(b"canonicalizationVersion", b"2"), MORRIS_METADATA),
    "metadata-version": (_sealed(b"canonicalMorrisDesignVersion", b"2"), MORRIS_METADATA),
    "metadata-outputs": (
        _sealed(b"outputsDeclaration", b"[ ]"),
        "plan outputsDeclaration metadata is invalid",
    ),
    "metadata-model": (
        _sealed(b"modelDocument", b"{}"),
        "plan modelDocument metadata is invalid",
    ),
    "context-json": (_sealed(b"contextDescriptor", b"{"), MORRIS_JSON),
    "context-keys": (_sealed(b"contextDescriptor", b"{}"), MORRIS_CONTEXT),
    "context-canonical": (GRID_REFUSALS["context-canonical"][0], MORRIS_CANONICAL),
    "design-json": (_sealed(b"canonicalMorrisDesign", b"{"), MORRIS_JSON),
    "design-canonical": (_morris(dict, canonical=False), MORRIS_CANONICAL),
    "design-keys": (_morris(lambda sealed: sealed.pop("p")), MORRIS_KEYS),
    "factors-none": (_morris_settings(factors=[]), MORRIS_FACTORS),
    "factors-order": (
        _morris(lambda sealed: sealed["factors"].reverse()),
        "canonical Morris factors must be in lexicographic order",
    ),
    "factor-keys": (_morris_factor(extra=1), MORRIS_FACTOR),
    "factor-name": (_morris_factor(name="seed"), MORRIS_SUPPORT),
    "support-one": (_morris_factor(support=[20]), MORRIS_SUPPORT),
    "support-mixed": (_morris_factor(support=[20, 10.0]), MORRIS_SCALARS),
    "support-equal": (_morris_factor(support=[20, 20]), MORRIS_SCALARS),
    "support-int64": (_morris_factor(support=[20, 2**63]), MORRIS_SCALARS),
    "support-once": (_morris_factor(support=[20, 11]), MORRIS_DEFINITION),
    "support": (_morris_support([20, 11]), MORRIS_DESIGN_ID),
    "support-type": (_morris_support([20.0, 10.0]), MORRIS_SCHEMA),
    "distribution-family": (
        _morris(lambda sealed: sealed["distributions"][0].update(family="normal")),
        MORRIS_DISTRIBUTION,
    ),
    "distribution-missing": (
        _morris(lambda sealed: sealed["distributions"].pop()),
        "canonical Morris distributions must match sorted factors",
    ),
    "levels": (_morris_settings(p=6), MORRIS_DEFINITION),
    # At the cap, the levels pass and the sealed step is refused; above it, the
    # levels are.
    "levels-cap": (_morris_levels(1024), MORRIS_ENGINE),
    "levels-above-cap": (_morris_levels(1026), MORRIS_DEFINITION),
    "trajectories": (_morris_settings(trajectories=3), MORRIS_SETTINGS),
    "trajectories-type": (_morris_settings(trajectories=4.0), MORRIS_DEFINITION),
    "candidates-few": (_morris_candidates(candidateTrajectories=4), MORRIS_DEFINITION),
    "candidates-many": (_morris_candidates(candidateTrajectories=501), MORRIS_DEFINITION),
    "candidates": (_morris_candidates(candidateTrajectories=13), MORRIS_ENGINE),
    "design-seed-type": (_morris_candidates(designSeed=True), MORRIS_DEFINITION),
    "design-seed": (_morris_candidates(designSeed=1), MORRIS_ENGINE),
    "seeds-none": (_morris_settings(replicationBaseSeeds=[]), MORRIS_SETTINGS),
    "seeds-equal": (_morris_settings(replicationBaseSeeds=[42, 42]), MORRIS_SETTINGS),
    "seeds-order": (_morris_settings(replicationBaseSeeds=[41, 42]), MORRIS_DESIGN_ID),
    "seeds-more": (_morris_settings(replicationBaseSeeds=[42, 41, 43]), MORRIS_ROWS),
    "seeds-few": (
        _morris_settings(replicationBaseSeeds=[42]),
        "canonical Morris pilot replications are below sealed minimum_replications",
    ),
    "resamples-few": (
        _morris_settings(bootstrapResamples=99),
        "canonical Morris bootstrap_resamples must be a signed-int64 integer between 100 "
        "and the operational safe cap 100000",
    ),
    "resamples": (_morris_settings(bootstrapResamples=102), MORRIS_REQUEST),
    "confidence-type": (_morris_settings(confidenceLevel=1), MORRIS_SETTINGS),
    "confidence": (_morris_settings(confidenceLevel=0.9), MORRIS_REQUEST),
    "checkpoints-end": (_morris_settings(convergenceCheckpoints=[2, 3]), MORRIS_SETTINGS),
    "checkpoints": (_morris_settings(convergenceCheckpoints=[2, 3, 4]), MORRIS_REQUEST),
    "top-k-many": (_morris_settings(screeningTopK=4), MORRIS_SETTINGS),
    "top-k": (_morris_settings(screeningTopK=1), MORRIS_REQUEST),
    "delta": (_morris_settings(delta={"numerator": 1, "denominator": 3}), MORRIS_ENGINE),
    "mapping": (_morris_settings(inverseCdfMap="other"), MORRIS_ENGINE),
    # The designIds match: only the comparison of the engine refuses the plan.
    "engine-version": (
        _morris_forged(lambda sealed: sealed["numericalEngine"].update(version="1.5.1")),
        MORRIS_ENGINE,
    ),
    "engine-options": (
        _morris_forged(
            lambda sealed: sealed["numericalEngine"]["analyzeOptions"].update(seed=1)
        ),
        MORRIS_ENGINE,
    ),
    "derivation": (
        _morris_forged(lambda sealed: sealed["seedDerivation"].update(version=2)),
        MORRIS_ENGINE,
    ),
    "contract": (
        _morris_charter(lambda charter: charter.update(status="demonstration")),
        "scientific_contract charter status must be scientific",
    ),
    "contract-version": (
        _morris_forged(
            lambda sealed: sealed["scientificContract"]["software"].update(
                eqasimSaVersion="0.0"
            )
        ),
        "canonical Morris scientific software version does not match contextDescriptor",
    ),
    "contract-stopping": (
        _morris_charter(lambda charter: charter["stopping"][0].update(metric="ci_width")),
        "canonical_morris stopping must declare exactly the rank_stability metric",
    ),
    "contract-target": (
        _morris_charter(
            lambda charter: charter.update(
                stochastic={
                    "target": "finite_seed_factor",
                    "random_source": "simulator_seed",
                    "intrinsic_variance": "not_identified",
                    "common_random_numbers": "none",
                    "support_interpretation": "declared_finite_nuisance",
                }
            )
        ),
        "canonical Morris requires sealed conditional_mean stochastic target",
    ),
    "contract-production": (
        _morris_charter(
            lambda charter: charter["stochastic"]["allocation"].update(
                phase="production", selected_replications=3, provenance="Pilot campaign"
            )
        ),
        "canonical Morris production replications do not equal selected_replications",
    ),
    "selected-matrix": (
        _morris_forged(
            lambda sealed: sealed["selectedTrajectories"][0]["matrix"].reverse()
        ),
        MORRIS_SELECTED,
    ),
    "selected-identity": (
        _morris_forged(
            lambda sealed: sealed["selectedTrajectories"][0].update(trajectoryId="0" * 64)
        ),
        MORRIS_SELECTED,
    ),
    "selected-order": (
        _morris_forged(lambda sealed: sealed["selectedTrajectories"].reverse()),
        MORRIS_SELECTED,
    ),
    # Other candidates: SALib selects other trajectories.
    "candidates-everywhere": (_morris_size(4, 40), MORRIS_SELECTED),
}
# Refused by ``analyze`` before the canonical Morris validation.
MORRIS_ANALYZE_REFUSALS: dict[str, tuple[Tamper, str]] = {
    "context-json": (
        MORRIS_REFUSALS["context-json"][0],
        "plan contextDescriptor is invalid",
    ),
    "method": (
        _first("method", "grid"),
        "plan method mixed is incompatible with requested method canonical_morris",
    ),
}


def test_canonical_morris_flags() -> None:
    morris = METHODS["canonical_morris"]

    assert morris.seed_role == "replication" and morris.scientific
    assert morris.requires_complete and morris.requires_indicator


@pytest.mark.parametrize("case", [*MORRIS_REFUSALS, "method"])
def test_canonical_morris_analysis_refuses_a_changed_plan(case: str, tmp_path: Path) -> None:
    root = tmp_path / "campaign"
    build_plan(_canonical_morris(root))
    plan = read_parquet(root / "plan.parquet")
    tamper, message = {**MORRIS_REFUSALS, **MORRIS_ANALYZE_REFUSALS}[case]
    pq.write_table(tamper(plan), root / "plan.parquet")

    with pytest.raises(ValueError) as caught:
        _analyze(root, method="canonical_morris", **MORRIS_ANALYSIS)

    assert str(caught.value) == message
    assert not (root / "analysis-generation.json").exists()


@pytest.mark.parametrize("case", ["context-json", "a", "seeds-order", "selected-order"])
def test_canonical_morris_open_refuses_a_changed_plan(case: str, tmp_path: Path) -> None:
    plan = _published("canonical_morris", tmp_path / "campaign")
    tamper, message = MORRIS_REFUSALS[case]

    with pytest.raises(ValueError) as caught:
        _open("canonical_morris", tamper(plan))

    assert str(caught.value) == message


def test_canonical_morris_open_refuses_another_method_and_an_empty_plan(
    tmp_path: Path,
) -> None:
    """``analyze`` refuses both earlier, with its own messages."""

    plan = _published("canonical_morris", tmp_path / "campaign")

    with pytest.raises(ValueError, match=f"^{MORRIS_POSITION}$"):
        _open("canonical_morris", _first("method", "grid")(plan))
    with pytest.raises(ValueError, match=f"^{MORRIS_ROWS}$"):
        _open("canonical_morris", plan.slice(0, 0))


@pytest.mark.parametrize(
    "trajectories, candidates, message",
    [
        (3, 12, MORRIS_ROWS),
        (40, 60, MORRIS_ROWS),
        (4, 500, MORRIS_DEFINITION),
        (200, 384, MORRIS_BUDGET),
    ],
)
def test_canonical_morris_open_counts_the_rows_before_it_selects(
    trajectories: int,
    candidates: int,
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The selection may be long. The number of rows does not depend on the
    candidates: their number is limited, and so is the work of the selection."""

    plan = _published("canonical_morris", tmp_path / "campaign")
    options = replace(
        OPTIONS["canonical_morris"], convergence_checkpoints=(2, trajectories)
    )

    def selected(*args: object, **kwargs: object) -> None:
        raise AssertionError("the trajectories were selected")

    monkeypatch.setattr(sensitivity_module, "morris_unit_trajectories", selected)

    with pytest.raises(ValueError) as caught:
        METHODS["canonical_morris"].open(_morris_size(trajectories, candidates)(plan), options)
    assert str(caught.value) == message
    with pytest.raises(AssertionError, match="^the trajectories were selected$"):
        _open("canonical_morris", plan)


def test_canonical_morris_selects_the_trajectories_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once to plan, once for the whole analysis."""

    root, calls = tmp_path / "campaign", []
    real = sensitivity_module.morris_unit_trajectories

    def counted(*args, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(sensitivity_module, "morris_unit_trajectories", counted)

    _completed_campaign(_canonical_morris(root))
    assert len(calls) == 1
    _analyze(root, method="canonical_morris", **MORRIS_ANALYSIS)
    assert len(calls) == 2


def test_canonical_morris_reports_a_seed_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Planning and reading share the generator, not the type of the error."""

    root = tmp_path / "campaign"
    build_plan(_canonical_morris(root))
    monkeypatch.setattr(morris_plan_module, "_canonical_replication_seed", lambda *args: 7)
    message = "canonical Morris derived seed collision between blocks"

    with pytest.raises(RuntimeError) as planning:
        build_plan(_canonical_morris(tmp_path / "other"))
    with pytest.raises(ValueError) as reading:
        _analyze(root, method="canonical_morris", **MORRIS_ANALYSIS)

    assert planning.type is morris_plan_module.SeedCollision
    assert type(reading.value) is ValueError
    assert str(planning.value) == str(reading.value) == message


def test_canonical_morris_reports_a_step_that_changes_no_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "campaign"
    build_plan(_canonical_morris(root))
    monkeypatch.setattr(
        morris_plan_module, "_discrete_uniform_generalized_inverse_index", lambda *args: 0
    )

    with pytest.raises(
        ValueError,
        match="^canonical Morris mapped step endpoints must differ in exactly one factor$",
    ):
        build_plan(_canonical_morris(tmp_path / "other"))
    with pytest.raises(
        ValueError,
        match="^canonical Morris mapped step must change exactly its named factor$",
    ):
        _analyze(root, method="canonical_morris", **MORRIS_ANALYSIS)


@pytest.mark.parametrize("kind", [RuntimeError, ValueError])
def test_canonical_morris_open_renames_only_the_two_errors_of_the_generator(
    kind: type[Exception], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _published("canonical_morris", tmp_path / "campaign")

    def failing(*args: object) -> int:
        raise kind("another fault")

    monkeypatch.setattr(morris_plan_module, "_canonical_replication_seed", failing)

    with pytest.raises(kind, match="^another fault$"):
        _open("canonical_morris", plan)


@pytest.mark.parametrize(
    "matrix, message",
    [
        ([[0, 0], [4, 0], [4, 2]], "unit matrix is outside its level grid"),
        ([[0, 0], [2.0, 0], [2, 2]], "unit matrix is outside its level grid"),
        ([[0, 0], [1, 0], [1, 2]], "unit step must change one coordinate by p/2"),
        ([[0, 0], [2, 2], [0, 2]], "unit step must change one coordinate by p/2"),
        ([[0, 0], [0, 0], [0, 2]], "unit step must change one coordinate by p/2"),
        ([[0, 0], [2, 0], [0, 0]], "trajectory must change every factor once"),
    ],
)
def test_canonical_morris_checks_the_structure_of_the_selection(
    matrix: list, message: str
) -> None:
    """``morris_unit_trajectories`` refuses them too: these checks do not rely on it."""

    design = {
        "factors": [{"name": "a"}, {"name": "b"}],
        "p": 4,
        "selectedTrajectories": [{"matrix": matrix, "trajectoryId": "x"}],
    }
    definition = morris_plan_module.CanonicalMorrisDefinition(design, [("x", matrix)])

    with pytest.raises(ValueError, match=f"^canonical Morris {message}$"):
        morris_module._validate_trajectories(definition)


def test_canonical_morris_open_checks_the_structure_of_the_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wrong selection that planning and reading share."""

    real = sensitivity_module.morris_unit_trajectories

    def outside(*args, **kwargs):  # type: ignore[no-untyped-def]
        matrices = real(*args, **kwargs)
        return [[[value + 2 for value in point] for point in matrix] for matrix in matrices]

    monkeypatch.setattr(sensitivity_module, "morris_unit_trajectories", outside)
    design = _canonical_morris(tmp_path / "campaign")
    monkeypatch.setattr(
        morris_plan_module,
        "_discrete_uniform_generalized_inverse_index",
        lambda length, levels, index: index // 2 % length,
    )
    build_plan(design)

    with pytest.raises(
        ValueError, match="^canonical Morris unit matrix is outside its level grid$"
    ):
        _open("canonical_morris", read_parquet(tmp_path / "campaign" / "plan.parquet"))


def test_canonical_morris_open_refuses_a_generator_with_more_positions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _published("canonical_morris", tmp_path / "campaign")
    real = morris_module._canonical_morris_positions

    def longer(definition: object) -> Iterator[Position]:
        for position in real(definition):
            yield position
        yield position._replace(preimage={**position.preimage, "role": "other"})

    monkeypatch.setattr(morris_module, "_canonical_morris_positions", longer)

    with pytest.raises(ValueError, match="^canonical Morris plan rows are incomplete$"):
        _open("canonical_morris", plan)


@pytest.mark.parametrize("phase", ["pilot", "production"])
def test_canonical_morris_open_exposes_what_the_plan_seals(
    phase: str, tmp_path: Path
) -> None:
    current = _canonical_morris(tmp_path / "campaign", phase)
    build_plan(current)
    plan = read_parquet(tmp_path / "campaign" / "plan.parquet")
    sealed = json.loads(plan.schema.metadata[b"canonicalMorrisDesign"])

    opened = _open("canonical_morris", plan)

    assert opened.scientific_contract == current.scientific_contract
    assert opened.numerical_engine == sealed["numericalEngine"]
    assert opened.pilot is (phase == "pilot")
    runs = sorted(set(plan["runId"].to_pylist()))
    tables = opened.tables([(run_id, PRIMARY, index / 8) for index, run_id in enumerate(runs)])
    roles = ["sensitivity", "convergence", "rankReversals", "noiseFloor"]
    assert list(tables.outputs) == roles + ["replicationAllocation"] * (phase == "pilot")
    assert tables.sensitivity is tables.outputs["sensitivity"]
    assert tables.convergence is tables.outputs["convergence"]


def test_canonical_morris_open_accepts_rows_in_another_order(tmp_path: Path) -> None:
    plan = _published("canonical_morris", tmp_path / "campaign")
    reordered = plan.take(pa.array([(7 * index + 5) % 32 for index in range(32)]))
    runs = sorted(set(plan["runId"].to_pylist()))
    rows = [(run_id, PRIMARY, index**2 / 8) for index, run_id in enumerate(runs)]

    first, second = _open("canonical_morris", plan), _open("canonical_morris", reordered)

    assert first.definition == second.definition
    assert first.tables(rows).outputs == second.tables(rows).outputs


def test_canonical_morris_open_uses_the_selected_matrices(tmp_path: Path) -> None:
    """Not the sealed ones: 2.0 equals 2, but is no index into a support."""

    def floats(sealed: dict) -> None:
        item = sealed["selectedTrajectories"][0]
        item["matrix"] = [[float(value) for value in point] for point in item["matrix"]]

    plan = _published("canonical_morris", tmp_path / "campaign")

    opened = _open("canonical_morris", _morris_forged(floats)(plan))

    assert opened.definition.selected == _open("canonical_morris", plan).definition.selected
    assert {
        type(value)
        for _, matrix in opened.definition.selected
        for point in matrix
        for value in point
    } == {int}


def test_canonical_morris_tables_refuse_wrong_observations(tmp_path: Path) -> None:
    plan = _published("canonical_morris", tmp_path / "campaign")
    opened = _open("canonical_morris", plan)
    runs = {row["runId"]: row for row in plan.to_pylist()}
    rows = [(run_id, PRIMARY, 0.5) for run_id in runs]

    with pytest.raises(
        ValueError, match="^multiple indicator values for one canonical Morris runId$"
    ):
        opened.tables([*rows, rows[0]])
    with pytest.raises(
        ValueError, match="^canonical Morris primary indicator is absent from analysis rows$"
    ):
        opened.tables([(run_id, "x", 0.5) for run_id in runs])
    with pytest.raises(ValueError) as caught:
        opened.tables(rows[1:])
    assert str(caught.value) == f"canonical Morris indicator {PRIMARY!r} is incomplete"
    far = {20: 0.8e308, 10: -0.8e308}
    with pytest.raises(
        ValueError, match="^canonical Morris elementary effect is not finite$"
    ):
        opened.tables([(run_id, PRIMARY, far[row["a"]]) for run_id, row in runs.items()])


def test_canonical_morris_requires_the_sealed_numerical_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Checked to plan, to read the plan, and again to compute the statistics."""

    root = tmp_path / "campaign"
    plan = _completed_campaign(_canonical_morris(root))
    real = analyze_module.CampaignSnapshot.capture

    def capture(*args, **kwargs):  # type: ignore[no-untyped-def]
        captured = real(*args, **kwargs)
        _install_salib(monkeypatch, "1.5.1")
        return captured

    with monkeypatch.context() as changed:
        changed.setattr(analyze_module.CampaignSnapshot, "capture", capture)
        with pytest.raises(RuntimeError, match=f"^{ENGINE}$"):
            _analyze(root, method="canonical_morris", **MORRIS_ANALYSIS)
    assert not (root / "analysis-generation.json").exists()

    with pytest.raises(RuntimeError, match=f"^{ENGINE}$"):
        build_plan(_canonical_morris(tmp_path / "other"))
    with pytest.raises(RuntimeError, match=f"^{ENGINE}$"):
        sensitivity_module.morris_unit_trajectories(
            ("a",), candidate_trajectories=3, selected_trajectories=2, levels=4, seed=1
        )
    # Before the checks of the contract and of the rows.
    changed_contract, _ = MORRIS_REFUSALS["contract"]
    pq.write_table(changed_contract(plan), root / "plan.parquet")
    with pytest.raises(RuntimeError, match=f"^{ENGINE}$"):
        _analyze(root, method="canonical_morris", **MORRIS_ANALYSIS)


def test_canonical_morris_analysis_requires_a_complete_campaign(tmp_path: Path) -> None:
    root = tmp_path / "campaign"
    build_plan(_canonical_morris(root))

    with pytest.raises(
        ValueError, match="^completeness_threshold must equal 1.0$"
    ):
        _analyze(
            root, method="canonical_morris", completeness_threshold=0.5, **MORRIS_ANALYSIS
        )
