"""The method interface, its registry, and the methods behind it."""

import itertools
import json
import math
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import eqasim_sa.core.analyze as analyze_module
import eqasim_sa.core.methods.levels as levels_module
import eqasim_sa.core.plan as plan_module
from eqasim_sa.core.analyze import analyze
from eqasim_sa.core.ledger import RunRecord
from eqasim_sa.core.methods.discrete_oat import _validate_trajectories
from eqasim_sa.core.methods.discrete_oat_plan import DiscreteOATDefinition
from eqasim_sa.core.methods.method import Cost
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.plan import Design, DiscreteOATDesign, GridDesign, build_plan
from eqasim_sa.utils.arrow import read_parquet
from tests.provenance_helpers import (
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


def _completed_campaign(current: Design) -> pa.Table:
    """Publish the plan and its completed runs."""

    build_plan(current)
    root = current.campaign_root
    plan = read_parquet(root / "plan.parquet")
    runs = {row["runId"]: row for row in plan.to_pylist()}
    for index, row in enumerate(runs.values()):
        write_artifact(root / "archives" / row["runId"], "age", tv_table(index / 32))
        parameters = {name: row[name] for name in sorted(current.factors)}
        write_verified_run(
            root,
            RunRecord(
                row["runId"], "test", row["seed"], row["contextHash"], "node", 1.0, parameters
            ),
        )
    return plan


def _analyze(root: Path, **changes):  # type: ignore[no-untyped-def]
    options = {"campaign": "test", "completeness_threshold": 1.0, **changes}
    return analyze(root, (scientific_indicator("age"),), **options)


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


STRUCTURED = {
    "base_config": {"config": {"matching_attributes": ["sex"]}},
    "factors": {"matching_attributes": list(CONFIGURATIONS)},
    "structured_factors": {"matching_attributes": CONFIGURATIONS},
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
        ValueError,
        "trajectories must be a strictly positive integer",
    ),
    "oat-design-seed": (
        discrete_oat_design,
        {"design_seed": 2**63},
        ValueError,
        "design_seed must be a signed int64",
    ),
    "oat-candidates": (
        discrete_oat_design,
        {"trajectories": 17},
        ValueError,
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
    "multiscramble-seed-factor": (
        multiscramble_design,
        {"factors": {"seed": [1, 2], "a": [0, 1]}},
        ValueError,
        "MultiScrambleSobolDesign factors must not contain the special factor seed",
    ),
    "multiscramble-no-factor": (
        multiscramble_design, {"factors": {}}, ValueError, NO_FACTOR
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
    assert list(METHODS) == ["grid", "discrete_oat"]
    assert all(method.name == name for name, method in METHODS.items())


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
}
COSTS = {
    "grid": Cost({"R": 2, "L": {"a": 2, "b": 3}}, 12),
    "discrete_oat": Cost({"D": 2, "T": 3, "R": 2}, 18),
}
# The methods whose plan seals its definition: each row can be computed again.
SEALED = ("discrete_oat",)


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
    METHODS[name].open(plan, None)

    def change(values: list) -> list:
        others = [value for value in values if value != values[0]]
        return [others[0] if others else "f" * 64, *values[1:]]

    with pytest.raises(ValueError):
        METHODS[name].open(_column(column, change)(plan), None)


@pytest.mark.parametrize("name", SEALED)
def test_positions_survive_the_round_trip(name: str, tmp_path: Path) -> None:
    method, current = METHODS[name], DESIGNS[name](tmp_path / "campaign")
    plan = _published(name, tmp_path / "campaign")
    sealed = method.seal(current, method.validate(current))

    planned = list(method.positions(sealed.definition))

    assert list(method.positions(method.open(plan, None).definition)) == planned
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

    _analyze(root, method=name, descriptive_only=descriptive_only)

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


def _oat(change: Callable[[dict], object], canonical: bool = True) -> Tamper:
    """Change the sealed design of a discrete OAT plan."""

    def tamper(plan: pa.Table) -> pa.Table:
        sealed = json.loads(plan.schema.metadata[b"discreteOatDesign"])
        change(sealed)
        options = {"sort_keys": True, "separators": (",", ":")} if canonical else {}
        return _sealed(b"discreteOatDesign", json.dumps(sealed, **options).encode())(plan)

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
    """Unreachable once the rows are compared, unless the drawing itself is wrong."""

    definition = DiscreteOATDefinition(1, 2, ("a", "b"), ([0, 2, 5], [0, 1]), ())

    with pytest.raises(ValueError, match=f"{message}$"):
        _validate_trajectories(definition, trajectories, 1)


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


def _with_flags(monkeypatch: pytest.MonkeyPatch, module, **flags) -> None:  # type: ignore[no-untyped-def]
    """Register, for ``module``, the Grid method with other attributes."""

    method = type("Flagged", (type(METHODS["grid"]),), flags)()
    monkeypatch.setattr(module, "METHODS", {"grid": method})


@pytest.mark.parametrize(
    "flags, changes, message",
    [
        ({"seed_role": "replication"}, {"seed_role": "factor"}, "grid requires seed_role replication"),
        ({"seed_role": "factor"}, {}, "Sobol requires seed_role factor"),
        (
            {"requires_complete": True},
            {"completeness_threshold": 0.5},
            "Grid completeness_threshold must equal 1.0",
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


@pytest.mark.parametrize(
    "role, subject", [("replication", "grid"), ("factor", "Sobol")]
)
def test_analysis_requires_an_indicator_when_the_method_does(
    role: str, subject: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "campaign"
    build_plan(_grid(root))
    _with_flags(monkeypatch, analyze_module, seed_role=role, requires_indicator=True)

    with pytest.raises(ValueError, match=f"^{subject} requires at least one indicator$"):
        analyze(root, (), campaign="test", completeness_threshold=1.0, seed_role=role)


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
