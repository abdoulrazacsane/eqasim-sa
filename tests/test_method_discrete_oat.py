"""The ``discrete_oat`` method behind its interface."""

import itertools
import math
from collections.abc import Callable, Iterator
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import eqasim_sa.core.methods.discrete_oat as oat_module
from eqasim_sa.core.methods.discrete_oat import _validate_trajectories
from eqasim_sa.core.methods.discrete_oat_plan import DiscreteOATDefinition
from eqasim_sa.core.methods.method import Position, SettingError
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.plan import build_plan
from eqasim_sa.utils.arrow import read_parquet
from tests.method_helpers import (
    NO_FACTOR,
    STRUCTURED,
    Tamper,
    _analyze,
    _b,
    _column,
    _discrete_oat,
    _first,
    _published,
    _resealed,
    _sealed,
    _split_run,
    _swap,
)
from tests.test_plan import discrete_oat_design


LEVELS = "discrete OAT factor 'b' needs two or more numeric levels of the same type"
FINITE = "discrete OAT factor 'b' levels must be finite"
ORDERED = "discrete OAT factor 'b' levels must be distinct and strictly increasing"
SPREAD = (
    "discrete OAT factor 'b' range and normalized deltas must be finite and representable"
)
SCALAR = "factor 'b' values must be finite int64 or non-empty strings without NUL"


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
}


@pytest.mark.parametrize("case", PLANNING_REFUSALS)
def test_planning_names_the_mistake(case: str, tmp_path: Path) -> None:
    factory, changes, kind, message = PLANNING_REFUSALS[case]
    current = factory(tmp_path / "campaign", **changes)

    with pytest.raises(kind) as caught:
        build_plan(current)

    assert type(caught.value) is kind and str(caught.value) == message
    assert not (tmp_path / "campaign").exists()


def _oat(change: Callable[[dict], object], canonical: bool = True) -> Tamper:
    """Change the sealed design of a discrete OAT plan."""

    return _resealed(b"discreteOatDesign", change, canonical)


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
