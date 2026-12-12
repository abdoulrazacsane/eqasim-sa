"""The method interface, its registry, and the methods behind it."""

import itertools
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
from eqasim_sa.core.methods.method import Cost
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.plan import GridDesign, build_plan
from eqasim_sa.utils.arrow import read_parquet
from tests.provenance_helpers import (
    scientific_indicator,
    tv_table,
    write_artifact,
    write_verified_run,
)
from tests.test_plan import design, sobol_design
from tests.test_structured_configurations import _grid_design


Tamper = Callable[[pa.Table], pa.Table]


def _grid(root: Path) -> GridDesign:
    return design(root, factors={"b": ["y", "z", "x"], "a": [2.5, 1.5]}, seeds=(42, 41))


def _completed_campaign(current: GridDesign) -> pa.Table:
    """Publish the plan and one completed run per design position."""

    build_plan(current)
    root = current.campaign_root
    plan = read_parquet(root / "plan.parquet")
    for index, row in enumerate(plan.to_pylist()):
        write_artifact(root / "archives" / row["runId"], "age", tv_table(index / 16))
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


def test_the_registry_names_its_methods() -> None:
    assert list(METHODS) == ["grid"]
    assert all(method.name == name for name, method in METHODS.items())


def test_the_registry_needs_neither_the_output_catalogue_nor_the_plan() -> None:
    """Otherwise these modules could not take the method names from the registry."""

    code = (
        "import sys, eqasim_sa.core.methods.registry\n"
        "print([name for name in ('analysis_outputs', 'figures', 'plan', 'analyze')"
        " if 'eqasim_sa.core.' + name in sys.modules])"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"


def test_grid_cost_and_flags(tmp_path: Path) -> None:
    grid = METHODS["grid"]

    assert grid.cost(_grid(tmp_path)) == Cost({"R": 2, "L": {"a": 2, "b": 3}}, 12)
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
