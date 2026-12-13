"""The ``grid`` method behind its interface."""

import itertools
from collections.abc import Callable
from pathlib import Path

import pyarrow.parquet as pq
import pytest

import eqasim_sa.core.methods.levels as levels_module
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.plan import build_plan
from eqasim_sa.utils.arrow import read_parquet
from tests.method_helpers import (
    GRID_REFUSALS,
    IDENTITY,
    NO_FACTOR,
    Tamper,
    _analyze,
    _completed_campaign,
    _first,
    _grid,
    _sealed,
)
from tests.test_plan import design
from tests.test_structured_configurations import _grid_design


# What planning says about one mistake, whichever check finds it.
PLANNING_REFUSALS: dict[str, tuple[Callable, dict, type[Exception], str]] = {
    "grid-no-factor": (design, {"factors": {}}, ValueError, NO_FACTOR),
}


@pytest.mark.parametrize("case", PLANNING_REFUSALS)
def test_planning_names_the_mistake(case: str, tmp_path: Path) -> None:
    factory, changes, kind, message = PLANNING_REFUSALS[case]
    current = factory(tmp_path / "campaign", **changes)

    with pytest.raises(kind) as caught:
        build_plan(current)

    assert type(caught.value) is kind and str(caught.value) == message
    assert not (tmp_path / "campaign").exists()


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
