"""The method interface, its registry, and what every method does alike."""

import ast
import math
import pickle
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import eqasim_sa.core.analyze as analyze_module
import eqasim_sa.core.plan as plan_module
from eqasim_sa.adapters.method_config import METHOD_CONFIGS
from eqasim_sa.core.analyze import analyze
from eqasim_sa.core.figures.catalogue import FIGURES
from eqasim_sa.core.methods.grid import GridOptions
from eqasim_sa.core.methods.method import Cost, SettingError
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.plan import (
    Design,
    GridDesign,
    build_plan,
    estimate_plan,
    load_run_specs,
)
from eqasim_sa.utils.arrow import read_parquet
from tests.method_helpers import (
    ARTIFACTS,
    DESIGNS,
    MORRIS_ANALYSIS,
    MORRIS_CHECKPOINTS,
    MORRIS_POSITION,
    MORRIS_TOP_K,
    MULTISCRAMBLE_ANALYSIS,
    MULTISCRAMBLE_POSITION,
    OPTIONS,
    SOBOL_ANALYSIS,
    Tamper,
    _analyze,
    _column,
    _completed_campaign,
    _first,
    _grid,
    _open,
    _published,
)
from tests.provenance_helpers import OPTIONS_TYPES, context_hash, scientific_indicator
from tests.test_plan import sobol_design


ANALYSIS: dict[str, dict] = {
    "sobol": SOBOL_ANALYSIS,
    "canonical_morris": MORRIS_ANALYSIS,
    "multiscramble_sobol": MULTISCRAMBLE_ANALYSIS,
}


def _every(name: str, value: object) -> Tamper:
    return _column(name, lambda values: [value] * len(values))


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


COSTS = {
    "grid": Cost({"R": 2, "L": {"a": 2, "b": 3}}, 12),
    "discrete_oat": Cost({"D": 2, "T": 3, "R": 2}, 18),
    "sobol": Cost({"D": 3, "N": 8}, 64),
    "canonical_morris": Cost({"D": 3, "T": 4, "R": 2}, 32),
    "multiscramble_sobol": Cost({"D": 3, "N": 16, "S": 4}, 512),
}
# The methods whose plan seals its definition: each row can be computed again.
SEALED = ("discrete_oat", "sobol", "canonical_morris", "multiscramble_sobol")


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


def test_plan_of_another_method_is_refused(tmp_path: Path) -> None:
    current = sobol_design(tmp_path / "campaign")
    build_plan(current)

    with pytest.raises(
        ValueError,
        match="^plan method sobol is incompatible with requested method grid$",
    ):
        _analyze(current.campaign_root, method="grid")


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
