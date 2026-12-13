"""The method interface, its registry, and the methods behind it."""

import ast
import copy
import importlib.metadata
import itertools
import json
import math
import pickle
import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import eqasim_sa.core.analyze as analyze_module
import eqasim_sa.core.methods.canonical_morris as morris_module
import eqasim_sa.core.methods.canonical_morris_plan as morris_plan_module
import eqasim_sa.core.methods.discrete_oat as oat_module
import eqasim_sa.core.methods.levels as levels_module
import eqasim_sa.core.methods.multiscramble_sobol as multiscramble_module
import eqasim_sa.core.methods.multiscramble_sobol_plan as multiscramble_plan_module
import eqasim_sa.core.methods.sobol as sobol_module
import eqasim_sa.core.plan as plan_module
import eqasim_sa.core.sensitivity as sensitivity_module
from eqasim_sa.adapters.method_config import METHOD_CONFIGS
from eqasim_sa.core.analyze import analyze
from eqasim_sa.core.figures.catalogue import FIGURES
from eqasim_sa.core.ledger import RunRecord
from eqasim_sa.core.methods.canonical_morris import CanonicalMorrisOptions
from eqasim_sa.core.methods.common import design_id
from eqasim_sa.core.methods.discrete_oat import DiscreteOATOptions, _validate_trajectories
from eqasim_sa.core.methods.discrete_oat_plan import DiscreteOATDefinition
from eqasim_sa.core.methods.grid import GridOptions
from eqasim_sa.core.methods.method import Cost, OpenedPlan, Position, SettingError
from eqasim_sa.core.methods.multiscramble_sobol import MultiScrambleSobolOptions
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.methods.sobol import SobolOptions
from eqasim_sa.core.plan import (
    CanonicalMorrisDesign,
    Design,
    DiscreteOATDesign,
    GridDesign,
    MultiScrambleSobolDesign,
    SobolDesign,
    build_plan,
    estimate_plan,
    load_run_specs,
)
from eqasim_sa.utils.arrow import read_parquet
from tests.provenance_helpers import (
    OPTIONS_TYPES,
    context_hash,
    execution_evidence,
    scientific_indicator,
    tv_table,
    write_artifact,
    write_verified_run,
)
from tests.test_canonical_morris_plan import canonical_design
from tests.test_multiscramble_sobol_plan import multiscramble_design
from tests.test_plan import design, discrete_oat_design, sobol_design
from tests.test_structured_configurations import CONFIGURATIONS, _grid_design


Tamper = Callable[[pa.Table], pa.Table]


def _grid(root: Path) -> GridDesign:
    return design(root, factors={"b": ["y", "z", "x"], "a": [2.5, 1.5]}, seeds=(42, 41))


def _discrete_oat(root: Path) -> DiscreteOATDesign:
    """T = 3, D = 2, R = 2. The seeds are not sorted: the plan does not seal them."""

    return discrete_oat_design(root, seeds=(42, 41))


def _sobol(root: Path) -> SobolDesign:
    """N = 8, D = 3 with the seed."""

    return sobol_design(
        root,
        factors={"b": ["y", "z", "x"], "a": [2, 1]},
        seeds=(103, 101, 102),
        base_sample_size=8,
    )


def _canonical_morris(root: Path, phase: str = "pilot") -> CanonicalMorrisDesign:
    """T = 4, D = 3, R = 2. Seeds and supports are not sorted."""

    original = canonical_design(
        root,
        factors={"b": ["low", "high", "middle"], "a": [20, 10], "c": [1.5, 4.0, 0.5]},
        seeds=(42, 41),
        trajectories=4,
        convergence_checkpoints=(2, 4),
    )
    contract = copy.deepcopy(original.scientific_contract)
    if phase == "production":
        contract["charter"]["stochastic"]["allocation"].update(
            phase=phase, selected_replications=2, provenance="Pilot campaign"
        )
    return replace(original, scientific_contract=contract)


def _multiscramble_sobol(
    root: Path, support: list | None = None, **changes: object
) -> MultiScrambleSobolDesign:
    """S = 4, N = 16, D = 3 with the seed. Seeds, scrambles and supports are not
    sorted. ``support`` is the one of the factor ``b``."""

    original = multiscramble_design(root)
    factors = {"b": support or ["y", "z", "x"], "a": [2, 1]}
    distribution = {**original.distributions["a"], "provenance": "declared support for b"}
    contract = copy.deepcopy(original.scientific_contract)
    contract["charter"]["budget"]["maximum_runs"] = 1000
    inventory = contract["charter"]["uncertainty"]["inventory"]["parameters"]
    inventory.insert(1, {**inventory[0], "name": "b"})
    parameter_a, parameter_seed = contract["parameters"]
    parameter_a["support"], parameter_seed["support"] = factors["a"], [103, 101]
    contract["parameters"].insert(
        1, {"name": "b", "support": factors["b"], "distribution": distribution}
    )
    return replace(
        original,
        factors=factors,
        seeds=(103, 101),
        distributions={**original.distributions, "b": distribution},
        scientific_contract=contract,
        base_sample_sizes=(8, 16),
        scramble_seeds=(22, 2, 24, 13),
        **changes,
    )


# The analysis settings of each method.
OPTIONS: dict[str, object] = {
    "grid": GridOptions(),
    "discrete_oat": DiscreteOATOptions(),
    "sobol": SobolOptions(7, 0.9),
    "canonical_morris": CanonicalMorrisOptions(101, 0.95, (2, 4), 2),
    "multiscramble_sobol": MultiScrambleSobolOptions(0.95),
}
MULTISCRAMBLE_ANALYSIS = {
    "seed_role": "factor", "options": OPTIONS["multiscramble_sobol"]
}
SOBOL_ANALYSIS = {"seed_role": "factor", "options": OPTIONS["sobol"]}
MORRIS_ANALYSIS = {"options": OPTIONS["canonical_morris"]}
ANALYSIS: dict[str, dict] = {
    "sobol": SOBOL_ANALYSIS,
    "canonical_morris": MORRIS_ANALYSIS,
    "multiscramble_sobol": MULTISCRAMBLE_ANALYSIS,
}
# The output behind the indicator, where the plan seals a primary indicator.
ARTIFACTS = {"canonical_morris": "value"}


def _open(name: str, plan: pa.Table) -> OpenedPlan:
    return METHODS[name].open(plan, OPTIONS[name])


def _completed_campaign(current: Design) -> pa.Table:
    """Publish the plan and its completed runs."""

    build_plan(current)
    root = current.campaign_root
    plan = read_parquet(root / "plan.parquet")
    runs = {row["runId"]: row for row in plan.to_pylist()}
    artifact = ARTIFACTS.get(current.method, "age")
    scientific = hasattr(current, "scientific_contract")
    evidence = execution_evidence(current.context_hash) if scientific else None
    for index, row in enumerate(runs.values()):
        write_artifact(root / "archives" / row["runId"], artifact, tv_table(index / 32))
        parameters = {name: row[name] for name in sorted(current.factors)}
        write_verified_run(
            root,
            RunRecord(
                row["runId"], "test", row["seed"], row["contextHash"], "node", 1.0, parameters
            ),
            evidence,
        )
    return plan


def _analyze(root: Path, **changes):  # type: ignore[no-untyped-def]
    method = changes.get("method", "grid")
    options = {
        "campaign": "test",
        "completeness_threshold": 1.0,
        "method": method,
        "options": OPTIONS.get(method),
        **changes,
    }
    artifact = ARTIFACTS.get(method, "age")
    return analyze(root, (scientific_indicator(artifact),), **options)


def _column(name: str, change: Callable[[list], list], kind: pa.DataType | None = None) -> Tamper:
    def tamper(plan: pa.Table) -> pa.Table:
        index = plan.schema.get_field_index(name)
        values = change(plan[name].to_pylist())
        column = pa.array(values, type=kind or plan.schema.field(name).type)
        changed = plan.schema.field(name).with_type(column.type)
        return plan.set_column(index, changed.with_nullable(None in values), column)

    return tamper


def _first(name: str, value: object) -> Tamper:
    """Change one cell: the one of the first row."""

    return _column(name, lambda values: [value, *values[1:]])


def _every(name: str, value: object) -> Tamper:
    return _column(name, lambda values: [value] * len(values))


def _sealed(key: bytes, value: bytes | None) -> Tamper:
    def tamper(plan: pa.Table) -> pa.Table:
        metadata = dict(plan.schema.metadata)
        metadata[key] = value
        if value is None:
            del metadata[key]
        return plan.replace_schema_metadata(metadata)

    return tamper


SCHEMA = "Grid plan schema, column order, or null values are invalid"
TYPES = "Grid fixed plan schema types are invalid"
METADATA = "Grid plan metadata is missing or unsupported"
DESIGN_ID = "Grid designId must be unique lowercase hexadecimal"
IDENTITY = "Grid frozen row identity is invalid"
FACTOR_A = "Grid factor 'a' contains an invalid scalar"

# What the Grid plan validation refuses, with its whole message.
GRID_REFUSALS: dict[str, tuple[Tamper, str]] = {
    "columns-swapped": (
        lambda plan: plan.select(
            ["method", "designId", *plan.column_names[2:]]
        ),
        SCHEMA,
    ),
    "column-missing": (lambda plan: plan.drop_columns(["role"]), SCHEMA),
    "designId-null": (_first("designId", None), SCHEMA),
    "seed-null": (_first("seed", None), SCHEMA),
    "factor-null": (_first("a", None), SCHEMA),
    "designId-type": (_column("designId", list, pa.large_string()), TYPES),
    "role-type": (_column("role", list, pa.large_string()), TYPES),
    "seed-type": (_column("seed", list, pa.int32()), TYPES),
    "contextHash-type": (_column("contextHash", list, pa.large_string()), TYPES),
    "designId-uppercase": (_first("designId", "A" * 32), DESIGN_ID),
    "designId-duplicate": (
        _column("designId", lambda values: [values[1], *values[1:]]),
        DESIGN_ID,
    ),
    "role": (_first("role", "start"), IDENTITY),
    "runId": (_first("runId", "A" * 32), IDENTITY),
    "contextHash-empty": (_first("contextHash", ""), IDENTITY),
    "contextHash": (
        _first("contextHash", "f" * 64),
        "Grid contextHash does not match sealed contextDescriptor",
    ),
    "factor-nan": (_first("a", float("nan")), FACTOR_A),
    "factor-infinite": (_first("a", float("inf")), FACTOR_A),
    "factor-boolean": (
        _column("a", lambda values: [True] * len(values), pa.bool_()),
        FACTOR_A,
    ),
    "metadata-extra": (_sealed(b"extra", b"1"), METADATA),
    "metadata-missing": (_sealed(b"modelDocument", None), METADATA),
    "metadata-schema": (_sealed(b"planSchemaVersion", b"2"), METADATA),
    "metadata-canonicalization": (_sealed(b"canonicalizationVersion", b"2"), METADATA),
    "metadata-outputs": (
        _sealed(b"outputsDeclaration", b"[ ]"),
        "plan outputsDeclaration metadata is invalid",
    ),
    "metadata-model": (
        _sealed(b"modelDocument", b"{}"),
        "plan modelDocument metadata is invalid",
    ),
    "context-json": (
        _sealed(b"contextDescriptor", b"{"),
        "Grid contextDescriptor metadata is invalid",
    ),
    "context-keys": (
        _sealed(b"contextDescriptor", b"{}"),
        "Grid contextDescriptor must contain exactly four string keys",
    ),
    "context-canonical": (
        lambda plan: _sealed(
            b"contextDescriptor", plan.schema.metadata[b"contextDescriptor"] + b" "
        )(plan),
        "Grid contextDescriptor metadata is not canonical",
    ),
}


CONFIGURATIONS_BY_FACTOR = {"matching_attributes": CONFIGURATIONS}
STRUCTURED = {
    "base_config": {"config": {"matching_attributes": ["sex"]}},
    "factors": {"matching_attributes": list(CONFIGURATIONS)},
    "structured_factors": CONFIGURATIONS_BY_FACTOR,
}
LEVELS = "discrete OAT factor 'b' needs two or more numeric levels of the same type"
FINITE = "discrete OAT factor 'b' levels must be finite"
ORDERED = "discrete OAT factor 'b' levels must be distinct and strictly increasing"
SPREAD = (
    "discrete OAT factor 'b' range and normalized deltas must be finite and representable"
)
SCALAR = "factor 'b' values must be finite int64 or non-empty strings without NUL"
NO_FACTOR = "at least one factor is required"


def _b(*values: object) -> dict:
    return {"factors": {"b": list(values), "a": [0, 2, 5]}}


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


MORRIS_LEVELS = "levels must be an even integer greater than or equal to 4"
MORRIS_TRAJECTORIES = "trajectories must be an integer at least 2"
MORRIS_CANDIDATES = (
    "candidate_trajectories must be an integer strictly greater than trajectories "
    "and at most 500"
)
MORRIS_UNIVERSE = "candidate_trajectories exceeds canonical candidate count 32"
MORRIS_CHECKPOINTS = (
    "convergence_checkpoints must be sorted unique integers at least 2 ending at trajectories"
)
MORRIS_TOP_K = "screening_top_k must be a positive integer no greater than factor count"
MORRIS_BUDGET = (
    "canonical Morris candidate selection exceeds the deterministic "
    "distance-computation budget"
)
MORRIS_WORK = (
    "canonical Morris bootstrap work exceeds the operational safe cap of 50000000 work cells"
)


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
    "oat-mixed-types": (discrete_oat_design, _b(1, 2.0), TypeError, LEVELS),
    "oat-booleans": (discrete_oat_design, _b(False, True), TypeError, LEVELS),
    "oat-texts": (discrete_oat_design, _b("x", "y"), TypeError, LEVELS),
    "oat-null": (discrete_oat_design, _b(None, None), TypeError, LEVELS),
    "oat-one-level": (discrete_oat_design, _b(1), TypeError, LEVELS),
    "oat-nan": (discrete_oat_design, _b(0.0, math.nan), ValueError, FINITE),
    "oat-infinite": (discrete_oat_design, _b(0.0, math.inf), ValueError, FINITE),
    "oat-equal-levels": (discrete_oat_design, _b(1, 1), ValueError, ORDERED),
    "oat-decreasing": (discrete_oat_design, _b(2, 1), ValueError, ORDERED),
    "oat-spread": (discrete_oat_design, _b(-1e308, 1e308), ValueError, SPREAD),
    "oat-int64": (discrete_oat_design, _b(0, 2**63), ValueError, SCALAR),
    "oat-no-level": (
        discrete_oat_design, _b(), ValueError, "factor 'b' values must be a non-empty list"
    ),
    "oat-level-tuple": (
        discrete_oat_design,
        {"factors": {"b": (1, 2)}},
        ValueError,
        "factor 'b' values must be a non-empty list",
    ),
    "oat-levels-missing": (
        discrete_oat_design,
        {"factors": {"b": None}},
        ValueError,
        "factor 'b' values must be a non-empty list",
    ),
    "oat-reserved-name": (
        discrete_oat_design,
        {"factors": {"seed": [1, 2]}},
        ValueError,
        "invalid or reserved factor name: 'seed'",
    ),
    "oat-no-factor": (discrete_oat_design, {"factors": {}}, ValueError, NO_FACTOR),
    "oat-structured": (
        discrete_oat_design,
        STRUCTURED,
        ValueError,
        "discrete_oat does not support structured factors",
    ),
    "oat-no-seed": (
        discrete_oat_design,
        {"seeds": ()},
        ValueError,
        "seeds must be non-empty signed int64 values",
    ),
    "oat-trajectories": (
        discrete_oat_design,
        {"trajectories": True},
        SettingError,
        "trajectories must be a strictly positive integer",
    ),
    "oat-design-seed": (
        discrete_oat_design,
        {"design_seed": 2**63},
        SettingError,
        "design_seed must be a signed int64",
    ),
    "oat-candidates": (
        discrete_oat_design,
        {"trajectories": 17},
        SettingError,
        "trajectories exceeds discrete OAT candidate count 16",
    ),
    "oat-cap": (
        discrete_oat_design,
        {"trajectories": 10**6},
        ValueError,
        "discrete_oat allocation exceeds the safe cap of 1000000 design positions",
    ),
    "grid-no-factor": (design, {"factors": {}}, ValueError, NO_FACTOR),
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
    "multiscramble-one-level": (
        multiscramble_design, _b(1), ValueError, "factor 'b' needs two or more values"
    ),
    "multiscramble-equal-levels": (
        multiscramble_design, _b(1, 1), ValueError, "factor 'b' values must be distinct"
    ),
    "sobol-seed-factor": (
        sobol_design,
        {"factors": {"seed": [1, 2], "a": [1, 2]}},
        ValueError,
        "SobolDesign factors must not contain the special factor seed",
    ),
    "sobol-no-factor": (
        sobol_design,
        {"factors": {}},
        ValueError,
        "Sobol requires at least two factors including seed",
    ),
    "sobol-seed-not-a-list": (
        sobol_design,
        {"factors": {"seed": None}},
        ValueError,
        "SobolDesign factors must not contain the special factor seed",
    ),
    "sobol-one-level": (
        sobol_design, _b(1), ValueError, "factor 'b' needs two or more values"
    ),
    "sobol-equal-levels": (
        sobol_design, _b(1, 1), ValueError, "factor 'b' values must be distinct"
    ),
    "sobol-equal-labels": (
        sobol_design,
        {
            "base_config": {"config": {"b": ["sex"]}},
            "factors": {"b": ["x", "x"]},
            "structured_factors": {"b": {"x": ["sex"]}},
        },
        ValueError,
        "factor 'b' values must be distinct",
    ),
    "sobol-mixed-types": (
        sobol_design, _b(1, 1.0), TypeError, "factor 'b' levels must have the same type"
    ),
    "sobol-null": (sobol_design, _b(None, None), TypeError, "factor 'b' must be scalar"),
    "sobol-one-seed": (
        sobol_design,
        {"seeds": (101,)},
        SettingError,
        "seeds requires at least two values for sobol",
    ),
    "sobol-no-seed": (
        sobol_design,
        {"seeds": ()},
        ValueError,
        "seeds must be non-empty signed int64 values",
    ),
    "sobol-equal-seeds": (
        sobol_design, {"seeds": (101, 101)}, ValueError, "seeds must be unique"
    ),
    "sobol-too-many-factors": (
        sobol_design,
        {"factors": {f"f{index}": [0, 1] for index in range(10_600)}},
        ValueError,
        "Sobol supports at most 10600 factors",
    ),
    "sobol-size": (
        sobol_design,
        {"base_sample_size": 1},
        SettingError,
        "base_sample_size must be a power of two greater than or equal to 2",
    ),
    "sobol-size-type": (
        sobol_design,
        {"base_sample_size": 4.0},
        SettingError,
        "base_sample_size must be a power of two greater than or equal to 2",
    ),
    "sobol-size-power": (
        sobol_design,
        {"base_sample_size": 6},
        SettingError,
        "base_sample_size must be a power of two greater than or equal to 2",
    ),
    "sobol-size-int64": (
        sobol_design,
        {"base_sample_size": 2**60},
        ValueError,
        "Sobol N(2D+2) must fit in signed int64",
    ),
    "sobol-design-seed": (
        sobol_design,
        {"design_seed": 2**64},
        SettingError,
        "design_seed must be an unsigned 64-bit integer",
    ),
    "sobol-cap": (
        sobol_design,
        {"base_sample_size": 2**17},
        ValueError,
        "sobol allocation exceeds the safe cap of 1000000 design positions",
    ),
    # 753 664 positions of 27 columns: ``seed`` is one of the six fixed ones.
    "sobol-cells": (
        sobol_design,
        {
            "base_sample_size": 2**14,
            "factors": {f"f{index}": [0, 1] for index in range(21)},
        },
        ValueError,
        "sobol allocation exceeds the safe cap of 20000000 table cells",
    ),
    "sobol-no-contrast": (
        sobol_design,
        {"factors": {"a": [1, 2], "b": ["x", "y"]}, "seeds": (1, 2), "base_sample_size": 2},
        ValueError,
        "Sobol factor 'a' has no effective hybrid contrast after discrete projection; "
        "increase base_sample_size or change its domain",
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


def test_the_registry_names_its_methods() -> None:
    assert list(METHODS) == [
        "grid", "discrete_oat", "sobol", "canonical_morris", "multiscramble_sobol"
    ]
    assert all(method.name == name for name, method in METHODS.items())


def test_the_other_lists_name_the_registered_methods(tmp_path: Path) -> None:
    with pytest.raises(ValueError) as caught:
        build_plan(replace(_grid(tmp_path), method="other"))

    message = str(caught.value)
    assert message == (
        "method must be grid, discrete_oat, canonical_morris, sobol or multiscramble_sobol"
    )
    assert set(re.findall(r"\w+", message.removeprefix("method must be"))) == {*METHODS, "or"}
    assert set(METHOD_CONFIGS) == set(METHODS)
    assert {spec.method for spec in FIGURES} == {None, *METHODS}


def test_each_configuration_lists_its_keys_once() -> None:
    for settings in METHOD_CONFIGS.values():
        for keys in (settings.EXPERIMENT_KEYS, settings.ANALYSIS_KEYS):
            assert len(set(keys)) == len(keys)
        assert settings.EXPERIMENT_KEYS[:2] == ("method", "seeds")
        assert "completeness_threshold" in settings.ANALYSIS_KEYS


# Settings within their limits: a design and the options that it seals.
WITHIN_LIMITS: dict[str, dict] = {
    "grid": {},
    "discrete_oat": {"trajectories": 2, "design_seed": 1},
    "sobol": {
        "base_sample_size": 4,
        "design_seed": 1,
        "bootstrap_resamples": 1,
        "confidence_level": 0.9,
    },
    "canonical_morris": {
        "levels": 4,
        "trajectories": 4,
        "candidate_trajectories": 8,
        "design_seed": 1,
        "bootstrap_resamples": 100,
        "confidence_level": 0.9,
        "convergence_checkpoints": (2, 4),
        "screening_top_k": 1,
    },
    "multiscramble_sobol": {
        "base_sample_sizes": (2, 4),
        "scramble_seeds": (1, 2, 3, 4),
        "confidence_level": 0.9,
    },
}
BAD_LEVELS = [0.0, 1.0, 1, None, math.nan, math.inf]


@pytest.mark.parametrize("method", list(METHODS))
def test_the_limits_accept_valid_settings(method: str) -> None:
    module = sys.modules[type(METHODS[method]).__module__]
    module.experiment_limits(WITHIN_LIMITS[method])
    module.option_limits(WITHIN_LIMITS[method])


@pytest.mark.parametrize(
    "method, section, field, value",
    [
        (method, section, field, value)
        for method, section, field, values in [
            ("discrete_oat", "experiment", "trajectories", [0, -1, 1.0, True, None]),
            ("discrete_oat", "experiment", "design_seed", [2**63, -(2**63) - 1, 1.0]),
            ("sobol", "experiment", "base_sample_size", [1, 3, 4.0, True, None]),
            ("sobol", "experiment", "design_seed", [-1, 2**64, 1.0, None]),
            ("sobol", "analysis", "bootstrap_resamples", [0, 100_001, 9.0, None]),
            ("sobol", "analysis", "confidence_level", BAD_LEVELS),
            ("canonical_morris", "experiment", "levels", [2, 5, 4.0, None]),
            ("canonical_morris", "experiment", "trajectories", [1, 4.0, True, None]),
            ("canonical_morris", "experiment", "candidate_trajectories", [4, 501, 8.0]),
            ("canonical_morris", "experiment", "design_seed", [2**63, None]),
            ("canonical_morris", "analysis", "bootstrap_resamples", [99, 100_001]),
            ("canonical_morris", "analysis", "confidence_level", BAD_LEVELS),
            (
                "canonical_morris",
                "analysis",
                "convergence_checkpoints",
                [(), [2, 4], (1, 4), (4, 2), (2, 2, 4), (2, 3), (2.0, 4), None],
            ),
            ("canonical_morris", "analysis", "screening_top_k", [0, 1.0, True, None]),
            (
                "multiscramble_sobol",
                "experiment",
                "base_sample_sizes",
                [(), [2, 4], (1, 2), (2, 8), (4, 2), (2, 2), (3, 6), (2.0, 4), None],
            ),
            (
                "multiscramble_sobol",
                "experiment",
                "scramble_seeds",
                [(1, 2, 3), (1, 2, 3, 3), (1, 2, 3, -1), (1, 2, 3, 2**64), [1, 2, 3, 4]],
            ),
            ("multiscramble_sobol", "analysis", "confidence_level", BAD_LEVELS),
        ]
        for value in values
    ],
)
def test_numeric_limits_live_in_the_method(
    method: str, section: str, field: str, value: object
) -> None:
    module = sys.modules[type(METHODS[method]).__module__]
    limits = module.experiment_limits if section == "experiment" else module.option_limits

    with pytest.raises(SettingError) as caught:
        limits({**WITHIN_LIMITS[method], field: value})

    assert caught.value.field == field
    assert str(caught.value) == f"{field} {caught.value.reason}"


def test_multiscramble_refuses_more_factors_than_its_generator_has() -> None:
    limits = multiscramble_module.design_limits
    message = "^multi-scramble Sobol requires 2 to 10600 factors including seed$"
    for dimensions in (1, 10_601):
        with pytest.raises(ValueError, match=message):
            limits((2,), 4, dimensions)
    limits((2,), 4, 2)


def test_a_setting_error_crosses_a_process() -> None:
    error = pickle.loads(pickle.dumps(SettingError("levels", "must be even")))

    assert (error.field, error.reason) == ("levels", "must be even")
    assert str(error) == "levels must be even"


@pytest.mark.parametrize("method", list(METHODS))
def test_a_method_refuses_the_options_of_another(method: str) -> None:
    expected = type(OPTIONS[method]).__name__
    for name, options in {**OPTIONS, "none": None}.items():
        if name == method:
            METHODS[method].validate_options(options)
            continue
        with pytest.raises(TypeError) as caught:
            METHODS[method].validate_options(options)
        assert str(caught.value) == f"{method} analysis requires {expected}"


def test_the_commands_treat_a_method_by_its_attributes() -> None:
    assert [name for name, method in METHODS.items() if method.distinct_runs] == ["grid"]
    assert [name for name, method in METHODS.items() if method.warns_capacity] == [
        "sobol", "multiscramble_sobol"
    ]


# A method is named by its own code and by the lists of what is published for it.
NAMED_HERE = (
    "core/methods/",  # the methods and their registry
    "adapters/method_config/",  # their configuration
    "core/analysis_outputs.py",  # the output catalogue
    "core/figures/catalogue.py",  # the figure catalogue
    "core/charter.py",  # the stopping criterion of each method
    "core/reporting.py",  # the sentences of the governed report
    "adapters/project_init.py",  # the starter files
)


def test_method_names_stay_where_they_belong() -> None:
    source = Path(plan_module.__file__).parents[1]
    places: dict[str, list[int]] = {}
    for path in sorted(source.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value in METHODS:
                    name = path.relative_to(source).as_posix()
                    places.setdefault(name, []).append(node.lineno)

    misplaced = [
        f"{name}:{line}"
        for name, lines in places.items()
        if not name.startswith(NAMED_HERE)
        for line in lines
    ]
    assert not misplaced
    unused = [place for place in NAMED_HERE if not any(n.startswith(place) for n in places)]
    assert not unused


def test_the_commands_refuse_a_method_that_is_not_registered(tmp_path: Path) -> None:
    root = tmp_path / "campaign"
    build_plan(_grid(root))
    plan = read_parquet(root / "plan.parquet")

    with pytest.raises(ValueError, match="^unsupported estimate method: other$"):
        estimate_plan(1, ("a",), 1, ((1.0, 1, 1),), 1, "other", None)
    for tamper, actual in ((lambda table: table, "grid"), (_every("method", "other"), "other")):
        pq.write_table(tamper(plan), root / "plan.parquet")
        with pytest.raises(ValueError) as caught:
            _analyze(root, method="other")
        assert str(caught.value) == (
            f"plan method {actual} is incompatible with requested method other"
        )


def test_the_registry_loads_neither_its_users_nor_the_numerical_libraries() -> None:
    """Otherwise ``campaign_folder`` and ``analysis_outputs`` could not take the
    method names from the registry, and the command line would start slowly."""

    users = ("analysis_outputs", "analyze", "campaign_folder", "figures", "plan")
    unwanted = ["scipy", "SALib", *(f"eqasim_sa.core.{name}" for name in users)]
    code = (
        "import sys, eqasim_sa.core.methods.registry\n"
        f"print([name for name in {unwanted} if name in sys.modules])"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"


DESIGNS: dict[str, Callable[[Path], Design]] = {
    "grid": _grid,
    "discrete_oat": _discrete_oat,
    "sobol": _sobol,
    "canonical_morris": _canonical_morris,
    "multiscramble_sobol": _multiscramble_sobol,
}
COSTS = {
    "grid": Cost({"R": 2, "L": {"a": 2, "b": 3}}, 12),
    "discrete_oat": Cost({"D": 2, "T": 3, "R": 2}, 18),
    "sobol": Cost({"D": 3, "N": 8}, 64),
    "canonical_morris": Cost({"D": 3, "T": 4, "R": 2}, 32),
    "multiscramble_sobol": Cost({"D": 3, "N": 16, "S": 4}, 512),
}
# The methods whose plan seals its definition: each row can be computed again.
SEALED = ("discrete_oat", "sobol", "canonical_morris", "multiscramble_sobol")


def _published(name: str, root: Path) -> pa.Table:
    build_plan(DESIGNS[name](root))
    return read_parquet(root / "plan.parquet")


@pytest.mark.parametrize("name", COSTS)
def test_cost(name: str, tmp_path: Path) -> None:
    method = METHODS[name]

    cost = method.cost(DESIGNS[name](tmp_path / "campaign"))

    assert cost == COSTS[name]
    assert len(_published(name, tmp_path / "campaign")) == cost.positions
    method.check_cost(cost)
    with pytest.raises(ValueError):
        method.check_cost(Cost(cost.inputs, cost.positions + 1))


@pytest.mark.parametrize(
    "column", ["designId", "role", "runId", "seed", "contextHash", "a"]
)
@pytest.mark.parametrize("name", SEALED)
def test_open_refuses_each_changed_column(name: str, column: str, tmp_path: Path) -> None:
    """One cell takes another value that is valid on its own."""

    plan = _published(name, tmp_path / "campaign")
    _open(name, plan)

    def change(values: list) -> list:
        others = [value for value in values if value != values[0]]
        return [others[0] if others else "f" * 64, *values[1:]]

    with pytest.raises(ValueError):
        _open(name, _column(column, change)(plan))


@pytest.mark.parametrize("name", SEALED)
def test_positions_survive_the_round_trip(name: str, tmp_path: Path) -> None:
    method, current = METHODS[name], DESIGNS[name](tmp_path / "campaign")
    plan = _published(name, tmp_path / "campaign")
    sealed = method.seal(current, method.validate(current))

    planned = list(method.positions(sealed.definition))

    assert list(method.positions(_open(name, plan).definition)) == planned
    factors = plan.column_names[plan.column_names.index("contextHash") + 1 :]
    assert [(*item.values, item.seed, item.role) for item in planned] == [
        tuple(row[column] for column in (*factors, "seed", "role"))
        for row in plan.to_pylist()
    ]


def _record(
    monkeypatch: pytest.MonkeyPatch, calls: list[str], owner: object, name: str, label: str
) -> None:
    """Note each call of ``owner.name``; consecutive ones count once."""

    real = getattr(owner, name)

    def recorded(*args, **kwargs):  # type: ignore[no-untyped-def]
        if calls[-1:] != [label]:
            calls.append(label)
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, recorded)


def _recorded_method(
    monkeypatch: pytest.MonkeyPatch, module, name: str  # type: ignore[no-untyped-def]
) -> list[str]:
    """Register, for ``module``, a method that notes every call it receives."""

    calls: list[str] = []
    parent = type(METHODS[name])

    def noting(hook: str) -> Callable:
        def call(self, *args):  # type: ignore[no-untyped-def]
            calls.append(hook)
            return getattr(parent, hook)(self, *args)

        return call

    hooks = {hook: noting(hook) for hook in vars(parent) if callable(getattr(parent, hook))}
    monkeypatch.setattr(module, "METHODS", {name: type("Recorded", (parent,), hooks)()})
    return calls


@pytest.mark.parametrize("name", DESIGNS)
def test_planning_calls_the_method_in_this_order(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The caps come before ``validate``, which may be expensive."""

    calls = _recorded_method(monkeypatch, plan_module, name)
    _record(monkeypatch, calls, plan_module, "_scalar", "(factors)")
    _record(monkeypatch, calls, plan_module, "_outputs_declaration", "(outputs)")
    _record(monkeypatch, calls, plan_module, "_validate_plan_allocation", "(caps)")

    build_plan(DESIGNS[name](tmp_path / "campaign"))

    assert calls == [
        "check_factors",
        "(factors)",
        "(outputs)",
        "check_settings",
        "(caps)",
        "cost",
        "validate",
        "cost",  # the number of positions, for the budget
        "(outputs)",
        "seal",
        "positions",
    ]


@pytest.mark.parametrize("descriptive_only", [False, True])
@pytest.mark.parametrize("name", DESIGNS)
def test_analysis_opens_the_plan_once(
    name: str, descriptive_only: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "campaign"
    _completed_campaign(DESIGNS[name](root))
    calls = _recorded_method(monkeypatch, analyze_module, name)
    _record(monkeypatch, calls, analyze_module.CampaignSnapshot, "inspect_plan", "(plan)")
    _record(monkeypatch, calls, analyze_module.CampaignSnapshot, "capture", "(runs)")

    _analyze(
        root, method=name, descriptive_only=descriptive_only, **ANALYSIS.get(name, {})
    )

    assert calls[:4] == ["validate_options", "(plan)", "open", "(runs)"]
    assert calls.count("validate_options") == calls.count("open") == 1


def test_grid_flags() -> None:
    grid = METHODS["grid"]

    assert grid.seed_role is None and not grid.scientific
    assert not grid.requires_complete and not grid.requires_indicator


def test_grid_positions_are_the_published_rows(tmp_path: Path) -> None:
    grid, current = METHODS["grid"], _grid(tmp_path / "campaign")
    build_plan(current)
    rows = read_parquet(tmp_path / "campaign" / "plan.parquet").to_pylist()

    positions = list(grid.positions(grid.seal(current, ("a", "b")).definition))

    assert [(*item.values, item.seed, item.role) for item in positions] == [
        (row["a"], row["b"], row["seed"], row["role"]) for row in rows
    ]
    assert positions[3].preimage == {
        "factors": [{"levelIndex": 0, "name": "a"}, {"levelIndex": 1, "name": "b"}],
        "replicationIndex": 1,
    }


def test_grid_positions_are_generated_one_at_a_time(tmp_path: Path) -> None:
    names = tuple(f"f{index:02}" for index in range(40))
    current = design(tmp_path, factors={name: [0, 1] for name in names})
    grid = METHODS["grid"]

    positions = grid.positions(grid.seal(current, names).definition)

    assert [item.seed for item in itertools.islice(positions, 3)] == [41, 42, 41]


def test_grid_open_exposes_what_the_plan_seals(tmp_path: Path) -> None:
    plan = _completed_campaign(_grid(tmp_path / "campaign"))

    opened = METHODS["grid"].open(plan, None)

    # A Grid plan seals neither its levels nor their order.
    assert opened.definition is None
    assert opened.scientific_contract is None and opened.numerical_engine is None
    assert opened.pilot is False
    tables = opened.tables([(plan["runId"][0].as_py(), "indicator", 1.0)])
    assert list(tables.outputs) == ["levelSummary", "varianceShare"]
    assert tables.sensitivity is None and tables.convergence is None


@pytest.mark.parametrize("case", GRID_REFUSALS)
def test_grid_open_refuses_a_changed_plan(case: str, tmp_path: Path) -> None:
    build_plan(_grid(tmp_path / "campaign"))
    plan = read_parquet(tmp_path / "campaign" / "plan.parquet")
    tamper, message = GRID_REFUSALS[case]
    METHODS["grid"].open(plan, None)

    with pytest.raises(ValueError) as caught:
        METHODS["grid"].open(tamper(plan), None)

    assert str(caught.value) == message


def test_grid_open_refuses_another_method_and_an_empty_plan(tmp_path: Path) -> None:
    """``analyze`` refuses both earlier, with its own messages."""

    build_plan(_grid(tmp_path / "campaign"))
    plan = read_parquet(tmp_path / "campaign" / "plan.parquet")

    with pytest.raises(ValueError, match=f"^{IDENTITY}$"):
        METHODS["grid"].open(_first("method", "sobol")(plan), None)
    with pytest.raises(ValueError, match="^Grid plan contextHash values are inconsistent$"):
        METHODS["grid"].open(plan.slice(0, 0), None)


# Refused by ``analyze`` before the Grid validation.
ANALYZE_REFUSALS: dict[str, tuple[Tamper, str]] = {
    "context-json": (
        GRID_REFUSALS["context-json"][0],
        "plan contextDescriptor is invalid",
    ),
    "method": (
        _first("method", "sobol"),
        "plan method mixed is incompatible with requested method grid",
    ),
}


@pytest.mark.parametrize("case", [*GRID_REFUSALS, "method"])
def test_grid_analysis_refuses_a_changed_plan(case: str, tmp_path: Path) -> None:
    root = tmp_path / "campaign"
    plan = _completed_campaign(_grid(root))
    tamper, message = {**GRID_REFUSALS, **ANALYZE_REFUSALS}[case]
    pq.write_table(tamper(plan), root / "plan.parquet")

    with pytest.raises(ValueError) as caught:
        _analyze(root)

    assert str(caught.value) == message
    assert not (root / "analysis-generation.json").exists()


@pytest.mark.parametrize(
    "tamper", [_first("seed", 7), _first("a", 9.5), _first("b", "w")], ids=["seed", "a", "b"]
)
def test_grid_analysis_refuses_a_row_that_its_run_contradicts(
    tamper: Tamper, tmp_path: Path
) -> None:
    """The Grid validation does not compare a designId with its seed and levels:
    the completion marker of the run does."""

    root = tmp_path / "campaign"
    plan = _completed_campaign(_grid(root))
    _analyze(root)
    (root / "analysis-generation.json").unlink()
    pq.write_table(tamper(plan), root / "plan.parquet")

    with pytest.raises(ValueError, match="identity, context, or parameter mismatch$"):
        _analyze(root)

    assert not (root / "analysis-generation.json").exists()


@pytest.mark.parametrize("version", [b"1", b"2"])
def test_grid_analysis_refuses_a_structured_plan_of_another_version(
    version: bytes, tmp_path: Path
) -> None:
    root = tmp_path / "campaign"
    build_plan(_grid_design(root))
    plan = read_parquet(root / "plan.parquet")
    METHODS["grid"].open(plan, None)
    pq.write_table(_sealed(b"planSchemaVersion", version)(plan), root / "plan.parquet")

    with pytest.raises(ValueError, match="requires plan schema v3"):
        _analyze(root)


def test_plan_of_another_method_is_refused(tmp_path: Path) -> None:
    current = sobol_design(tmp_path / "campaign")
    build_plan(current)

    with pytest.raises(
        ValueError,
        match="^plan method sobol is incompatible with requested method grid$",
    ):
        _analyze(current.campaign_root, method="grid")


@pytest.mark.parametrize("descriptive_only, calls", [(False, 1), (True, 0)])
def test_grid_tables_are_computed_once_and_never_to_validate(
    descriptive_only: bool, calls: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, seen = tmp_path / "campaign", []
    _completed_campaign(_grid(root))
    real = levels_module.level_tables

    def counted(plan, rows, *args, **kwargs):  # type: ignore[no-untyped-def]
        seen.append(len(rows))
        return real(plan, rows, *args, **kwargs)

    monkeypatch.setattr(levels_module, "level_tables", counted)

    _analyze(root, descriptive_only=descriptive_only)

    assert seen == [12] * calls


def _resealed(key: bytes, change: Callable[[dict], object], canonical: bool) -> Tamper:
    def tamper(plan: pa.Table) -> pa.Table:
        sealed = json.loads(plan.schema.metadata[key])
        change(sealed)
        options = {"sort_keys": True, "separators": (",", ":")} if canonical else {}
        return _sealed(key, json.dumps(sealed, **options).encode())(plan)

    return tamper


def _oat(change: Callable[[dict], object], canonical: bool = True) -> Tamper:
    """Change the sealed design of a discrete OAT plan."""

    return _resealed(b"discreteOatDesign", change, canonical)


def _swap(name: str, first: int, second: int) -> Tamper:
    def change(values: list) -> list:
        values[first], values[second] = values[second], values[first]
        return values

    return _column(name, change)


def _split_run(plan: pa.Table) -> pa.Table:
    """Give two runIds to one configuration that two positions share."""

    runs = plan["runId"].to_pylist()
    index = next(index for index, run_id in enumerate(runs) if run_id in runs[:index])
    runs[index] = "f" * 32
    return _column("runId", lambda values: runs)(plan)


def _merge_runs(plan: pa.Table) -> pa.Table:
    """Give one runId to two configurations, in all their rows."""

    first, *others = plan["runId"].to_pylist()
    other = next(run_id for run_id in others if run_id != first)
    return _column(
        "runId", lambda values: [other if run_id == first else run_id for run_id in values]
    )(plan)


OAT_METADATA = "Discrete OAT plan metadata is missing or unsupported"
OAT_JSON = "Discrete OAT metadata is invalid"
OAT_KEYS = "Discrete OAT design metadata keys are invalid"
OAT_DOMAINS = "Discrete OAT factor domains are invalid"
OAT_ORDER = "Discrete OAT factors must be in lexicographic order"
OAT_PLAN = "Discrete OAT factor domain is inconsistent with plan"
OAT_FACTOR_TYPE = "Discrete OAT plan factor schema does not match sealed domain"
OAT_SCHEMA = "Discrete OAT fixed plan schema is invalid"
OAT_TRAJECTORIES = "Discrete OAT trajectories metadata is invalid"
OAT_ROWS = "Discrete OAT plan cardinality is inconsistent"
OAT_DESIGN_ID = "Discrete OAT designId must be unique lowercase hexadecimal"
OAT_VALUE = "Discrete OAT plan value does not match its sealed trajectory"
OAT_POSITION = "Discrete OAT designId does not match role and replication"
OAT_RUN = "Discrete OAT runId relation is inconsistent"
OAT_DOMAIN = "Discrete OAT factor domain is invalid"

# What the discrete OAT plan validation refuses, with its whole message. Factor
# "a" has the levels 0, 2, 5 and factor "b" the levels -1.0, 1.0; each of the 3
# trajectories has 3 rows per seed.
OAT_REFUSALS: dict[str, tuple[Tamper, str]] = {
    "designId": (_first("designId", "f" * 32), OAT_POSITION),
    "designId-uppercase": (_first("designId", "A" * 32), OAT_DESIGN_ID),
    "designId-duplicate": (
        _column("designId", lambda values: [values[0], values[0], *values[2:]]),
        OAT_DESIGN_ID,
    ),
    "designId-swapped": (_swap("designId", 0, 1), OAT_POSITION),
    "designId-other-seed": (_swap("designId", 0, 3), OAT_POSITION),
    "role-unknown": (_first("role", "point"), "invalid discrete OAT role: 'point'"),
    "role-beyond": (
        _first("role", "trajectory:3:rank:0:start"),
        "invalid discrete OAT rank or role: 'trajectory:3:rank:0:start'",
    ),
    "role-rank": (
        _first("role", "trajectory:0:rank:1:start"),
        "invalid discrete OAT rank or role: 'trajectory:0:rank:1:start'",
    ),
    "role-factor": (_first("role", "trajectory:0:rank:1:factor:z"), OAT_VALUE),
    "role": (_first("role", "trajectory:1:rank:0:start"), OAT_VALUE),
    "runId": (_column("runId", lambda values: [values[1], *values[1:]]), OAT_RUN),
    "runId-uppercase": (_first("runId", "A" * 32), OAT_RUN),
    "runId-split": (_split_run, OAT_RUN),
    "seed": (_first("seed", 7), OAT_ROWS),
    "seed-other": (_first("seed", 41), OAT_POSITION),
    "contextHash": (
        _first("contextHash", "f" * 64),
        "Discrete OAT contextHash is invalid or inconsistent",
    ),
    "a": (_first("a", 99), OAT_VALUE),
    "b": (_first("b", 0.0), OAT_VALUE),
    "row-missing": (lambda plan: plan.slice(1), OAT_ROWS),
    "row-twice": (
        lambda plan: pa.concat_tables([plan.slice(0, 1), plan.slice(0, len(plan) - 1)]),
        OAT_DESIGN_ID,
    ),
    "column-extra": (
        lambda plan: plan.append_column(
            pa.field("z", pa.int64(), False), pa.array([1] * len(plan))
        ),
        "Discrete OAT plan columns do not match sealed domains",
    ),
    "column-missing": (lambda plan: plan.drop_columns(["a"]), OAT_PLAN),
    "role-type": (_column("role", list, pa.large_string()), OAT_SCHEMA),
    "seed-type": (_column("seed", list, pa.int32()), OAT_SCHEMA),
    "designId-null": (_first("designId", None), OAT_SCHEMA),
    "a-type": (_column("a", list, pa.int32()), OAT_FACTOR_TYPE),
    "a-null": (_first("a", None), OAT_FACTOR_TYPE),
    "metadata-extra": (_sealed(b"extra", b"1"), OAT_METADATA),
    "metadata-missing": (_sealed(b"modelDocument", None), OAT_METADATA),
    "metadata-schema": (_sealed(b"planSchemaVersion", b"2"), OAT_METADATA),
    "metadata-canonicalization": (_sealed(b"canonicalizationVersion", b"2"), OAT_METADATA),
    "metadata-version": (_sealed(b"discreteOatDesignVersion", b"2"), OAT_METADATA),
    "metadata-outputs": (
        _sealed(b"outputsDeclaration", b"[ ]"),
        "plan outputsDeclaration metadata is invalid",
    ),
    "metadata-model": (
        _sealed(b"modelDocument", b"{}"),
        "plan modelDocument metadata is invalid",
    ),
    "context-json": (_sealed(b"contextDescriptor", b"{"), OAT_JSON),
    "context-keys": (_sealed(b"contextDescriptor", b"{}"), OAT_JSON),
    "design-json": (_sealed(b"discreteOatDesign", b"{"), OAT_JSON),
    "design-keys": (_oat(lambda sealed: sealed.pop("trajectories")), OAT_KEYS),
    "design-canonical": (
        _oat(dict, canonical=False),
        "Discrete OAT design metadata is not canonical",
    ),
    "design-seed-type": (
        _oat(lambda sealed: sealed.update(designSeed=True)),
        "Discrete OAT designSeed metadata is invalid",
    ),
    "design-seed-range": (
        _oat(lambda sealed: sealed.update(designSeed=2**63)),
        "Discrete OAT designSeed metadata is invalid",
    ),
    # Another seed draws other trajectories.
    "design-seed": (_oat(lambda sealed: sealed.update(designSeed=1)), OAT_VALUE),
    "factors-none": (_oat(lambda sealed: sealed.update(factors=[])), OAT_DOMAINS),
    "factors-mapping": (_oat(lambda sealed: sealed.update(factors={"a": 1})), OAT_DOMAINS),
    "factors-order": (_oat(lambda sealed: sealed["factors"].reverse()), OAT_ORDER),
    "factors-name": (_oat(lambda sealed: sealed["factors"][0].update(name=1)), OAT_ORDER),
    "factors-item": (_oat(lambda sealed: sealed["factors"].append(1)), OAT_DOMAIN),
    "factors-keys": (
        _oat(lambda sealed: sealed["factors"][0].update(extra=1)), OAT_DOMAIN
    ),
    "factors-twice": (
        _oat(lambda sealed: sealed["factors"].insert(0, sealed["factors"][0])), OAT_PLAN
    ),
    "factors-unknown": (
        _oat(lambda sealed: sealed["factors"].append({"name": "z", "values": [1, 2]})),
        OAT_PLAN,
    ),
    "factors-missing": (
        _oat(lambda sealed: sealed["factors"].pop()),
        "Discrete OAT plan columns do not match sealed domains",
    ),
    "levels-text": (_oat(lambda sealed: sealed["factors"][0].update(values="x")), OAT_PLAN),
    "levels-mixed": (
        _oat(lambda sealed: sealed["factors"][0].update(values=[0, 2.0])),
        f"{OAT_DOMAIN}: {LEVELS}".replace("'b'", "'a'"),
    ),
    "levels-order": (
        _oat(lambda sealed: sealed["factors"][0].update(values=[2, 0, 5])),
        f"{OAT_DOMAIN}: {ORDERED}".replace("'b'", "'a'"),
    ),
    "levels-type": (
        _oat(lambda sealed: sealed["factors"][0].update(values=[0.0, 2.0, 5.0])),
        OAT_FACTOR_TYPE,
    ),
    "levels": (
        _oat(lambda sealed: sealed["factors"][0].update(values=[0, 2, 6])), OAT_VALUE
    ),
    "trajectories-type": (
        _oat(lambda sealed: sealed.update(trajectories=3.0)), OAT_TRAJECTORIES
    ),
    "trajectories-none": (
        _oat(lambda sealed: sealed.update(trajectories=0)), OAT_TRAJECTORIES
    ),
    "trajectories-beyond": (
        _oat(lambda sealed: sealed.update(trajectories=17)),
        "Discrete OAT trajectories exceed candidate count",
    ),
    "trajectories": (_oat(lambda sealed: sealed.update(trajectories=4)), OAT_ROWS),
}

# Refused by ``analyze`` before the discrete OAT validation.
OAT_ANALYZE_REFUSALS: dict[str, tuple[Tamper, str]] = {
    "context-json": (
        OAT_REFUSALS["context-json"][0],
        "plan contextDescriptor is invalid",
    ),
    "method": (
        _first("method", "grid"),
        "plan method mixed is incompatible with requested method discrete_oat",
    ),
}


def test_discrete_oat_flags() -> None:
    oat = METHODS["discrete_oat"]

    assert oat.seed_role == "replication" and not oat.scientific
    assert oat.requires_complete and oat.requires_indicator


def test_discrete_oat_trajectories_are_generated_one_at_a_time(tmp_path: Path) -> None:
    current = discrete_oat_design(
        tmp_path,
        factors={f"f{index:02}": [0, 1] for index in range(30)},
        trajectories=10**9,
    )
    oat = METHODS["discrete_oat"]

    definition = oat.seal(current, tuple(current.factors)).definition

    assert [item.seed for item in itertools.islice(oat.positions(definition), 62)] == [
        *[41] * 31,
        *[42] * 31,
    ]


@pytest.mark.parametrize("design_seed", range(6))
def test_discrete_oat_draws_every_candidate_once(design_seed: int, tmp_path: Path) -> None:
    current = discrete_oat_design(
        tmp_path / "campaign", seeds=(41,), trajectories=16, design_seed=design_seed
    )
    build_plan(current)
    plan = read_parquet(tmp_path / "campaign" / "plan.parquet")

    opened = METHODS["discrete_oat"].open(plan, None)

    positions = METHODS["discrete_oat"].positions(opened.definition)
    drawn = {tuple(item.values for item in points) for points in itertools.batched(positions, 3)}
    assert len(drawn) == 16


START, MIDDLE, END = (0, None, (0, 0)), (1, "a", (2, 0)), (2, "b", (2, 1))


@pytest.mark.parametrize(
    "trajectories, message",
    [
        ({(0, 1): [START, MIDDLE, MIDDLE]}, "has missing or duplicate ranks"),
        (
            {(0, 1): [START, MIDDLE, (2, "a", (2, 1))]},
            "must change each factor exactly once",
        ),
        (
            {
                (0, 1): [START, MIDDLE, END],
                (0, 2): [START, (1, "b", (0, 1)), (2, "a", (2, 1))],
            },
            "differs between replications",
        ),
        (
            {(0, 1): [START, (1, "a", (2, 1)), END]},
            "does not change exactly its named factor",
        ),
        (
            {(0, 1): [START, (1, "a", (5, 0)), (2, "b", (5, 1))]},
            "is not between adjacent domain levels",
        ),
        (
            {(0, 1): [START, MIDDLE, END], (1, 1): [START, MIDDLE, END]},
            "candidate signatures must be unique",
        ),
    ],
)
def test_discrete_oat_checks_the_structure_of_the_drawing(
    trajectories: dict, message: str
) -> None:
    """``open`` reaches these checks when the plan is empty, and when the drawing
    itself is wrong: the rows have already been compared with it."""

    definition = DiscreteOATDefinition(1, 2, ("a", "b"), ([0, 2, 5], [0, 1]), ())

    with pytest.raises(ValueError, match=f"{message}$"):
        _validate_trajectories(definition, trajectories, 1)


def test_discrete_oat_open_refuses_an_empty_plan(tmp_path: Path) -> None:
    """``analyze`` refuses it earlier, with its own message."""

    plan = _published("discrete_oat", tmp_path / "campaign")

    with pytest.raises(
        ValueError, match="^Discrete OAT trajectory candidate signatures must be unique$"
    ):
        METHODS["discrete_oat"].open(plan.slice(0, 0), None)


def test_discrete_oat_open_refuses_a_wrong_drawing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Planning and ``open`` share the generator: if no factor ever changed, the
    rows would still be the expected ones."""

    real = oat_module._discrete_oat_positions

    def stuck(definition: DiscreteOATDefinition) -> Iterator[Position]:
        for points in itertools.batched(real(definition), len(definition.names) + 1):
            for point in points:
                yield point._replace(values=points[0].values)

    monkeypatch.setattr(oat_module, "_discrete_oat_positions", stuck)
    plan = _published("discrete_oat", tmp_path / "campaign")

    with pytest.raises(
        ValueError,
        match="^Discrete OAT transition does not change exactly its named factor$",
    ):
        METHODS["discrete_oat"].open(plan, None)


def test_discrete_oat_open_exposes_what_the_plan_seals(tmp_path: Path) -> None:
    plan = _published("discrete_oat", tmp_path / "campaign")

    opened = METHODS["discrete_oat"].open(plan, None)

    assert opened.scientific_contract is None and opened.numerical_engine is None
    assert opened.pilot is False
    runs = sorted(set(plan["runId"].to_pylist()))
    tables = opened.tables([(run_id, "indicator", 1.0) for run_id in runs])
    assert list(tables.outputs) == ["sensitivity"]
    assert tables.sensitivity is None and tables.convergence is None


def test_discrete_oat_open_accepts_rows_in_another_order(tmp_path: Path) -> None:
    """The order of the seeds comes from the designId, not from the rows."""

    plan = _published("discrete_oat", tmp_path / "campaign")
    reordered = plan.take(pa.array([(7 * index + 5) % 18 for index in range(18)]))
    oat = METHODS["discrete_oat"]
    runs = {run_id: index for index, run_id in enumerate(sorted(set(plan["runId"].to_pylist())))}
    observations = [(run_id, "indicator", index / 8) for run_id, index in runs.items()]

    first, second = oat.open(plan, None), oat.open(reordered, None)

    assert first.definition == second.definition
    assert first.tables(observations).outputs["sensitivity"].equals(
        second.tables(observations).outputs["sensitivity"]
    )


@pytest.mark.parametrize("case", OAT_REFUSALS)
def test_discrete_oat_open_refuses_a_changed_plan(case: str, tmp_path: Path) -> None:
    plan = _published("discrete_oat", tmp_path / "campaign")
    tamper, message = OAT_REFUSALS[case]

    with pytest.raises(ValueError) as caught:
        METHODS["discrete_oat"].open(tamper(plan), None)

    assert str(caught.value) == message


def test_discrete_oat_open_refuses_another_method(tmp_path: Path) -> None:
    """``analyze`` refuses it earlier, with its own message."""

    plan = _published("discrete_oat", tmp_path / "campaign")

    with pytest.raises(ValueError, match="^Discrete OAT method identity is invalid$"):
        METHODS["discrete_oat"].open(_first("method", "grid")(plan), None)


def test_discrete_oat_tables_refuse_incomplete_observations(tmp_path: Path) -> None:
    plan = _published("discrete_oat", tmp_path / "campaign")
    opened = METHODS["discrete_oat"].open(plan, None)
    runs = sorted(set(plan["runId"].to_pylist()))
    rows = [(run_id, "x", 0.5) for run_id in runs]

    with pytest.raises(
        ValueError, match=f"^multiple indicator values for runId {runs[0]}, indicator x$"
    ):
        opened.tables([*rows, rows[0]])
    with pytest.raises(ValueError, match=f"^runId {runs[0]} has no indicator x$"):
        opened.tables(rows[1:])
    with pytest.raises(ValueError, match="^Discrete OAT elementary effect is not finite$"):
        opened.tables([(run_id, "x", math.inf) for run_id in runs])


@pytest.mark.parametrize("case", [*OAT_REFUSALS, "method"])
def test_discrete_oat_analysis_refuses_a_changed_plan(case: str, tmp_path: Path) -> None:
    root = tmp_path / "campaign"
    build_plan(_discrete_oat(root))
    plan = read_parquet(root / "plan.parquet")
    tamper, message = {**OAT_REFUSALS, **OAT_ANALYZE_REFUSALS}[case]
    pq.write_table(tamper(plan), root / "plan.parquet")

    with pytest.raises(ValueError) as caught:
        _analyze(root, method="discrete_oat")

    assert str(caught.value) == message
    assert not (root / "analysis-generation.json").exists()


def test_discrete_oat_sealed_nan_is_refused_by_the_encoder(tmp_path: Path) -> None:
    root = tmp_path / "campaign"
    build_plan(_discrete_oat(root))
    plan = read_parquet(root / "plan.parquet")
    tamper = _oat(lambda sealed: sealed["factors"][1].update(values=[-1.0, math.nan]))
    pq.write_table(tamper(plan), root / "plan.parquet")

    with pytest.raises(ValueError, match="^Out of range float values"):
        _analyze(root, method="discrete_oat")


def _sobol_sealed(change: Callable[[dict], object], canonical: bool = True) -> Tamper:
    """Change the sealed design of a Sobol plan."""

    return _resealed(b"sobolDesign", change, canonical)


SOBOL_METADATA = "Sobol plan metadata is missing or unsupported"
SOBOL_JSON = "Sobol metadata is invalid"
SOBOL_CANONICAL = "Sobol metadata is not canonical"
SOBOL_CONTEXT = "Sobol contextDescriptor must contain exactly four string keys"
SOBOL_KEYS = "Sobol design metadata keys are invalid"
SOBOL_SETTINGS = "Sobol sealed design settings are invalid"
SOBOL_DOMAIN = "Sobol sealed factor domain is invalid"
SOBOL_VALUES = "Sobol sealed factor values must be homogeneous finite scalars"
SOBOL_FACTORS = "Sobol sealed factors are invalid"
SOBOL_COLUMNS = "Sobol plan columns do not match sealed domains"
SOBOL_SCHEMA = "Sobol plan Arrow schema types or nullability are invalid"
SOBOL_ROWS = "Sobol plan cardinality is inconsistent"
SOBOL_POSITION = "Sobol sealed role, designId, context or projected value is invalid"
SOBOL_RUN = "Sobol runId relation is inconsistent"


def _sobol_role(role: str | None) -> str:
    return f"Sobol role is missing, duplicate or invalid: {role!r}"


def _sobol_settings(**changes: object) -> Tamper:
    return _sobol_sealed(lambda sealed: sealed.update(changes))


def _sobol_factor(**changes: object) -> Tamper:
    """Change the sealed factor ``a``, whose values are 2 and 1."""

    return _sobol_sealed(lambda sealed: sealed["factors"][0].update(changes))


# What the Sobol plan validation refuses, with its whole message. Each of the 8
# base rows has the roles A, B, then AB and BA of "a", "b" and "seed".
SOBOL_REFUSALS: dict[str, tuple[Tamper, str]] = {
    "designId": (_first("designId", "f" * 32), SOBOL_POSITION),
    "designId-swapped": (_swap("designId", 0, 1), SOBOL_POSITION),
    "designId-null": (_first("designId", None), SOBOL_SCHEMA),
    "role-unknown": (_first("role", "point"), _sobol_role("point")),
    "role-beyond": (_first("role", "A:row:8"), _sobol_role("A:row:8")),
    "role-twice": (
        _column("role", lambda values: [values[0], values[0], *values[2:]]),
        _sobol_role("A:row:0"),
    ),
    "role-swapped": (_swap("role", 0, 1), SOBOL_POSITION),
    "runId": (_column("runId", lambda values: [values[1], *values[1:]]), SOBOL_RUN),
    "runId-split": (_split_run, SOBOL_RUN),
    "runId-merged": (_merge_runs, SOBOL_RUN),
    "seed": (_first("seed", 7), SOBOL_POSITION),
    "contextHash": (_first("contextHash", "f" * 64), SOBOL_POSITION),
    "a": (_first("a", 99), SOBOL_POSITION),
    "b": (_first("b", "w"), SOBOL_POSITION),
    "row-missing": (lambda plan: plan.slice(1), SOBOL_ROWS),
    "row-twice": (
        lambda plan: pa.concat_tables([plan.slice(0, 1), plan.slice(0, len(plan) - 1)]),
        _sobol_role("A:row:0"),
    ),
    "row-added": (lambda plan: pa.concat_tables([plan, plan.slice(0, 1)]), SOBOL_ROWS),
    "column-extra": (
        lambda plan: plan.append_column(
            pa.field("z", pa.int64(), False), pa.array([1] * len(plan))
        ),
        SOBOL_COLUMNS,
    ),
    "column-missing": (lambda plan: plan.drop_columns(["a"]), SOBOL_COLUMNS),
    "columns-swapped": (
        lambda plan: plan.select(["method", "designId", *plan.column_names[2:]]),
        SOBOL_COLUMNS,
    ),
    "role-type": (_column("role", list, pa.large_string()), SOBOL_SCHEMA),
    "seed-type": (_column("seed", list, pa.int32()), SOBOL_SCHEMA),
    "a-type": (_column("a", list, pa.int32()), SOBOL_SCHEMA),
    "a-null": (_first("a", None), SOBOL_SCHEMA),
    "metadata-extra": (_sealed(b"extra", b"1"), SOBOL_METADATA),
    "metadata-missing": (_sealed(b"modelDocument", None), SOBOL_METADATA),
    "metadata-schema": (_sealed(b"planSchemaVersion", b"2"), SOBOL_METADATA),
    "metadata-canonicalization": (_sealed(b"canonicalizationVersion", b"2"), SOBOL_METADATA),
    "metadata-version": (_sealed(b"sobolDesignVersion", b"2"), SOBOL_METADATA),
    "metadata-outputs": (
        _sealed(b"outputsDeclaration", b"[ ]"),
        "plan outputsDeclaration metadata is invalid",
    ),
    "metadata-model": (
        _sealed(b"modelDocument", b"{}"),
        "plan modelDocument metadata is invalid",
    ),
    "context-json": (_sealed(b"contextDescriptor", b"{"), SOBOL_JSON),
    "context-keys": (_sealed(b"contextDescriptor", b"{}"), SOBOL_CONTEXT),
    "context-canonical": (GRID_REFUSALS["context-canonical"][0], SOBOL_CANONICAL),
    "design-json": (_sealed(b"sobolDesign", b"{"), SOBOL_JSON),
    "design-nan": (
        _sobol_factor(values=[math.nan, 1.0]),
        "Sobol metadata contains non-canonical values",
    ),
    "design-canonical": (_sobol_sealed(dict, canonical=False), SOBOL_CANONICAL),
    "design-keys": (_sobol_sealed(lambda sealed: sealed.pop("bits")), SOBOL_KEYS),
    "design-structured": (_sobol_settings(structuredFactors={}), SOBOL_KEYS),
    "size-type": (_sobol_settings(baseSampleSize=8.0), SOBOL_SETTINGS),
    "size-one": (_sobol_settings(baseSampleSize=1), SOBOL_SETTINGS),
    "size-power": (_sobol_settings(baseSampleSize=6), SOBOL_SETTINGS),
    "size-int64": (
        _sobol_settings(baseSampleSize=2**60),
        "Sobol N(2D+2) must fit in signed int64",
    ),
    "size-work": (
        _sobol_settings(baseSampleSize=2**20),
        "Sobol bootstrap B*N*(2D+2) exceeds the operational safe cap of "
        "50000000 work cells",
    ),
    "size-double": (_sobol_settings(baseSampleSize=16), SOBOL_ROWS),
    "design-seed-type": (_sobol_settings(designSeed=True), SOBOL_SETTINGS),
    "design-seed-range": (_sobol_settings(designSeed=2**64), SOBOL_SETTINGS),
    # Another seed draws another sample.
    "design-seed": (_sobol_settings(designSeed=1), SOBOL_POSITION),
    "scramble": (_sobol_settings(scramble=1), SOBOL_SETTINGS),
    "bits": (_sobol_settings(bits=32), SOBOL_SETTINGS),
    # Equal to 64, but the designIds bind the sealed text.
    "bits-float": (_sobol_settings(bits=64.0), SOBOL_POSITION),
    "mapping": (_sobol_settings(mapping="equal-width-v2"), SOBOL_SETTINGS),
    "factors-mapping": (_sobol_settings(factors={"a": 1}), SOBOL_SETTINGS),
    "factors-none": (_sobol_settings(factors=[]), SOBOL_FACTORS),
    "factors-item": (_sobol_settings(factors=[1]), SOBOL_DOMAIN),
    "factors-order": (_sobol_sealed(lambda sealed: sealed["factors"].reverse()), SOBOL_FACTORS),
    "factors-no-seed": (_sobol_sealed(lambda sealed: sealed["factors"].pop()), SOBOL_FACTORS),
    "factors-twice": (
        _sobol_sealed(lambda sealed: sealed["factors"].insert(0, sealed["factors"][0])),
        SOBOL_DOMAIN,
    ),
    "factors-missing": (
        _sobol_sealed(lambda sealed: sealed["factors"].pop(0)), SOBOL_COLUMNS
    ),
    "factor-keys": (_sobol_factor(extra=1), SOBOL_DOMAIN),
    "factor-name-type": (_sobol_factor(name=1), SOBOL_DOMAIN),
    "factor-name": (_sobol_factor(name="a b"), SOBOL_DOMAIN),
    "factor-name-fixed": (_sobol_factor(name="role"), SOBOL_DOMAIN),
    "levels-text": (_sobol_factor(values="xy"), SOBOL_DOMAIN),
    "levels-one": (_sobol_factor(values=[2]), SOBOL_DOMAIN),
    "levels-mixed": (_sobol_factor(values=[2, 1.0]), SOBOL_VALUES),
    "levels-boolean": (_sobol_factor(values=[True, False]), SOBOL_VALUES),
    "levels-equal": (_sobol_factor(values=[2, 2]), SOBOL_VALUES),
    "levels-int64": (_sobol_factor(values=[2, 2**63]), SOBOL_VALUES),
    "levels-empty-label": (_sobol_factor(values=["", "x"]), SOBOL_VALUES),
    "levels-seed-type": (
        _sobol_sealed(lambda sealed: sealed["factors"][2].update(values=["1", "2"])),
        SOBOL_VALUES,
    ),
    "levels-type": (_sobol_factor(values=[2.0, 1.0]), SOBOL_SCHEMA),
    "levels-order": (_sobol_factor(values=[1, 2]), SOBOL_POSITION),
    "levels": (_sobol_factor(values=[2, 3]), SOBOL_POSITION),
    "levels-seed": (
        _sobol_sealed(lambda sealed: sealed["factors"][2].update(values=[103, 101, 104])),
        SOBOL_POSITION,
    ),
}

# Refused by ``analyze`` before the Sobol validation.
SOBOL_ANALYZE_REFUSALS: dict[str, tuple[Tamper, str]] = {
    "context-json": (
        SOBOL_REFUSALS["context-json"][0],
        "plan contextDescriptor is invalid",
    ),
    "method": (
        _first("method", "grid"),
        "plan method mixed is incompatible with requested method sobol",
    ),
}


def test_sobol_flags() -> None:
    sobol = METHODS["sobol"]

    assert sobol.seed_role == "factor" and not sobol.scientific
    assert sobol.requires_complete and sobol.requires_indicator


@pytest.mark.parametrize("case", SOBOL_REFUSALS)
def test_sobol_open_refuses_a_changed_plan(case: str, tmp_path: Path) -> None:
    plan = _published("sobol", tmp_path / "campaign")
    tamper, message = SOBOL_REFUSALS[case]

    with pytest.raises(ValueError) as caught:
        _open("sobol", tamper(plan))

    assert str(caught.value) == message


def test_sobol_open_refuses_another_method_and_an_empty_plan(tmp_path: Path) -> None:
    """``analyze`` refuses both earlier, with its own messages."""

    plan = _published("sobol", tmp_path / "campaign")

    with pytest.raises(ValueError, match=f"^{SOBOL_POSITION}$"):
        _open("sobol", _first("method", "grid")(plan))
    with pytest.raises(ValueError, match=f"^{SOBOL_ROWS}$"):
        _open("sobol", plan.slice(0, 0))


@pytest.mark.parametrize("size", [2, 4, 16, 2**19])
def test_sobol_open_counts_the_rows_before_it_draws(
    size: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sealed sample size under the work cap may still take long to draw."""

    plan = _published("sobol", tmp_path / "campaign")

    def drawn(definition: object) -> None:
        raise AssertionError("the sample was drawn")

    monkeypatch.setattr(sobol_module, "_sobol_positions", drawn)

    with pytest.raises(ValueError, match=f"^{SOBOL_ROWS}$"):
        _open("sobol", _sobol_settings(baseSampleSize=size)(plan))
    with pytest.raises(AssertionError, match="^the sample was drawn$"):
        _open("sobol", plan)


def test_sobol_open_refuses_a_drawing_with_more_positions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _published("sobol", tmp_path / "campaign")
    real = sobol_module._sobol_positions

    def longer(definition: object) -> Iterator[Position]:
        for position in real(definition):
            yield position
        yield position._replace(role="A:row:8")

    monkeypatch.setattr(sobol_module, "_sobol_positions", longer)

    with pytest.raises(ValueError, match="^Sobol roles are incomplete$"):
        _open("sobol", plan)


def test_sobol_definition_leaves_out_the_configurations(tmp_path: Path) -> None:
    """The plan seals them, but a ``designId`` binds only the labels."""

    sobol, current = METHODS["sobol"], sobol_design(tmp_path / "campaign", **STRUCTURED)
    build_plan(current)
    plan = read_parquet(tmp_path / "campaign" / "plan.parquet")

    sealed, opened = sobol.seal(current, sobol.validate(current)), _open("sobol", plan)

    assert plan.schema.metadata[b"planSchemaVersion"] == b"3"
    design = json.loads(sealed.metadata[b"sobolDesign"])
    assert design.pop("structuredFactors") == CONFIGURATIONS_BY_FACTOR
    assert sealed.definition.design == design
    assert opened.definition == sealed.definition
    assert next(sobol.positions(opened.definition)).preimage == {
        "design": design,
        "role": "A:row:0",
    }


def test_sobol_open_exposes_what_the_plan_seals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _published("sobol", tmp_path / "campaign")

    opened = _open("sobol", plan)

    assert opened.scientific_contract is None and opened.numerical_engine is None
    assert opened.pilot is False
    runs = sorted(set(plan["runId"].to_pylist()))
    rows = [(run_id, "x", index / 8) for index, run_id in enumerate(runs)]
    tables = opened.tables(rows)
    roles = ["sensitivity", "secondOrder", "sobolSummary", "levelSummary", "varianceShare"]
    assert list(tables.outputs) == roles
    assert tables.sensitivity is None and tables.convergence is None
    # D = 3, N = 8, B = 7: the second order needs 3 * 8 * 8 work cells.
    monkeypatch.setattr(sobol_module, "MAX_BOOTSTRAP_WORK_CELLS", 191)
    capped = opened.tables(rows).outputs
    assert list(capped) == [role for role in roles if role != "secondOrder"]
    assert all(capped[role].equals(tables.outputs[role]) for role in capped)


def test_sobol_open_accepts_rows_in_another_order(tmp_path: Path) -> None:
    """``levelSummary`` and ``varianceShare`` are left out: ``level_tables`` draws
    its resamples among the rows as the plan lists them, so their intervals depend
    on the order of the rows. ``run`` accepts such a plan too."""

    plan = _published("sobol", tmp_path / "campaign")
    reordered = plan.take(pa.array([(7 * index + 5) % 64 for index in range(64)]))
    runs = sorted(set(plan["runId"].to_pylist()))
    rows = [(run_id, "x", index / 8) for index, run_id in enumerate(runs)]

    first, second = _open("sobol", plan), _open("sobol", reordered)

    assert first.definition == second.definition
    for role in ("sensitivity", "secondOrder", "sobolSummary"):
        assert first.tables(rows).outputs[role].equals(second.tables(rows).outputs[role])


def test_sobol_tables_refuse_incomplete_observations(tmp_path: Path) -> None:
    plan = _published("sobol", tmp_path / "campaign")
    opened = _open("sobol", plan)
    runs = sorted(set(plan["runId"].to_pylist()))
    rows = [(run_id, "x", index / 8) for index, run_id in enumerate(runs)]

    with pytest.raises(
        ValueError, match="^multiple indicator values for one Sobol runId$"
    ):
        opened.tables([*rows, rows[0]])
    with pytest.raises(ValueError, match="^Sobol indicator 'x' is incomplete$"):
        opened.tables(rows[1:])
    with pytest.raises(
        ValueError, match="^Sobol indicator 'x' has constant or invalid variance$"
    ):
        opened.tables([(run_id, "x", 0.1) for run_id in runs])


@pytest.mark.parametrize("case", [*SOBOL_REFUSALS, "method"])
def test_sobol_analysis_refuses_a_changed_plan(case: str, tmp_path: Path) -> None:
    root = tmp_path / "campaign"
    build_plan(_sobol(root))
    plan = read_parquet(root / "plan.parquet")
    tamper, message = {**SOBOL_REFUSALS, **SOBOL_ANALYZE_REFUSALS}[case]
    pq.write_table(tamper(plan), root / "plan.parquet")

    with pytest.raises(ValueError) as caught:
        _analyze(root, method="sobol", **SOBOL_ANALYSIS)

    assert str(caught.value) == message
    assert not (root / "analysis-generation.json").exists()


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
MORRIS_POSITION = "canonical Morris sealed row identity or mapped value is invalid"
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


def _other_software(
    name: str, root: Path, version: bool = False, sha256: bool = False
) -> Design:
    """The design of a campaign that another eqasim-sa planned."""

    current = DESIGNS[name](root)
    contract, descriptor = current.scientific_contract, dict(current.context_descriptor)
    if version:
        contract["software"]["eqasimSaVersion"] = descriptor["eqasimSaVersion"] = "0.0.1"
    if sha256:
        contract["software"]["eqasimSaSha256"] = "f" * 64
    return replace(
        current, context_descriptor=descriptor, context_hash=context_hash(descriptor)
    )


SOFTWARE = "active eqasim-sa software does not match the sealed scientific plan"
INDICATOR = "current primary indicator definition does not match the sealed scientific plan"
MULTISCRAMBLE_POSITION = (
    "multi-scramble Sobol role, designId, context, or mapped value is invalid"
)
# The message of a changed row, for each scientific method.
SCIENTIFIC = {
    "canonical_morris": MORRIS_POSITION, "multiscramble_sobol": MULTISCRAMBLE_POSITION
}


def _scientific_options(name: str) -> dict:
    return {
        "campaign": "test", "completeness_threshold": 1.0, "method": name, **ANALYSIS[name]
    }


def test_the_scientific_methods() -> None:
    assert [name for name, method in METHODS.items() if method.scientific] == [*SCIENTIFIC]


@pytest.mark.parametrize("changes", [{"version": True}, {"sha256": True}], ids=str)
@pytest.mark.parametrize("name", SCIENTIFIC)
def test_scientific_analysis_refuses_another_software(
    name: str, changes: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the plan, before the indicators and the runs."""

    root, options = tmp_path / "campaign", _scientific_options(name)
    plan = _completed_campaign(_other_software(name, root, **changes))
    monkeypatch.setattr(
        analyze_module.CampaignSnapshot,
        "capture",
        lambda *args, **kwargs: pytest.fail("the runs were read"),
    )

    for artifact in ("value", "age"):
        with pytest.raises(ValueError) as caught:
            analyze(root, (scientific_indicator(artifact),), **options)
        assert str(caught.value) == SOFTWARE

    pq.write_table(_first("a", 99)(plan), root / "plan.parquet")
    with pytest.raises(ValueError, match=f"^{SCIENTIFIC[name]}$"):
        _analyze(root, **options)


@pytest.mark.parametrize("name", SCIENTIFIC)
def test_scientific_analysis_refuses_another_primary_indicator(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, options = tmp_path / "campaign", _scientific_options(name)
    _completed_campaign(DESIGNS[name](root))
    primary = ARTIFACTS.get(name, "age")
    other = "age" if primary == "value" else "value"
    monkeypatch.setattr(
        analyze_module.CampaignSnapshot,
        "capture",
        lambda *args, **kwargs: pytest.fail("the runs were read"),
    )

    with pytest.raises(ValueError, match=f"^{INDICATOR}$"):
        analyze(root, (scientific_indicator(primary, file="other.csv"),), **options)
    with pytest.raises(
        ValueError,
        match="^currently supplied indicators must contain the sealed primary indicator "
        "exactly once$",
    ):
        analyze(root, (scientific_indicator(other),), **options)


ENGINE = "SALib 1.5.2 is required by the numerical contract, found 1.5.1"


def _install_salib(monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    real = importlib.metadata.version
    monkeypatch.setattr(
        importlib.metadata,
        "version",
        lambda name: version if name == "SALib" else real(name),
    )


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


REPLICATION, FACTOR = {"seed_role": "replication"}, {"seed_role": "factor"}
RESAMPLES = (
    "bootstrap_resamples must be a signed-int64 integer between 1 and the "
    "operational safe cap 100000"
)
CONFIDENCE = "confidence_level must be a finite float in (0,1)"
MORRIS_RESAMPLES = (
    "bootstrap_resamples must be a signed-int64 integer between 100 "
    "and the operational safe cap 100000"
)
MORRIS_VALUES = vars(OPTIONS["canonical_morris"])


@pytest.mark.parametrize(
    "method, changes, message",
    [
        ("grid", {"seed_role": "other"}, "seed_role must be replication or factor"),
        ("discrete_oat", FACTOR, "discrete_oat requires seed_role replication"),
        ("discrete_oat", {"indicators": ()}, "discrete_oat requires at least one indicator"),
        ("canonical_morris", FACTOR, "canonical_morris requires seed_role replication"),
        (
            "canonical_morris",
            {"indicators": ()},
            "canonical_morris requires at least one indicator",
        ),
        ("sobol", REPLICATION, "Sobol requires seed_role factor"),
        ("sobol", {**FACTOR, "indicators": ()}, "Sobol requires at least one indicator"),
        ("multiscramble_sobol", REPLICATION, "Sobol requires seed_role factor"),
        (
            "multiscramble_sobol",
            {**FACTOR, "indicators": ()},
            "Sobol requires at least one indicator",
        ),
        ("sobol", FACTOR, RESAMPLES),
        ("sobol", {**FACTOR, "bootstrap_resamples": 0}, RESAMPLES),
        ("sobol", {**FACTOR, "bootstrap_resamples": 100_001}, RESAMPLES),
        ("sobol", {**FACTOR, "bootstrap_resamples": 7.0}, RESAMPLES),
        ("sobol", {**FACTOR, "bootstrap_resamples": 7}, CONFIDENCE),
        ("sobol", {**FACTOR, "bootstrap_resamples": 7, "confidence_level": 1}, CONFIDENCE),
        ("sobol", {**FACTOR, "bootstrap_resamples": 7, "confidence_level": 1.0}, CONFIDENCE),
        (
            "sobol",
            {**FACTOR, "bootstrap_resamples": 7, "confidence_level": math.nan},
            CONFIDENCE,
        ),
        *(
            (
                "multiscramble_sobol",
                {**FACTOR, "confidence_level": confidence},
                CONFIDENCE,
            )
            for confidence in (None, 1, 0.0, 1.0, math.nan)
        ),
        # One setting corrected at a time: the order of the checks.
        ("canonical_morris", {}, MORRIS_RESAMPLES),
        ("canonical_morris", {"bootstrap_resamples": 99}, MORRIS_RESAMPLES),
        ("canonical_morris", {"bootstrap_resamples": 100_001}, MORRIS_RESAMPLES),
        ("canonical_morris", {"bootstrap_resamples": 100}, CONFIDENCE),
        *(
            (
                "canonical_morris",
                {"bootstrap_resamples": 100, "confidence_level": confidence},
                CONFIDENCE,
            )
            for confidence in (1, 0.0, 1.0, math.nan)
        ),
        (
            "canonical_morris",
            {"bootstrap_resamples": 100, "confidence_level": 0.9},
            MORRIS_CHECKPOINTS,
        ),
        *(
            (
                "canonical_morris",
                {**MORRIS_VALUES, "convergence_checkpoints": points, "screening_top_k": 0},
                MORRIS_CHECKPOINTS,
            )
            for points in ([2, 4], (), (1, 4), (4, 2), (2, 2), (2.0, 4))
        ),
        *(
            (
                "canonical_morris",
                {**MORRIS_VALUES, "screening_top_k": top_k},
                MORRIS_TOP_K,
            )
            for top_k in (None, 0, True, 1.0)
        ),
    ],
)
def test_analysis_names_the_mistake_of_the_request(
    method: str, changes: dict, message: str, tmp_path: Path
) -> None:
    """Before the plan is read: the campaign has none."""

    request = {"indicators": (scientific_indicator("age"),), "seed_role": "replication"}
    names = [item.name for item in fields(OPTIONS_TYPES[method])]
    options = OPTIONS_TYPES[method](**{name: changes.get(name) for name in names})
    changes = {name: value for name, value in changes.items() if name not in names}

    with pytest.raises(ValueError) as caught:
        analyze(
            tmp_path,
            campaign="test",
            completeness_threshold=1.0,
            method=method,
            options=options,
            **{**request, **changes},
        )

    assert str(caught.value) == message


def test_canonical_morris_analysis_requires_a_complete_campaign(tmp_path: Path) -> None:
    root = tmp_path / "campaign"
    build_plan(_canonical_morris(root))

    with pytest.raises(
        ValueError, match="^completeness_threshold must equal 1.0$"
    ):
        _analyze(
            root, method="canonical_morris", completeness_threshold=0.5, **MORRIS_ANALYSIS
        )


def test_sobol_analysis_requires_a_complete_campaign(tmp_path: Path) -> None:
    root = tmp_path / "campaign"
    build_plan(_sobol(root))

    with pytest.raises(ValueError, match="^completeness_threshold must equal 1.0$"):
        _analyze(root, method="sobol", completeness_threshold=0.5, **SOBOL_ANALYSIS)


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


@pytest.mark.parametrize(
    "name, accepted",
    [
        ("grid", False),
        ("discrete_oat", False),
        ("canonical_morris", False),
        ("sobol", True),
        ("multiscramble_sobol", True),
    ],
)
def test_only_the_sobol_plans_may_be_reordered(
    name: str, accepted: bool, tmp_path: Path
) -> None:
    """``run`` and the other commands compare the plan with its configuration."""

    current = DESIGNS[name](tmp_path / "campaign")
    build_plan(current)
    path = tmp_path / "campaign" / "plan.parquet"
    specs = load_run_specs(path, current, "test")
    plan = read_parquet(path)
    pq.write_table(plan.take(pa.array(range(len(plan))[::-1])), path)

    if accepted:
        assert load_run_specs(path, current, "test") == specs
        pq.write_table(pa.concat_tables([plan, plan.slice(0, 1)]), path)
    with pytest.raises(ValueError, match="^plan schema, metadata, context, designId"):
        load_run_specs(path, current, "test")


def _with_flags(monkeypatch: pytest.MonkeyPatch, module, **flags) -> None:  # type: ignore[no-untyped-def]
    """Register, for ``module``, the Grid method with other attributes."""

    method = type("Flagged", (type(METHODS["grid"]),), flags)()
    monkeypatch.setattr(module, "METHODS", {"grid": method})


@pytest.mark.parametrize(
    "flags, changes, message",
    [
        ({"seed_role": "replication"}, {"seed_role": "factor"}, "grid requires seed_role replication"),
        (
            {"seed_role": "factor", "request_subject": "Some method"},
            {},
            "Some method requires seed_role factor",
        ),
        (
            {"requires_complete": True},
            {"completeness_threshold": 0.5},
            "completeness_threshold must equal 1.0",
        ),
    ],
)
def test_analysis_applies_the_requirements_of_the_method(
    flags: dict, changes: dict, message: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "campaign"
    build_plan(_grid(root))
    _with_flags(monkeypatch, analyze_module, **flags)

    with pytest.raises(ValueError) as caught:
        _analyze(root, **changes)

    assert str(caught.value) == message


@pytest.mark.parametrize("subject", ["grid", "Some method"])
def test_analysis_requires_an_indicator_when_the_method_does(
    subject: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "campaign"
    build_plan(_grid(root))
    _with_flags(
        monkeypatch, analyze_module, request_subject=subject, requires_indicator=True
    )

    with pytest.raises(ValueError, match=f"^{subject} requires at least one indicator$"):
        analyze(
            root,
            (),
            campaign="test",
            completeness_threshold=1.0,
            method="grid",
            options=GridOptions(),
        )


@dataclass(frozen=True)
class _BudgetedDesign(GridDesign):
    scientific_contract: dict = field(
        default_factory=lambda: {
            "charter": {"budget": {"maximum_runs": 10, "reserve_fraction": 0.1}}
        }
    )


def test_the_plan_of_a_scientific_method_fits_its_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = _BudgetedDesign(**vars(_grid(tmp_path / "campaign")))
    _with_flags(monkeypatch, plan_module, scientific=True, label="some method")

    with pytest.raises(
        ValueError,
        match="^some method design positions 12 exceed scientific execution budget 9$",
    ):
        build_plan(current)
