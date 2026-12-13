"""The ``sobol`` method behind its interface."""

import json
import math
from collections.abc import Callable, Iterator
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import eqasim_sa.core.methods.sobol as sobol_module
from eqasim_sa.core.methods.method import Position, SettingError
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.plan import build_plan
from eqasim_sa.utils.arrow import read_parquet
from tests.method_helpers import (
    CONFIGURATIONS_BY_FACTOR,
    GRID_REFUSALS,
    SOBOL_ANALYSIS,
    STRUCTURED,
    Tamper,
    _analyze,
    _b,
    _column,
    _first,
    _merge_runs,
    _open,
    _published,
    _resealed,
    _sealed,
    _sobol,
    _split_run,
    _swap,
)
from tests.test_plan import sobol_design


# What planning says about one mistake, whichever check finds it.
PLANNING_REFUSALS: dict[str, tuple[Callable, dict, type[Exception], str]] = {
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
}


@pytest.mark.parametrize("case", PLANNING_REFUSALS)
def test_planning_names_the_mistake(case: str, tmp_path: Path) -> None:
    factory, changes, kind, message = PLANNING_REFUSALS[case]
    current = factory(tmp_path / "campaign", **changes)

    with pytest.raises(kind) as caught:
        build_plan(current)

    assert type(caught.value) is kind and str(caught.value) == message
    assert not (tmp_path / "campaign").exists()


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


def test_sobol_analysis_requires_a_complete_campaign(tmp_path: Path) -> None:
    root = tmp_path / "campaign"
    build_plan(_sobol(root))

    with pytest.raises(ValueError, match="^completeness_threshold must equal 1.0$"):
        _analyze(root, method="sobol", completeness_threshold=0.5, **SOBOL_ANALYSIS)
