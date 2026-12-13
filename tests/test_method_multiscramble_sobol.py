"""The ``multiscramble_sobol`` method behind its interface."""

import copy
import json
import math
from collections.abc import Callable, Iterator
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import eqasim_sa.core.analyze as analyze_module
import eqasim_sa.core.methods.multiscramble_sobol as multiscramble_module
import eqasim_sa.core.methods.multiscramble_sobol_plan as multiscramble_plan_module
import eqasim_sa.core.sensitivity as sensitivity_module
from eqasim_sa.core.methods.common import design_id
from eqasim_sa.core.methods.method import Position, SettingError
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.plan import MultiScrambleSobolDesign, build_plan
from eqasim_sa.utils.arrow import read_parquet
from tests.method_helpers import (
    ENGINE,
    GRID_REFUSALS,
    MULTISCRAMBLE_ANALYSIS,
    MULTISCRAMBLE_POSITION,
    NO_FACTOR,
    Tamper,
    _analyze,
    _b,
    _column,
    _completed_campaign,
    _first,
    _install_salib,
    _merge_runs,
    _multiscramble_sobol,
    _open,
    _published,
    _resealed,
    _sealed,
    _split_run,
    _swap,
)
from tests.test_canonical_morris_plan import canonical_design
from tests.test_multiscramble_sobol_plan import multiscramble_design


def _scrambled_contract(change: Callable[[dict], object]) -> dict:
    contract = copy.deepcopy(multiscramble_design(Path("unused")).scientific_contract)
    change(contract)
    return {"scientific_contract": contract}


def _scrambled_distributions(**changes: object) -> dict:
    """Change the distribution of the factor ``a``."""

    distributions = copy.deepcopy(multiscramble_design(Path("unused")).distributions)
    distributions["a"].update(changes)
    return {"distributions": distributions}


SIZES = "base_sample_sizes must be sorted powers of two at least 2, each doubling"
SCRAMBLES = "scramble_seeds must contain at least four unique uint64 integers"
SCRAMBLED_DISTRIBUTION = "distribution for factor 'a' is invalid"
SCRAMBLED_TOLERANCE = (
    "multiscramble_sobol practical_tolerance must be a dimensionless total-order "
    "variance-share tolerance in [0,1]"
)


# What planning says about one mistake, whichever check finds it.
PLANNING_REFUSALS: dict[str, tuple[Callable, dict, type[Exception], str]] = {
    "multiscramble-one-level": (
        multiscramble_design, _b(1), ValueError, "factor 'b' needs two or more values"
    ),
    "multiscramble-equal-levels": (
        multiscramble_design, _b(1, 1), ValueError, "factor 'b' values must be distinct"
    ),
    "multiscramble-seed-factor": (
        multiscramble_design,
        {"factors": {"seed": [1, 2], "a": [0, 1]}},
        ValueError,
        "MultiScrambleSobolDesign factors must not contain the special factor seed",
    ),
    "multiscramble-seed-not-a-list": (
        multiscramble_design,
        {"factors": {"seed": None}},
        ValueError,
        "MultiScrambleSobolDesign factors must not contain the special factor seed",
    ),
    "multiscramble-no-factor": (
        multiscramble_design, {"factors": {}}, ValueError, NO_FACTOR
    ),
    "multiscramble-too-many-factors": (
        multiscramble_design,
        {"factors": {f"f{index}": [0, 1] for index in range(10_600)}},
        ValueError,
        "multi-scramble Sobol requires 2 to 10600 factors including seed",
    ),
    **{
        f"multiscramble-sizes-{index}": (
            multiscramble_design, {"base_sample_sizes": sizes}, SettingError, SIZES
        )
        for index, sizes in enumerate(
            ((), [2, 4], (1,), (2, 6), (4, 2), (2, 2), (2, 8), (2.0, 4), (2, True))
        )
    },
    **{
        f"multiscramble-scrambles-{index}": (
            multiscramble_design, {"scramble_seeds": seeds}, SettingError, SCRAMBLES
        )
        for index, seeds in enumerate(
            (
                [1, 2, 3, 4],
                (1, 2, 3),
                (1, 2, 3, 3),
                (1, 2, 3, -1),
                (1, 2, 3, 2**64),
                (1, 2, 3, 4.0),
            )
        )
    },
    # The distributions are wrong too: the size comes first.
    "multiscramble-int64": (
        multiscramble_design,
        {"base_sample_sizes": (2**60,), "distributions": {}},
        ValueError,
        "multi-scramble Sobol S*N*(2D+2) must fit in signed int64",
    ),
    "multiscramble-cap": (
        multiscramble_design,
        {"base_sample_sizes": (2**16,), "distributions": {}},
        ValueError,
        "multi-scramble Sobol allocation exceeds the safe cap of 1000000 design positions",
    ),
    # 753 664 positions of 27 columns: ``seed`` is one of the six fixed ones.
    "multiscramble-cells": (
        multiscramble_design,
        {
            "base_sample_sizes": (2**12,),
            "factors": {f"f{index}": [0, 1] for index in range(21)},
        },
        ValueError,
        "multi-scramble Sobol allocation exceeds the safe cap of 20000000 table cells",
    ),
    "multiscramble-distributions": (
        multiscramble_design,
        {"distributions": {}},
        ValueError,
        "distributions must exactly match multi-scramble Sobol factors",
    ),
    "multiscramble-distribution-keys": (
        multiscramble_design,
        _scrambled_distributions(extra=1),
        ValueError,
        SCRAMBLED_DISTRIBUTION,
    ),
    "multiscramble-distribution-family": (
        multiscramble_design,
        _scrambled_distributions(family="normal"),
        ValueError,
        SCRAMBLED_DISTRIBUTION,
    ),
    "multiscramble-distribution-provenance": (
        multiscramble_design,
        _scrambled_distributions(provenance=""),
        ValueError,
        SCRAMBLED_DISTRIBUTION,
    ),
    **{
        f"multiscramble-confidence-{index}": (
            multiscramble_design,
            {"confidence_level": confidence},
            SettingError,
            "confidence_level must be a finite float in (0,1)",
        )
        for index, confidence in enumerate((None, 1, 0.0, 1.0, math.nan))
    },
    "multiscramble-contract-objective": (
        multiscramble_design,
        _scrambled_contract(
            lambda contract: contract["charter"]["decision"].update(objective="screening")
        ),
        ValueError,
        "scientific_contract decision objective must be one of ff, fp",
    ),
    "multiscramble-contract-tolerance": (
        multiscramble_design,
        _scrambled_contract(
            lambda contract: contract["charter"]["decision"].update(
                objective="ff", practical_tolerance=1.5
            )
        ),
        ValueError,
        SCRAMBLED_TOLERANCE,
    ),
    "multiscramble-contract-software": (
        multiscramble_design,
        _scrambled_contract(
            lambda contract: contract["software"].update(eqasimSaVersion="0.0")
        ),
        ValueError,
        "scientific contract software version does not match the plan context descriptor",
    ),
    "multiscramble-contract-target": (
        multiscramble_design,
        _scrambled_contract(
            lambda contract: contract["charter"].update(
                stochastic=canonical_design(Path("unused")).scientific_contract["charter"][
                    "stochastic"
                ]
            )
        ),
        ValueError,
        "multi-scramble Sobol scientific_contract requires finite_seed_factor",
    ),
    "multiscramble-stopping": (
        multiscramble_design,
        {"base_sample_sizes": (4,)},
        ValueError,
        "multiscramble_sobol stopping consecutive_checks must be at most 1 for 1 checkpoints",
    ),
    "multiscramble-budget": (
        multiscramble_design,
        _scrambled_contract(
            lambda contract: contract["charter"]["budget"].update(maximum_runs=95)
        ),
        ValueError,
        "multiscramble_sobol design positions 96 exceed scientific execution budget 95",
    ),
    "multiscramble-no-contrast": (
        multiscramble_design,
        {"scramble_seeds": (1, 3, 10, 5)},
        ValueError,
        "multi-scramble Sobol scramble 3, checkpoint 2: Sobol factor 'a' has no effective "
        "hybrid contrast after discrete projection; increase base_sample_size or change "
        "its domain",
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


def test_multiscramble_refuses_more_factors_than_its_generator_has() -> None:
    limits = multiscramble_module.design_limits
    message = "^multi-scramble Sobol requires 2 to 10600 factors including seed$"
    for dimensions in (1, 10_601):
        with pytest.raises(ValueError, match=message):
            limits((2,), 4, dimensions)
    limits((2,), 4, 2)


def test_multiscramble_sobol_requires_the_sealed_numerical_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Checked to plan, to read the plan, and again to compute the indices."""

    root = tmp_path / "campaign"
    plan = _completed_campaign(_multiscramble_sobol(root))
    real = analyze_module.CampaignSnapshot.capture

    def capture(*args, **kwargs):  # type: ignore[no-untyped-def]
        captured = real(*args, **kwargs)
        _install_salib(monkeypatch, "1.5.1")
        return captured

    with monkeypatch.context() as changed:
        changed.setattr(analyze_module.CampaignSnapshot, "capture", capture)
        with pytest.raises(RuntimeError, match=f"^{ENGINE}$"):
            _analyze(root, method="multiscramble_sobol", **MULTISCRAMBLE_ANALYSIS)
    assert not (root / "analysis-generation.json").exists()

    with pytest.raises(RuntimeError, match=f"^{ENGINE}$"):
        build_plan(_multiscramble_sobol(tmp_path / "other"))
    with pytest.raises(RuntimeError, match=f"^{ENGINE}$"):
        sensitivity_module.sobol_unit_positions(("a",), 2, 1)
    with pytest.raises(RuntimeError, match=f"^{ENGINE}$"):
        sensitivity_module.sobol_symmetric_indices(
            ("a",), [0, 1], [1, 0], [[1, 1]], [[0, 0]], indicator="x"
        )
    # Before the checks of the factors, of the contract and of the rows.
    for case in ("factors-order", "contract", "a"):
        pq.write_table(MULTISCRAMBLE_REFUSALS[case][0](plan), root / "plan.parquet")
        with pytest.raises(RuntimeError, match=f"^{ENGINE}$"):
            _analyze(root, method="multiscramble_sobol", **MULTISCRAMBLE_ANALYSIS)


def _scrambled(change: Callable[[dict], object], canonical: bool = True) -> Tamper:
    """Change the sealed design of a multi-scramble Sobol plan."""

    return _resealed(b"multiScrambleSobolDesign", change, canonical)


def _scrambled_forged(change: Callable[[dict], object]) -> Tamper:
    """Change the sealed design, then compute each designId again to match."""

    def tamper(plan: pa.Table) -> pa.Table:
        changed = _scrambled(change)(plan)
        design = json.loads(changed.schema.metadata[b"multiScrambleSobolDesign"])
        identifiers = [
            design_id(
                multiscramble_plan_module.MULTISCRAMBLE_SOBOL_DOMAIN,
                {"design": design, "role": role},
            )
            for role in plan["role"].to_pylist()
        ]
        return _column("designId", lambda values: identifiers)(changed)

    return tamper


def _scrambled_settings(**changes: object) -> Tamper:
    return _scrambled_forged(lambda sealed: sealed.update(changes))


def _scrambled_factor(**changes: object) -> Tamper:
    """Change the sealed factor ``a``, whose support is 2 and 1."""

    return _scrambled_forged(lambda sealed: sealed["factors"][0].update(changes))


def _scrambled_charter(change: Callable[[dict], object]) -> Tamper:
    return _scrambled_forged(
        lambda sealed: change(sealed["scientificContract"]["charter"])
    )


def _scrambled_support(index: int, values: list) -> Tamper:
    """Change the support of a factor wherever the plan seals it."""

    def change(sealed: dict) -> None:
        sealed["factors"][index]["support"] = values
        sealed["scientificContract"]["parameters"][index]["support"] = values

    return _scrambled_forged(change)


def _scrambled_sample(sizes: list[int], seeds: list[int]) -> Tamper:
    """Change the sample wherever the plan seals it."""

    def change(sealed: dict) -> None:
        engine = sealed["numericalEngine"]
        engine["sampleCalls"] = [
            {**engine["sampleCalls"][0], "N": sizes[-1], "seed": seed} for seed in seeds
        ]
        sealed.update(
            baseSampleSizes=sizes, maximumBaseSampleSize=sizes[-1], scrambleSeeds=seeds
        )

    return _scrambled_forged(change)


MULTISCRAMBLE_METADATA = "multi-scramble Sobol plan metadata is missing or unsupported"
MULTISCRAMBLE_JSON = "multi-scramble Sobol metadata is invalid"
MULTISCRAMBLE_CANONICAL = "multi-scramble Sobol metadata is not canonical"
MULTISCRAMBLE_CONTEXT = "multi-scramble Sobol contextDescriptor is invalid"
MULTISCRAMBLE_KEYS = "multi-scramble Sobol design metadata keys are invalid"
MULTISCRAMBLE_SETTINGS = "multi-scramble Sobol sealed settings are invalid"
MULTISCRAMBLE_FACTORS = "multi-scramble Sobol factors must be sorted and include seed"
MULTISCRAMBLE_FACTOR = "multi-scramble Sobol factor definition is invalid"
MULTISCRAMBLE_SUPPORT = "multi-scramble Sobol factor support is invalid"
MULTISCRAMBLE_VALUES = "multi-scramble Sobol support or distribution is invalid"
MULTISCRAMBLE_ROWS = "multi-scramble Sobol plan cardinality is inconsistent"
MULTISCRAMBLE_SCHEMA = "multi-scramble Sobol plan schema does not match sealed factors"
MULTISCRAMBLE_RUN = "multi-scramble Sobol runId relation is inconsistent"
MULTISCRAMBLE_PARAMETERS = (
    "scientific_contract parameters must exactly match sorted factor supports and "
    "distributions"
)
MULTISCRAMBLE_SEEDS = [22, 2, 24, 13]


def _scrambled_role(role: str | None) -> str:
    return f"multi-scramble Sobol role is duplicate or invalid: {role!r}"


# What the multi-scramble Sobol plan validation refuses, with its whole message.
# The designIds match every change of the sealed design: no other check hides the
# one that is named. The 4 scrambles have 16 base rows of 8 positions.
MULTISCRAMBLE_REFUSALS: dict[str, tuple[Tamper, str]] = {
    "designId": (_first("designId", "f" * 32), MULTISCRAMBLE_POSITION),
    "designId-swapped": (_swap("designId", 0, 1), MULTISCRAMBLE_POSITION),
    "designId-null": (_first("designId", None), MULTISCRAMBLE_SCHEMA),
    "role-unknown": (_first("role", "A:row:0"), _scrambled_role("A:row:0")),
    "role-beyond": (
        _first("role", "scramble:4:A:row:0"), _scrambled_role("scramble:4:A:row:0")
    ),
    "role-twice": (
        _column("role", lambda values: [values[0], values[0], *values[2:]]),
        _scrambled_role("scramble:0:A:row:0"),
    ),
    "role-swapped": (_swap("role", 0, 1), MULTISCRAMBLE_POSITION),
    # The same position of two scrambles.
    "role-scramble": (_swap("role", 0, 128), MULTISCRAMBLE_POSITION),
    "runId-split": (_split_run, MULTISCRAMBLE_RUN),
    "runId-merged": (_merge_runs, MULTISCRAMBLE_RUN),
    "seed": (_first("seed", 7), MULTISCRAMBLE_POSITION),
    "contextHash": (_first("contextHash", "f" * 64), MULTISCRAMBLE_POSITION),
    "a": (_first("a", 99), MULTISCRAMBLE_POSITION),
    "b": (_first("b", "w"), MULTISCRAMBLE_POSITION),
    "row-missing": (lambda plan: plan.slice(1), MULTISCRAMBLE_ROWS),
    "row-added": (
        lambda plan: pa.concat_tables([plan, plan.slice(0, 1)]), MULTISCRAMBLE_ROWS
    ),
    "row-twice": (
        lambda plan: pa.concat_tables([plan.slice(0, 1), plan.slice(0, len(plan) - 1)]),
        _scrambled_role("scramble:0:A:row:0"),
    ),
    "column-extra": (
        lambda plan: plan.append_column(
            pa.field("z", pa.int64(), False), pa.array([1] * len(plan))
        ),
        MULTISCRAMBLE_SCHEMA,
    ),
    "column-missing": (lambda plan: plan.drop_columns(["a"]), MULTISCRAMBLE_SCHEMA),
    "columns-swapped": (
        lambda plan: plan.select(["method", "designId", *plan.column_names[2:]]),
        MULTISCRAMBLE_SCHEMA,
    ),
    "seed-type": (_column("seed", list, pa.int32()), MULTISCRAMBLE_SCHEMA),
    "a-type": (_column("a", list, pa.int32()), MULTISCRAMBLE_SCHEMA),
    "a-null": (_first("a", None), MULTISCRAMBLE_SCHEMA),
    "metadata-extra": (_sealed(b"extra", b"1"), MULTISCRAMBLE_METADATA),
    "metadata-missing": (_sealed(b"modelDocument", None), MULTISCRAMBLE_METADATA),
    "metadata-schema": (_sealed(b"planSchemaVersion", b"1"), MULTISCRAMBLE_METADATA),
    "metadata-canonicalization": (
        _sealed(b"canonicalizationVersion", b"2"), MULTISCRAMBLE_METADATA
    ),
    "metadata-version": (
        _sealed(b"multiScrambleSobolDesignVersion", b"2"), MULTISCRAMBLE_METADATA
    ),
    "metadata-outputs": (
        _sealed(b"outputsDeclaration", b"[ ]"),
        "plan outputsDeclaration metadata is invalid",
    ),
    "metadata-model": (
        _sealed(b"modelDocument", b"{}"),
        "plan modelDocument metadata is invalid",
    ),
    "context-json": (_sealed(b"contextDescriptor", b"{"), MULTISCRAMBLE_JSON),
    "context-keys": (_sealed(b"contextDescriptor", b"{}"), MULTISCRAMBLE_CONTEXT),
    "context-canonical": (
        GRID_REFUSALS["context-canonical"][0], MULTISCRAMBLE_CANONICAL
    ),
    "design-json": (_sealed(b"multiScrambleSobolDesign", b"{"), MULTISCRAMBLE_JSON),
    "design-list": (_sealed(b"multiScrambleSobolDesign", b"[]"), MULTISCRAMBLE_KEYS),
    "design-canonical": (_scrambled(dict, canonical=False), MULTISCRAMBLE_CANONICAL),
    "design-keys": (
        _scrambled_forged(lambda sealed: sealed.pop("mapping")), MULTISCRAMBLE_KEYS
    ),
    "design-structured": (_scrambled_settings(structuredFactors={}), MULTISCRAMBLE_KEYS),
    # Only the designIds are left to refuse these two.
    "design-text": (
        _scrambled(lambda sealed: sealed.update(maximumBaseSampleSize=16.0)),
        MULTISCRAMBLE_POSITION,
    ),
    "design-charter": (
        _scrambled(
            lambda sealed: sealed["scientificContract"]["charter"]["budget"].update(
                maximum_runs=999
            )
        ),
        MULTISCRAMBLE_POSITION,
    ),
    "sizes-none": (_scrambled_settings(baseSampleSizes=[]), MULTISCRAMBLE_SETTINGS),
    "sizes-type": (_scrambled_settings(baseSampleSizes=[8, 16.0]), MULTISCRAMBLE_SETTINGS),
    "sizes-power": (_scrambled_settings(baseSampleSizes=[6, 12]), MULTISCRAMBLE_SETTINGS),
    "sizes-gap": (_scrambled_settings(baseSampleSizes=[4, 16]), MULTISCRAMBLE_SETTINGS),
    "sizes-maximum": (_scrambled_settings(maximumBaseSampleSize=8), MULTISCRAMBLE_SETTINGS),
    "sizes-double": (
        _scrambled_sample([16, 32], MULTISCRAMBLE_SEEDS), MULTISCRAMBLE_ROWS
    ),
    "sizes-cap": (
        _scrambled_sample([2**20], MULTISCRAMBLE_SEEDS),
        "multi-scramble Sobol design cardinality exceeds the allocation cap",
    ),
    "scrambles-few": (_scrambled_sample([8, 16], [22, 2, 24]), MULTISCRAMBLE_SETTINGS),
    "scrambles-equal": (
        _scrambled_sample([8, 16], [22, 2, 24, 24]), MULTISCRAMBLE_SETTINGS
    ),
    "scrambles-range": (
        _scrambled_sample([8, 16], [22, 2, 24, 2**64]), MULTISCRAMBLE_SETTINGS
    ),
    # Another seed, or the same seeds in another order, draws other rows.
    "scrambles": (_scrambled_sample([8, 16], [22, 2, 24, 14]), MULTISCRAMBLE_POSITION),
    "scrambles-order": (
        _scrambled_sample([8, 16], [2, 22, 24, 13]), MULTISCRAMBLE_POSITION
    ),
    "mapping": (_scrambled_settings(mapping="equal-width-v2"), MULTISCRAMBLE_SETTINGS),
    "estimator": (_scrambled_settings(saltelliEstimator="other"), MULTISCRAMBLE_SETTINGS),
    "engine-version": (
        _scrambled_forged(lambda sealed: sealed["numericalEngine"].update(version="1.5.1")),
        MULTISCRAMBLE_SETTINGS,
    ),
    "engine-options": (
        _scrambled_forged(
            lambda sealed: sealed["numericalEngine"]["analyzeOptions"].update(seed=1)
        ),
        MULTISCRAMBLE_SETTINGS,
    ),
    "engine-seeds": (
        _scrambled_forged(lambda sealed: sealed["numericalEngine"]["sampleCalls"].reverse()),
        MULTISCRAMBLE_SETTINGS,
    ),
    "confidence-type": (_scrambled_settings(confidenceLevel=1), MULTISCRAMBLE_SETTINGS),
    # Valid, but not the one that the analysis requests.
    "confidence": (_scrambled_settings(confidenceLevel=0.9), MULTISCRAMBLE_SETTINGS),
    "factors-mapping": (
        _scrambled_settings(factors={}), "multi-scramble Sobol factors are invalid"
    ),
    "factors-none": (_scrambled_settings(factors=[]), MULTISCRAMBLE_FACTORS),
    "factors-item": (_scrambled_settings(factors=[1]), MULTISCRAMBLE_FACTOR),
    "factors-order": (
        _scrambled_forged(lambda sealed: sealed["factors"].reverse()), MULTISCRAMBLE_FACTORS
    ),
    "factors-no-seed": (
        _scrambled_forged(lambda sealed: sealed["factors"].pop()), MULTISCRAMBLE_FACTORS
    ),
    "factors-twice": (
        _scrambled_forged(
            lambda sealed: sealed["factors"].insert(0, sealed["factors"][0])
        ),
        MULTISCRAMBLE_SUPPORT,
    ),
    "factors-missing": (
        _scrambled_forged(lambda sealed: sealed["factors"].pop(0)), MULTISCRAMBLE_ROWS
    ),
    "factor-keys": (_scrambled_factor(extra=1), MULTISCRAMBLE_FACTOR),
    "factor-name-type": (_scrambled_factor(name=1), MULTISCRAMBLE_SUPPORT),
    "factor-name": (_scrambled_factor(name="a b"), MULTISCRAMBLE_SUPPORT),
    "support-text": (_scrambled_factor(support="xy"), MULTISCRAMBLE_SUPPORT),
    "support-one": (_scrambled_factor(support=[2]), MULTISCRAMBLE_SUPPORT),
    "support-equal": (_scrambled_factor(support=[2, 2]), MULTISCRAMBLE_SUPPORT),
    "support-mixed": (_scrambled_factor(support=[2, 1.0]), MULTISCRAMBLE_VALUES),
    "support-boolean": (_scrambled_factor(support=[True, False]), MULTISCRAMBLE_VALUES),
    "support-int64": (_scrambled_factor(support=[2, 2**63]), MULTISCRAMBLE_VALUES),
    "support-empty-label": (_scrambled_factor(support=["", "x"]), MULTISCRAMBLE_VALUES),
    "support-once": (_scrambled_factor(support=[2, 3]), MULTISCRAMBLE_PARAMETERS),
    "support": (_scrambled_support(0, [2, 3]), MULTISCRAMBLE_POSITION),
    "support-order": (_scrambled_support(0, [1, 2]), MULTISCRAMBLE_POSITION),
    "support-type": (_scrambled_support(0, [2.0, 1.0]), MULTISCRAMBLE_SCHEMA),
    "support-seed": (_scrambled_support(2, [101, 103]), MULTISCRAMBLE_POSITION),
    "distribution": (_scrambled_factor(distribution={}), MULTISCRAMBLE_VALUES),
    "contract": (
        _scrambled_charter(lambda charter: charter.update(status="demonstration")),
        "scientific_contract charter status must be scientific",
    ),
    "contract-objective": (
        _scrambled_charter(lambda charter: charter["decision"].update(objective="screening")),
        "scientific_contract decision objective must be one of ff, fp",
    ),
    "contract-tolerance": (
        _scrambled_charter(
            lambda charter: charter["decision"].update(
                objective="ff", practical_tolerance=1.5
            )
        ),
        SCRAMBLED_TOLERANCE,
    ),
    "contract-target": (
        _scrambled_charter(
            lambda charter: charter.update(
                stochastic=canonical_design(Path("unused")).scientific_contract["charter"][
                    "stochastic"
                ]
            )
        ),
        "multi-scramble Sobol scientific_contract requires finite_seed_factor",
    ),
    "contract-version": (
        _scrambled_forged(
            lambda sealed: sealed["scientificContract"]["software"].update(
                eqasimSaVersion="0.0"
            )
        ),
        "multi-scramble Sobol scientific software version does not match contextDescriptor",
    ),
    "contract-stopping": (
        _scrambled_charter(
            lambda charter: charter["stopping"][0].update(consecutive_checks=3)
        ),
        "multiscramble_sobol stopping consecutive_checks must be at most 2 for 2 checkpoints",
    ),
}
# Refused by ``analyze`` before the multi-scramble Sobol validation.
MULTISCRAMBLE_ANALYZE_REFUSALS: dict[str, tuple[Tamper, str]] = {
    "context-json": (
        MULTISCRAMBLE_REFUSALS["context-json"][0],
        "plan contextDescriptor is invalid",
    ),
    "method": (
        _first("method", "sobol"),
        "plan method mixed is incompatible with requested method multiscramble_sobol",
    ),
}


def test_multiscramble_sobol_flags() -> None:
    method = METHODS["multiscramble_sobol"]

    assert method.seed_role == "factor" and method.scientific
    assert method.requires_complete and method.requires_indicator


@pytest.mark.parametrize("case", [*MULTISCRAMBLE_REFUSALS, "method"])
def test_multiscramble_sobol_analysis_refuses_a_changed_plan(
    case: str, tmp_path: Path
) -> None:
    root = tmp_path / "campaign"
    build_plan(_multiscramble_sobol(root))
    plan = read_parquet(root / "plan.parquet")
    tamper, message = {**MULTISCRAMBLE_REFUSALS, **MULTISCRAMBLE_ANALYZE_REFUSALS}[case]
    pq.write_table(tamper(plan), root / "plan.parquet")

    with pytest.raises(ValueError) as caught:
        _analyze(root, method="multiscramble_sobol", **MULTISCRAMBLE_ANALYSIS)

    assert str(caught.value) == message
    assert not (root / "analysis-generation.json").exists()


@pytest.mark.parametrize("case", ["context-json", "a", "engine-version", "scrambles-order"])
def test_multiscramble_sobol_open_refuses_a_changed_plan(case: str, tmp_path: Path) -> None:
    plan = _published("multiscramble_sobol", tmp_path / "campaign")
    tamper, message = MULTISCRAMBLE_REFUSALS[case]

    with pytest.raises(ValueError) as caught:
        _open("multiscramble_sobol", tamper(plan))

    assert str(caught.value) == message


def test_multiscramble_sobol_open_refuses_another_method_and_an_empty_plan(
    tmp_path: Path,
) -> None:
    """``analyze`` refuses both earlier, with its own messages."""

    plan = _published("multiscramble_sobol", tmp_path / "campaign")

    with pytest.raises(ValueError, match=f"^{MULTISCRAMBLE_POSITION}$"):
        _open("multiscramble_sobol", _first("method", "sobol")(plan))
    with pytest.raises(ValueError, match=f"^{MULTISCRAMBLE_ROWS}$"):
        _open("multiscramble_sobol", plan.slice(0, 0))


@pytest.mark.parametrize("sizes", [[4, 8], [16, 32], [2**14]])
def test_multiscramble_sobol_open_counts_the_rows_before_it_draws(
    sizes: list[int], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before the contract and the columns are checked, too."""

    plan = _published("multiscramble_sobol", tmp_path / "campaign")

    def drawn(*args: object) -> None:
        raise AssertionError("the sample was drawn")

    monkeypatch.setattr(sensitivity_module, "sobol_unit_positions", drawn)

    changed = _scrambled_sample(sizes, MULTISCRAMBLE_SEEDS)(plan)
    for tamper in (
        lambda table: table,
        MULTISCRAMBLE_REFUSALS["contract"][0],
        MULTISCRAMBLE_REFUSALS["column-missing"][0],
    ):
        with pytest.raises(ValueError, match=f"^{MULTISCRAMBLE_ROWS}$"):
            _open("multiscramble_sobol", tamper(changed))
    with pytest.raises(AssertionError, match="^the sample was drawn$"):
        _open("multiscramble_sobol", plan)


def test_multiscramble_sobol_draws_each_scramble_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once to plan and once for the whole analysis, each from its own seed and in
    the declared order."""

    root, calls = tmp_path / "campaign", []
    real = sensitivity_module.sobol_unit_positions

    def counted(names, size, seed):  # type: ignore[no-untyped-def]
        calls.append((names, size, seed))
        return real(names, size, seed)

    monkeypatch.setattr(sensitivity_module, "sobol_unit_positions", counted)
    draws = [(("a", "b", "seed"), 16, seed) for seed in MULTISCRAMBLE_SEEDS]

    _completed_campaign(_multiscramble_sobol(root))
    assert calls == draws
    _analyze(root, method="multiscramble_sobol", **MULTISCRAMBLE_ANALYSIS)
    assert calls == draws * 2


def test_multiscramble_sobol_reports_duplicate_roles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Planning and reading share the generator, not the type nor the text of the
    error."""

    root = tmp_path / "campaign"
    build_plan(_multiscramble_sobol(root))
    real = sensitivity_module.sobol_unit_positions

    def repeated(*args):  # type: ignore[no-untyped-def]
        positions = real(*args)
        return [*positions, positions[0]]

    monkeypatch.setattr(sensitivity_module, "sobol_unit_positions", repeated)

    with pytest.raises(RuntimeError) as planning:
        build_plan(_multiscramble_sobol(tmp_path / "other"))
    with pytest.raises(ValueError) as reading:
        _analyze(root, method="multiscramble_sobol", **MULTISCRAMBLE_ANALYSIS)

    assert planning.type is multiscramble_plan_module.DuplicateRoles
    assert str(planning.value) == "SALib returned duplicate multi-scramble Sobol roles"
    assert type(reading.value) is ValueError
    assert str(reading.value) == "multi-scramble Sobol SALib roles are duplicate"


def test_multiscramble_sobol_keeps_the_errors_of_salib(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "campaign"
    build_plan(_multiscramble_sobol(root))

    def failing(*args: object) -> None:
        raise RuntimeError("SALib Sobol AB hybrid orientation changed")

    monkeypatch.setattr(sensitivity_module, "sobol_unit_positions", failing)

    for action in (
        lambda: build_plan(_multiscramble_sobol(tmp_path / "other")),
        lambda: _analyze(root, method="multiscramble_sobol", **MULTISCRAMBLE_ANALYSIS),
    ):
        with pytest.raises(RuntimeError, match="^SALib Sobol AB hybrid orientation changed$"):
            action()


def test_multiscramble_sobol_open_requires_a_contrast_at_each_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Here ``b`` only varies after the first checkpoint."""

    plan = _published("multiscramble_sobol", tmp_path / "campaign")
    real = sensitivity_module.sobol_unit_positions

    def flat(names, size, seed):  # type: ignore[no-untyped-def]
        return [
            (role, (point[0], 0.0, point[2]) if int(role.rsplit(":", 1)[1]) < 8 else point)
            for role, point in real(names, size, seed)
        ]

    monkeypatch.setattr(sensitivity_module, "sobol_unit_positions", flat)
    message = (
        "multi-scramble Sobol scramble 0, checkpoint 8: Sobol factor 'b' has no effective "
        "hybrid contrast after discrete projection; increase base_sample_size or change "
        "its domain"
    )

    with pytest.raises(ValueError) as reading:
        _open("multiscramble_sobol", plan)
    with pytest.raises(ValueError) as planning:
        build_plan(_multiscramble_sobol(tmp_path / "other"))

    assert str(reading.value) == str(planning.value) == message


def test_multiscramble_sobol_open_refuses_a_drawing_with_more_positions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _published("multiscramble_sobol", tmp_path / "campaign")
    real = multiscramble_module._multiscramble_sobol_positions

    def longer(definition: object) -> Iterator[Position]:
        for position in real(definition):
            yield position
        yield position._replace(role="scramble:4:A:row:0")

    monkeypatch.setattr(multiscramble_module, "_multiscramble_sobol_positions", longer)

    with pytest.raises(ValueError, match="^multi-scramble Sobol roles are incomplete$"):
        _open("multiscramble_sobol", plan)


PAYLOADS = {"none": ["x"], "both": ["x", "y"], "other": ["y"]}


def _multiscramble_structured(root: Path) -> MultiScrambleSobolDesign:
    return _multiscramble_sobol(
        root,
        list(PAYLOADS),
        base_config={"config": {"b": ["x"]}},
        structured_factors={"b": PAYLOADS},
    )


@pytest.mark.parametrize(
    "payloads",
    [dict(reversed(PAYLOADS.items())), {**PAYLOADS, "unused": ["z"]}],
    ids=["order", "unused"],
)
def test_multiscramble_sobol_analysis_compares_the_configurations_with_the_support(
    payloads: dict, tmp_path: Path
) -> None:
    """Changed wherever the plan seals them, with designIds that match."""

    root = tmp_path / "campaign"
    build_plan(_multiscramble_structured(root))
    plan = _scrambled_settings(structuredFactors={"b": payloads})(
        read_parquet(root / "plan.parquet")
    )
    generic = json.dumps({"b": payloads}, separators=(",", ":")).encode()
    pq.write_table(_sealed(b"structuredFactors", generic)(plan), root / "plan.parquet")

    with pytest.raises(
        ValueError, match="^structured factor 'b' labels do not exactly match sealed support$"
    ):
        _analyze(root, method="multiscramble_sobol", **MULTISCRAMBLE_ANALYSIS)


def test_multiscramble_sobol_designid_binds_the_configurations(tmp_path: Path) -> None:
    """The one of ``sobol`` does not."""

    build_plan(_multiscramble_structured(tmp_path / "campaign"))
    plan = read_parquet(tmp_path / "campaign" / "plan.parquet")

    opened = _open("multiscramble_sobol", plan)

    assert plan.schema.metadata[b"planSchemaVersion"] == b"3"
    design = json.loads(plan.schema.metadata[b"multiScrambleSobolDesign"])
    assert design["structuredFactors"] == {"b": PAYLOADS}
    assert opened.definition.design == design
    first = next(METHODS["multiscramble_sobol"].positions(opened.definition))
    assert first.preimage == {"design": design, "role": "scramble:0:A:row:0"}


def test_multiscramble_sobol_open_exposes_what_the_plan_seals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _published("multiscramble_sobol", tmp_path / "campaign")
    current = _multiscramble_sobol(tmp_path / "campaign")
    sealed = json.loads(plan.schema.metadata[b"multiScrambleSobolDesign"])

    opened = _open("multiscramble_sobol", plan)

    assert opened.scientific_contract == current.scientific_contract
    assert opened.numerical_engine == sealed["numericalEngine"]
    assert opened.pilot is False
    runs = sorted(set(plan["runId"].to_pylist()))
    tables = opened.tables([(run_id, "x", index**2 / 8) for index, run_id in enumerate(runs)])
    assert list(tables.outputs) == [
        "sensitivity",
        "byScramble",
        "convergence",
        "diagnostics",
        "levelSummary",
        "varianceShare",
    ]
    assert tables.sensitivity is tables.outputs["sensitivity"]
    assert tables.convergence is tables.outputs["convergence"]
    # The level tables have no bootstrap.
    for bound in ("eta2_ci_low", "eta2_ci_high"):
        assert set(tables.outputs["varianceShare"][bound].to_pylist()) == {None}


def test_multiscramble_sobol_diagnostics_count_the_rows_of_the_plan(tmp_path: Path) -> None:
    """Effective contrasts and repeated runs, counted again from the rows."""

    plan = _published("multiscramble_sobol", tmp_path / "campaign")
    rows = {row["role"]: row for row in plan.to_pylist()}
    runs = sorted(set(plan["runId"].to_pylist()))
    observations = [
        (run_id, name, index**2 / 8) for name in "xy" for index, run_id in enumerate(runs)
    ]

    outputs = _open("multiscramble_sobol", plan).tables(observations).outputs

    for item in outputs["byScramble"].to_pylist():
        base = [
            [
                rows[f"scramble:{item['scramble']}:{point}:row:{row}"][item["factor"]]
                for row in range(item["checkpoint"])
            ]
            for point in "AB"
        ]
        effective = sum(left != right for left, right in zip(*base))
        assert item["effective_contrasts"] == effective > 0
        assert item["effective_contrast_rate"] == effective / item["checkpoint"]
    for item in outputs["diagnostics"].to_pylist():
        used = [
            row["runId"]
            for role, row in rows.items()
            if role.startswith(f"scramble:{item['scramble']}:")
            and int(role.rsplit(":", 1)[1]) < item["checkpoint"]
        ]
        assert item["design_positions"] == len(used) == item["checkpoint"] * 8
        assert item["unique_run_ids"] == len(set(used))
        assert item["duplicate_fraction"] == 1 - len(set(used)) / len(used)
        assert item["maximum_multiplicity"] == max(map(used.count, used))


def test_multiscramble_sobol_open_accepts_rows_in_another_order(tmp_path: Path) -> None:
    plan = _published("multiscramble_sobol", tmp_path / "campaign")
    reordered = plan.take(pa.array([(7 * index + 5) % 512 for index in range(512)]))
    runs = sorted(set(plan["runId"].to_pylist()))
    rows = [(run_id, "x", index**2 / 8) for index, run_id in enumerate(runs)]

    first = _open("multiscramble_sobol", plan)
    second = _open("multiscramble_sobol", reordered)

    assert first.definition == second.definition
    expected, actual = first.tables(rows).outputs, second.tables(rows).outputs
    for role in ("sensitivity", "byScramble", "convergence", "diagnostics"):
        assert actual[role].equals(expected[role])


def test_multiscramble_sobol_tables_refuse_wrong_observations(tmp_path: Path) -> None:
    plan = _published("multiscramble_sobol", tmp_path / "campaign")
    opened = _open("multiscramble_sobol", plan)
    runs = sorted(set(plan["runId"].to_pylist()))
    rows = [(run_id, "x", index / 8) for index, run_id in enumerate(runs)]

    with pytest.raises(
        ValueError,
        match="^multiple indicator values for one multi-scramble Sobol runId$",
    ):
        opened.tables([*rows, rows[0]])
    with pytest.raises(
        ValueError, match="^multi-scramble Sobol indicator 'x' is incomplete$"
    ):
        opened.tables(rows[1:])
    with pytest.raises(
        ValueError, match="^Sobol indicator 'x' has constant or invalid variance$"
    ):
        opened.tables([(run_id, "x", 0.1) for run_id in runs])


def test_multiscramble_sobol_analysis_requires_a_complete_campaign(tmp_path: Path) -> None:
    root = tmp_path / "campaign"
    build_plan(_multiscramble_sobol(root))

    with pytest.raises(
        ValueError, match="^completeness_threshold must equal 1.0$"
    ):
        _analyze(
            root,
            method="multiscramble_sobol",
            completeness_threshold=0.5,
            **MULTISCRAMBLE_ANALYSIS,
        )
