"""What the tests of the methods share."""

import copy
import importlib.metadata
import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pyarrow as pa
import pytest

from eqasim_sa.core.analyze import analyze
from eqasim_sa.core.ledger import RunRecord
from eqasim_sa.core.methods.canonical_morris import CanonicalMorrisOptions
from eqasim_sa.core.methods.discrete_oat import DiscreteOATOptions
from eqasim_sa.core.methods.grid import GridOptions
from eqasim_sa.core.methods.method import OpenedPlan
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
)
from eqasim_sa.utils.arrow import read_parquet
from tests.provenance_helpers import (
    execution_evidence,
    scientific_indicator,
    tv_table,
    write_artifact,
    write_verified_run,
)
from tests.test_canonical_morris_plan import canonical_design
from tests.test_multiscramble_sobol_plan import multiscramble_design
from tests.test_plan import design, discrete_oat_design, sobol_design
from tests.test_structured_configurations import CONFIGURATIONS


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
NO_FACTOR = "at least one factor is required"


def _b(*values: object) -> dict:
    return {"factors": {"b": list(values), "a": [0, 2, 5]}}


MORRIS_CHECKPOINTS = (
    "convergence_checkpoints must be sorted unique integers at least 2 ending at trajectories"
)
MORRIS_TOP_K = "screening_top_k must be a positive integer no greater than factor count"


DESIGNS: dict[str, Callable[[Path], Design]] = {
    "grid": _grid,
    "discrete_oat": _discrete_oat,
    "sobol": _sobol,
    "canonical_morris": _canonical_morris,
    "multiscramble_sobol": _multiscramble_sobol,
}


def _published(name: str, root: Path) -> pa.Table:
    build_plan(DESIGNS[name](root))
    return read_parquet(root / "plan.parquet")


def _resealed(key: bytes, change: Callable[[dict], object], canonical: bool) -> Tamper:
    def tamper(plan: pa.Table) -> pa.Table:
        sealed = json.loads(plan.schema.metadata[key])
        change(sealed)
        options = {"sort_keys": True, "separators": (",", ":")} if canonical else {}
        return _sealed(key, json.dumps(sealed, **options).encode())(plan)

    return tamper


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


MORRIS_POSITION = "canonical Morris sealed row identity or mapped value is invalid"
MULTISCRAMBLE_POSITION = (
    "multi-scramble Sobol role, designId, context, or mapped value is invalid"
)


ENGINE = "SALib 1.5.2 is required by the numerical contract, found 1.5.1"


def _install_salib(monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    real = importlib.metadata.version
    monkeypatch.setattr(
        importlib.metadata,
        "version",
        lambda name: version if name == "SALib" else real(name),
    )
