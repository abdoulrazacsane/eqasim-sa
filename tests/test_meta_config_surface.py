"""User-facing surface of the simplified meta-config format."""

import copy
import json
import shutil
from itertools import pairwise
from pathlib import Path

import pytest
import yaml

from eqasim_sa.adapters.meta_config import load_meta_config
from eqasim_sa.adapters.meta_config_defaults import DEFAULT_INVOCATION
from eqasim_sa.core.indicators import OutputDeclaration
from eqasim_sa.core.methods.sobol import SobolOptions
from tests.test_campaign_run import add_execution, meta_fixture
from tests.test_canonical_morris_plan import canonical_meta
from tests.test_multiscramble_sobol_plan import multiscramble_meta_document
from tests.test_plan import meta_fixture as long_form_fixture


def _edit(meta: Path, change) -> None:
    document = yaml.safe_load(meta.read_text())
    change(document)
    meta.write_text(yaml.safe_dump(document, sort_keys=False))


def _with_outputs(document: dict, **references: list[str]) -> None:
    document["outputs"] = {
        name: {"category": "c", "simulated": "s", "references": refs}
        for name, refs in references.items()
    }


def test_minimal_new_format_loads_with_defaults(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)

    loaded = load_meta_config(meta)

    assert loaded.seeds == (41, 42) and loaded.seed_role == "replication"
    assert loaded.completeness_threshold == 1.0
    assert loaded.campaign_root.name == "campaign"
    assert loaded.factors == {"a": [1, 2], "b": ["x", "y"]}
    assert loaded.indicators == ()
    assert loaded.outputs == {"persons": OutputDeclaration("{prefix}persons.csv", ";")}
    assert loaded.execution is None


def test_omitted_campaign_root_and_lockfile_use_defaults(tmp_path: Path) -> None:
    meta, model, _, _ = meta_fixture(tmp_path)
    (model / "uv.lock").write_text("locked\n")

    def change(document: dict) -> None:
        del document["campaign_root"]
        del document["model"]["lockfile"]

    _edit(meta, change)
    loaded = load_meta_config(meta)

    assert loaded.campaign_root == (tmp_path / ".." / "campaigns" / "demo").resolve()
    assert any(path == (model / "uv.lock").resolve() for path, _ in loaded.control_states)


def test_execution_defaults_fill_backend_workers_invocation(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    meta.write_text(meta.read_text() + f"execution:\n  scratch: {scratch}\n")

    execution = load_meta_config(meta).execution

    assert execution is not None
    assert execution.backend == "local" and execution.workers == 1
    assert execution.invocation == DEFAULT_INVOCATION


@pytest.mark.parametrize(
    ("change", "allowed"),
    [
        (
            lambda d: d.update(context={"data_manifest": "manifest.json"}),
            "meta-config keys must be among campaign, campaign_root, charter, model",
        ),
        (
            lambda d: d.update(artifacts={}),
            "meta-config keys must be among campaign, campaign_root, charter, model",
        ),
        (
            lambda d: d["experiment"].update(replications={"seeds": [41, 42]}),
            "experiment (grid) keys must be among method, seeds; unknown: ",
        ),
        (
            lambda d: d["experiment"].update(seed_role="replication"),
            "experiment (grid) keys must be among method, seeds; unknown: ",
        ),
        (
            lambda d: d.update(
                execution={"scratch": "scratch", "overrides": {"processes": 1}}
            ),
            "execution keys must be among backend, workers, scratch, invocation, "
            "python, machine_options, slurm",
        ),
        (
            lambda d: d.update(indicators=[{"pair": {"scalarizer": "tv_distance"}}]),
            "indicator 0 must contain exactly one key: one of tv_distance",
        ),
        (
            lambda d: (
                _with_outputs(d, age=["INSEE"]),
                d["outputs"]["age"].update({"class": "c"}),
            ),
            "output 'age' keys must be among file, separator, category, simulated, "
            "references; unknown: class",
        ),
        (
            lambda d: d["model"].update(extra="x"),
            "model keys must be among root, config, data_manifest, lockfile",
        ),
    ],
    ids=[
        "context",
        "artifacts",
        "replications",
        "seed_role",
        "overrides",
        "pair",
        "class",
        "model",
    ],
)
def test_old_keys_are_rejected(tmp_path: Path, change, allowed: str) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    (tmp_path / "scratch").mkdir()
    _edit(meta, change)

    with pytest.raises(ValueError) as caught:
        load_meta_config(meta)
    assert allowed in str(caught.value)


def test_missing_required_root_key_is_named(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    _edit(meta, lambda d: d.pop("experiment"))

    with pytest.raises(ValueError, match="missing required: experiment"):
        load_meta_config(meta)


def test_unsupported_method_lists_supported_methods_only(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    _edit(meta, lambda d: d["experiment"].update(method="morris"))

    with pytest.raises(ValueError) as caught:
        load_meta_config(meta)
    assert str(caught.value) == (
        "unsupported experiment.method 'morris'; expected one of grid, "
        "discrete_oat, canonical_morris, sobol, multiscramble_sobol"
    )


def test_parameters_seed_points_to_experiment_seeds(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    _edit(meta, lambda d: d["parameters"].update(seed=[1, 2]))

    with pytest.raises(ValueError, match=r"experiment\.seeds, not parameters\.seed"):
        load_meta_config(meta)


def test_scientific_shorthand_requires_distribution(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    _edit(meta, lambda d: d.update(charter={"status": "scientific"}))

    with pytest.raises(ValueError) as caught:
        load_meta_config(meta)
    assert str(caught.value) == (
        "factor 'a' requires a distribution under a scientific charter "
        "(use the long form with values and distribution)"
    )


def test_completeness_threshold_accepts_int_one_rejects_bool(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    _edit(meta, lambda d: d.update(analysis={"completeness_threshold": 1}))
    loaded = load_meta_config(meta)
    assert loaded.completeness_threshold == 1.0
    assert type(loaded.completeness_threshold) is float

    _edit(meta, lambda d: d.update(analysis={"completeness_threshold": 0}))
    assert load_meta_config(meta).completeness_threshold == 0.0

    _edit(meta, lambda d: d.update(analysis={"completeness_threshold": True}))
    with pytest.raises(ValueError, match="completeness_threshold"):
        load_meta_config(meta)

    _edit(meta, lambda d: d.update(analysis={"completeness_threshold": 2}))
    with pytest.raises(ValueError, match="completeness_threshold"):
        load_meta_config(meta)


def _indicator_names(meta: Path, change) -> set[str]:
    _edit(meta, change)
    return {item.name for item in load_meta_config(meta).indicators}


def test_indicator_forms_resolve_to_expected_names(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)

    def pair(document: dict) -> None:
        _with_outputs(document, age=["INSEE", "HTS"], distance=["HTS"])
        document["indicators"] = [
            {"tv_distance": {"output": "age", "reference": "INSEE"}}
        ]

    assert _indicator_names(meta, pair) == {"tv_distance(age, ref=INSEE)"}

    def single(document: dict) -> None:
        document["indicators"] = [{"tv_distance": {"output": "age"}}]

    assert _indicator_names(meta, single) == {
        "tv_distance(age, ref=INSEE)",
        "tv_distance(age, ref=HTS)",
    }

    def several(document: dict) -> None:
        document["indicators"] = [{"tv_distance": {"outputs": ["age", "distance"]}}]

    assert _indicator_names(meta, several) == {
        "tv_distance(age, ref=INSEE)",
        "tv_distance(age, ref=HTS)",
        "tv_distance(distance, ref=HTS)",
    }

    def omitted(document: dict) -> None:
        del document["indicators"]

    assert _indicator_names(meta, omitted) == {
        "tv_distance(age, ref=INSEE)",
        "tv_distance(age, ref=HTS)",
        "tv_distance(distance, ref=HTS)",
    }

    def disabled(document: dict) -> None:
        document["indicators"] = []

    assert _indicator_names(meta, disabled) == set()


def test_single_reference_output_form_matches_pair_name(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)

    def short(document: dict) -> None:
        _with_outputs(document, age=["INSEE"])
        document["indicators"] = [{"tv_distance": {"output": "age"}}]

    short_names = _indicator_names(meta, short)

    def pair(document: dict) -> None:
        document["indicators"] = [
            {"tv_distance": {"output": "age", "reference": "INSEE"}}
        ]

    assert short_names == _indicator_names(meta, pair) == {"tv_distance(age, ref=INSEE)"}


def test_indicator_entry_keys_are_strict(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)

    def change(document: dict) -> None:
        _with_outputs(document, age=["INSEE"])
        document["indicators"] = [{"tv_distance": {"artifact": "age"}}]

    _edit(meta, change)
    with pytest.raises(ValueError, match="output"):
        load_meta_config(meta)


def test_sobol_without_outputs_explains_outputs(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    _edit(
        meta,
        lambda d: d.update(
            experiment={
                "method": "sobol",
                "seeds": [101, 102],
                "base_sample_size": 2,
            }
        ),
    )

    with pytest.raises(ValueError, match="declare outputs"):
        load_meta_config(meta)


def test_sobol_seeds_become_the_seed_factor(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)

    def change(document: dict) -> None:
        document["experiment"] = {
            "method": "sobol",
            "seeds": [101, 102],
            "base_sample_size": 2,
        }
        _with_outputs(document, age=["INSEE"])

    _edit(meta, change)
    loaded = load_meta_config(meta)

    assert loaded.seed_role == "factor" and loaded.seeds == (101, 102)
    assert "seed" not in loaded.factors
    assert loaded.method_config.options == SobolOptions(999, 0.95)
    assert isinstance(loaded.method_config.experiment.design_seed, int)


def test_sobol_requires_two_seeds(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)

    def change(document: dict) -> None:
        document["experiment"] = {
            "method": "sobol",
            "seeds": [101],
            "base_sample_size": 2,
        }
        _with_outputs(document, age=["INSEE"])

    _edit(meta, change)
    with pytest.raises(
        ValueError, match="experiment.seeds requires at least two values for sobol"
    ):
        load_meta_config(meta)


def test_machine_options_replace_overrides(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    add_execution(meta, scratch, machine_options={"processes": 1})
    loaded = load_meta_config(meta)
    assert loaded.execution is not None
    assert loaded.execution.overrides == {"processes": 1}

    meta.write_text(meta.read_text().replace("machine_options", "overrides"))
    with pytest.raises(ValueError, match="machine_options"):
        load_meta_config(meta)


def test_machine_options_errors_use_the_new_name(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    add_execution(meta, scratch, machine_options={"random_seed": 1})

    with pytest.raises(ValueError, match="machine_options 'random_seed'"):
        load_meta_config(meta)


def test_default_indicators_skip_outputs_without_references(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)

    def change(document: dict) -> None:
        _with_outputs(document, age=["INSEE"], custom_only=[])
        document["outputs"]["custom_only"]["file"] = "custom_only.csv"
        document.pop("indicators", None)

    _edit(meta, change)
    loaded = load_meta_config(meta)

    assert {item.name for item in loaded.indicators} == {"tv_distance(age, ref=INSEE)"}
    assert set(loaded.outputs) == {"age", "custom_only"}


def test_factor_transport_errors_name_the_factor(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    _edit(meta, lambda d: d["parameters"].update(a=[1, True]))

    with pytest.raises(TypeError) as caught:
        load_meta_config(meta)
    assert "factor 'a' is not faithfully representable" in str(caught.value)
    assert "override" not in str(caught.value)


def test_machine_options_transport_errors_use_the_new_name(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    add_execution(meta, scratch, machine_options={"data_path": "bad\u0000path"})

    with pytest.raises(ValueError) as caught:
        load_meta_config(meta)
    assert "machine_options 'data_path'" in str(caught.value)
    assert "override" not in str(caught.value)


@pytest.mark.parametrize(
    ("key", "value"),
    [("experiment", "grid"), ("outputs", ["age"]), ("execution", None)],
)
def test_malformed_block_types_name_the_key(tmp_path: Path, key: str, value) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    _edit(meta, lambda d: d.__setitem__(key, value))
    with pytest.raises((TypeError, ValueError), match=key):
        load_meta_config(meta)


def test_scalar_parameter_says_it_must_be_a_list(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    _edit(meta, lambda d: d["parameters"].update(a=0.001))
    with pytest.raises(
        ValueError,
        match=r"parameter 'a' must be a list of values, e\.g\. a: \[a, b\]",
    ):
        load_meta_config(meta)


def _sub(tmp_path: Path) -> Path:
    (tmp_path / "b").mkdir()
    return tmp_path / "b"


def test_experiment_and_analysis_key_errors_name_the_keys(tmp_path: Path) -> None:
    meta, _, _, _ = meta_fixture(tmp_path)
    _edit(meta, lambda d: d["experiment"].update(seed_role="x"))
    with pytest.raises(ValueError, match=r"experiment \(grid\) keys.*unknown: seed_role"):
        load_meta_config(meta)
    meta, _, _, _ = meta_fixture(_sub(tmp_path))
    _edit(meta, lambda d: d.update(analysis={"bootstrap_resamples": 9}))
    with pytest.raises(ValueError, match=r"analysis keys.*unknown: bootstrap_resamples"):
        load_meta_config(meta)


def _method_document(method: str, tmp_path: Path) -> tuple[Path, dict]:
    """A valid meta-config of ``method`` over the factors ``a`` and ``b``."""

    if method == "canonical_morris":
        meta = canonical_meta(tmp_path)
        return meta, yaml.safe_load(meta.read_text())
    if method == "multiscramble_sobol":
        meta, _, _, _ = long_form_fixture(tmp_path)
        return meta, multiscramble_meta_document(meta)
    meta, _, _, _ = meta_fixture(tmp_path)
    document = yaml.safe_load(meta.read_text())
    if method == "grid":
        return meta, document
    _with_outputs(document, age=["ref"])
    if method == "discrete_oat":
        document["parameters"]["b"] = [1.5, 2.5, 4.0]
        document["experiment"].update(method=method, trajectories=2, design_seed=1)
    else:
        document["experiment"].update(method=method, base_sample_size=4, design_seed=1)
        document["analysis"] = {"bootstrap_resamples": 19, "confidence_level": 0.95}
    return meta, document


def _write_document(meta: Path, document: dict) -> None:
    """As JSON: it is YAML, without the aliases that the loader refuses. The
    eqasim config gets every parameter it lacks."""

    meta.write_text(json.dumps(document, allow_nan=False))
    config = meta.parent / "model" / "config.yml"
    model = yaml.safe_load(config.read_text())
    for name in document["parameters"]:
        model["config"].setdefault(name, 0)
    config.write_text(json.dumps(model))


def _experiment(**values: object):  # type: ignore[no-untyped-def]
    return lambda document: document["experiment"].update(values)


def _analysis(**values: object):  # type: ignore[no-untyped-def]
    return lambda document: document.setdefault("analysis", {}).update(values)


def _both(*changes):  # type: ignore[no-untyped-def]
    return lambda document: [change(document) for change in changes]


def _drop(section: str, key: str):  # type: ignore[no-untyped-def]
    return lambda document: document[section].pop(key)


def _charter_status(status: str):  # type: ignore[no-untyped-def]
    return lambda document: document.update(charter={"status": status})


def _parameters(**values: object):  # type: ignore[no-untyped-def]
    return lambda document: document.update(parameters=copy.deepcopy(values))


NO_PARAMETER = _parameters()


DISTRIBUTION = {
    "family": "discrete_uniform", "transform": "identity", "provenance": "declared",
}


def _many(count: int, scientific: bool = False):  # type: ignore[no-untyped-def]
    """Replace the parameters by ``count`` others."""

    declaration = (
        {"values": [1, 2], "distribution": DISTRIBUTION} if scientific else [1, 2]
    )
    return _parameters(**{f"p{index}": declaration for index in range(count)})


def _configurations(scientific: bool):  # type: ignore[no-untyped-def]
    declaration: dict = {"configurations": {"one": ["x"], "two": ["y"]}}
    if scientific:
        declaration["distribution"] = DISTRIBUTION
    return lambda document: document["parameters"].update(a=declaration)


def _charter(change):  # type: ignore[no-untyped-def]
    return lambda document: change(document["charter"])


def _production(document: dict) -> None:
    document["charter"]["stochastic"]["allocation"].update(
        phase="production", selected_replications=3, provenance="Pilot campaign"
    )


def _finite_seed(document: dict) -> None:
    document["charter"]["stochastic"] = {
        "target": "finite_seed_factor",
        "random_source": "simulator_seed",
        "intrinsic_variance": "not_identified",
        "common_random_numbers": "none",
        "support_interpretation": "declared_finite_nuisance",
    }


def _conditional_mean(document: dict) -> None:
    document["charter"]["stochastic"] = {
        "target": "conditional_mean",
        "random_source": "simulator_seed",
        "intrinsic_variance": "report",
        "common_random_numbers": "within_trajectory",
        "allocation": {
            "phase": "pilot",
            "variance_quantile": 0.9,
            "target_mcse": 0.01,
            "minimum_replications": 2,
            "maximum_replications": 10,
            "selected_replications": None,
            "provenance": None,
        },
    }


def _dependent(*factors: str):  # type: ignore[no-untyped-def]
    return _charter(
        lambda charter: charter["uncertainty"]["dependence"].update(
            kind="declared",
            groups=[{"factors": list(factors), "model": "joint", "provenance": "p"}],
        )
    )


def _objective(objective: str, **more: object):  # type: ignore[no-untyped-def]
    return _charter(
        lambda charter: charter["decision"].update(objective=objective, **more)
    )


def _stopping(**values: object):  # type: ignore[no-untyped-def]
    return _charter(lambda charter: charter["stopping"]["criteria"][0].update(values))


def _without_outputs(document: dict) -> None:
    document["outputs"] = {"persons": {}}
    document.pop("indicators", None)


BOOTSTRAP = (
    "analysis {} bootstrap_resamples must be a signed-int64 integer between {} and "
    "the operational safe cap 100000"
)
CONFIDENCE = "analysis.confidence_level must be a finite float in (0,1)"
NO_INDICATOR = (
    "{} requires at least one indicator; declare outputs (and optionally indicators)"
)
LEVELS = (
    "experiment.levels must be an even integer greater than or equal to 4 "
    "and at most 1024"
)
CANDIDATES = (
    "experiment.candidate_trajectories must be an integer strictly greater than "
    "trajectories and at most 500"
)
SAMPLE_SIZE = (
    "experiment.base_sample_size must be a power of two greater than or equal to 2"
)
SAMPLE_SIZES = (
    "experiment.base_sample_sizes must be sorted powers of two at least 2, each doubling"
)
SCRAMBLES = (
    "experiment.scramble_seeds must contain at least four unique uint64 integers"
)
CHECKPOINTS = (
    "analysis.convergence_checkpoints must be sorted unique integers at least 2 "
    "ending at trajectories"
)
SCREENING = (
    "analysis.screening_top_k must be a positive integer no greater than factor count"
)
TRAJECTORIES = "experiment.trajectories must be a strictly positive integer"
MORRIS_TRAJECTORIES = "experiment.trajectories must be an integer at least 2"
INT64_SEED = "experiment.design_seed must be a signed int64"
UINT64_SEED = "experiment.design_seed must be an unsigned 64-bit integer"
PROVENANCE = "experiment.seeds_provenance must be a non-empty string"

# What ``load_meta_config`` refuses before it reads any file of the model, in the
# order of its checks: method -> (change of a valid document, complete message).
EARLY_REFUSALS: dict[str, list[tuple]] = {
    "grid": [
        (
            _drop("experiment", "seeds"),
            "experiment (grid) keys must be among method, seeds; missing required: seeds",
        ),
        (
            _analysis(bootstrap_resamples=9),
            "analysis keys must be among completeness_threshold; "
            "unknown: bootstrap_resamples",
        ),
    ],
    "discrete_oat": [
        (
            _drop("experiment", "trajectories"),
            "experiment (discrete_oat) keys must be among method, seeds, trajectories, "
            "design_seed; missing required: trajectories",
        ),
        (
            _analysis(confidence_level=0.9),
            "analysis keys must be among completeness_threshold; unknown: confidence_level",
        ),
        (
            _charter_status("scientific"),
            "discrete_oat requires charter.status demonstration",
        ),
        (_experiment(trajectories=0), TRAJECTORIES),
        (_experiment(trajectories=True), TRAJECTORIES),
        (_experiment(design_seed=2**63), INT64_SEED),
        (_experiment(design_seed=-(2**63) - 1), INT64_SEED),
        (_experiment(design_seed=True), INT64_SEED),
        (
            _analysis(completeness_threshold=0.9),
            "adjacent OAT analysis.completeness_threshold must equal 1.0",
        ),
    ],
    "canonical_morris": [
        (
            _drop("experiment", "levels"),
            "experiment (canonical_morris) keys must be among method, seeds, levels, "
            "trajectories, candidate_trajectories, design_seed; missing required: levels",
        ),
        (
            _drop("analysis", "screening_top_k"),
            "analysis keys must be among bootstrap_resamples, completeness_threshold, "
            "confidence_level, convergence_checkpoints, screening_top_k; "
            "missing required: screening_top_k",
        ),
        (
            _charter_status("demonstration"),
            "canonical_morris requires charter.status scientific",
        ),
        (_experiment(levels=2), LEVELS),
        (_experiment(levels=5), LEVELS),
        (_experiment(levels=1025), LEVELS),
        (_experiment(levels=1026), LEVELS),
        (_experiment(levels=2**40), LEVELS),
        (_experiment(levels=2**64), LEVELS),
        (_experiment(levels=4.0), LEVELS),
        (_experiment(trajectories=1), MORRIS_TRAJECTORIES),
        (_experiment(trajectories=3.0), MORRIS_TRAJECTORIES),
        (_experiment(candidate_trajectories=3), CANDIDATES),
        (_experiment(candidate_trajectories=501), CANDIDATES),
        (_experiment(candidate_trajectories="8"), CANDIDATES),
        (_experiment(design_seed=2**63), INT64_SEED),
        (
            _analysis(completeness_threshold=0.9),
            "canonical Morris analysis.completeness_threshold must equal 1.0",
        ),
        (_analysis(bootstrap_resamples=99), BOOTSTRAP.format("canonical_morris", 100)),
        (
            _analysis(bootstrap_resamples=100_001),
            BOOTSTRAP.format("canonical_morris", 100),
        ),
        (_analysis(confidence_level=1.0), CONFIDENCE),
        (_analysis(confidence_level=0), CONFIDENCE),
        (_analysis(convergence_checkpoints=3), CHECKPOINTS),
        (_analysis(convergence_checkpoints=[]), CHECKPOINTS),
        (_analysis(convergence_checkpoints=[1, 3]), CHECKPOINTS),
        (_analysis(convergence_checkpoints=[3, 2]), CHECKPOINTS),
        (_analysis(convergence_checkpoints=[2, 4]), CHECKPOINTS),
        (_analysis(convergence_checkpoints=[[2], 3]), CHECKPOINTS),
    ],
    "sobol": [
        (
            _drop("experiment", "base_sample_size"),
            "experiment (sobol) keys must be among method, seeds, base_sample_size, "
            "design_seed; missing required: base_sample_size",
        ),
        (
            _analysis(screening_top_k=1),
            "analysis keys must be among bootstrap_resamples, completeness_threshold, "
            "confidence_level; unknown: screening_top_k",
        ),
        (_charter_status("scientific"), "sobol requires charter.status demonstration"),
        (_experiment(base_sample_size=1), SAMPLE_SIZE),
        (_experiment(base_sample_size=6), SAMPLE_SIZE),
        (_experiment(base_sample_size=4.0), SAMPLE_SIZE),
        (_experiment(design_seed=-1), UINT64_SEED),
        (_experiment(design_seed=2**64), UINT64_SEED),
        (
            _analysis(completeness_threshold=0.9),
            "Sobol analysis.completeness_threshold must equal 1.0",
        ),
        (_analysis(bootstrap_resamples=0), BOOTSTRAP.format("sobol", 1)),
        (_analysis(bootstrap_resamples=True), BOOTSTRAP.format("sobol", 1)),
        (_analysis(bootstrap_resamples=100_001), BOOTSTRAP.format("sobol", 1)),
        (_analysis(confidence_level=0.0), CONFIDENCE),
        (_analysis(confidence_level="0.9"), CONFIDENCE),
        (
            _experiment(seeds=[41]),
            "experiment.seeds requires at least two values for sobol",
        ),
    ],
    "multiscramble_sobol": [
        (
            _drop("experiment", "seeds_provenance"),
            "experiment (multiscramble_sobol) keys must be among method, seeds, "
            "base_sample_sizes, scramble_seeds, seeds_provenance; "
            "missing required: seeds_provenance",
        ),
        (
            _analysis(bootstrap_resamples=9),
            "analysis keys must be among completeness_threshold, confidence_level; "
            "unknown: bootstrap_resamples",
        ),
        (
            _charter_status("demonstration"),
            "multiscramble_sobol requires charter.status scientific",
        ),
        (_experiment(base_sample_sizes=4), SAMPLE_SIZES),
        (_experiment(base_sample_sizes=[]), SAMPLE_SIZES),
        (_experiment(base_sample_sizes=[1, 2]), SAMPLE_SIZES),
        (_experiment(base_sample_sizes=[3, 6]), SAMPLE_SIZES),
        (_experiment(base_sample_sizes=[4, 2]), SAMPLE_SIZES),
        (_experiment(base_sample_sizes=[2, 8]), SAMPLE_SIZES),
        (_experiment(base_sample_sizes=[[2], 4]), SAMPLE_SIZES),
        (_experiment(scramble_seeds=16), SCRAMBLES),
        (_experiment(scramble_seeds=[16, 20, 21]), SCRAMBLES),
        (_experiment(scramble_seeds=[16, 20, 21, 21]), SCRAMBLES),
        (_experiment(scramble_seeds=[16, 20, 21, -1]), SCRAMBLES),
        (_experiment(scramble_seeds=[16, 20, 21, 2**64]), SCRAMBLES),
        (
            _analysis(completeness_threshold=0.9),
            "multi-scramble Sobol analysis.completeness_threshold must equal 1.0",
        ),
        (_analysis(confidence_level=1.5), CONFIDENCE),
        (
            _experiment(seeds=[41]),
            "experiment.seeds requires at least two values for multiscramble_sobol",
        ),
        (_experiment(seeds_provenance=" "), PROVENANCE),
        (_experiment(seeds_provenance=3), PROVENANCE),
    ],
}

# What it refuses afterwards, when the factors, then the charter, are known.
LATE_REFUSALS: dict[str, list[tuple]] = {
    "discrete_oat": [
        (_configurations(False), "discrete_oat does not support structured factors"),
        (
            _parameters(a=[1]),
            "discrete OAT factor 'a' needs two or more numeric levels of the same type",
        ),
        (
            _parameters(a=[2, 1]),
            "discrete OAT factor 'a' levels must be distinct and strictly increasing",
        ),
        (
            _parameters(a=[-1.5e308, 1.5e308]),
            "discrete OAT factor 'a' range and normalized deltas must be finite and "
            "representable",
        ),
        (NO_PARAMETER, "trajectory design requires at least one factor"),
        (
            _experiment(trajectories=17),
            "experiment.trajectories exceeds discrete OAT candidate count 16",
        ),
        (_without_outputs, NO_INDICATOR.format("discrete_oat")),
    ],
    "canonical_morris": [
        (_configurations(True), "canonical_morris does not support structured factors"),
        (
            lambda document: document["parameters"]["a"].update(values=[1, 2.0]),
            "factor 'a' values must be homogeneous scalars",
        ),
        (NO_PARAMETER, "trajectory design requires at least one factor"),
        (
            _both(_many(1, scientific=True), _analysis(screening_top_k=0)),
            "experiment.candidate_trajectories exceeds canonical candidate count 4",
        ),
        (
            _both(_many(8, scientific=True), _experiment(candidate_trajectories=500)),
            "canonical Morris candidate selection exceeds the deterministic "
            "distance-computation budget",
        ),
        (_analysis(screening_top_k=0), SCREENING),
        (_analysis(screening_top_k=3), SCREENING),
        (_analysis(screening_top_k=1.0), SCREENING),
        (
            _both(
                _analysis(bootstrap_resamples=100_000),
                _experiment(seeds=list(range(100))),
            ),
            "canonical Morris bootstrap work exceeds the operational safe cap of "
            "50000000 work cells",
        ),
        (_without_outputs, NO_INDICATOR.format("canonical_morris")),
        (
            _finite_seed,
            "canonical_morris requires stochastic.target conditional_mean",
        ),
        (
            _production,
            "canonical_morris production replication seed count must equal "
            "selected_replications",
        ),
        (
            _experiment(seeds=[41]),
            "canonical_morris pilot replication seed count must be at least "
            "minimum_replications",
        ),
        (
            _objective("fp"),
            "canonical_morris requires sensitivity objective screening",
        ),
        (
            _dependent("a", "b"),
            "canonical_morris requires independent parameter dependence",
        ),
        (
            _stopping(metric="ci_width"),
            "canonical_morris stopping must declare exactly the rank_stability metric",
        ),
        (
            _stopping(consecutive_checks=2),
            "canonical_morris stopping consecutive_checks must be at most 1 for "
            "2 checkpoints",
        ),
    ],
    "sobol": [
        (
            _parameters(a=[1]),
            "factor 'a' values must contain at least two distinct values",
        ),
        (
            _parameters(a=[1, 1]),
            "factor 'a' values must contain at least two distinct values",
        ),
        (_parameters(a=[1, 2.0]), "factor 'a' values must be homogeneous scalars"),
        (NO_PARAMETER, "Sobol requires at least two factors including seed"),
        (_many(10_600), "Sobol supports at most 10600 factors"),
        (
            _experiment(base_sample_size=2**60),
            "Sobol N(2D+2) must fit in signed int64",
        ),
        (
            _both(
                _analysis(bootstrap_resamples=100_000), _experiment(base_sample_size=64)
            ),
            "Sobol bootstrap B*N*(2D+2) exceeds the operational safe cap of "
            "50000000 work cells",
        ),
        (_without_outputs, NO_INDICATOR.format("sobol")),
    ],
    "multiscramble_sobol": [
        (
            lambda document: document["parameters"]["a"].update(values=[1, 2.0]),
            "factor 'a' values must be homogeneous scalars",
        ),
        (
            NO_PARAMETER,
            "multi-scramble Sobol requires 2 to 10600 factors including seed",
        ),
        (
            _experiment(base_sample_sizes=[2**60]),
            "multi-scramble Sobol S*N*(2D+2) must fit in signed int64",
        ),
        (
            _experiment(base_sample_sizes=[2**20]),
            "multi-scramble Sobol allocation exceeds the safe cap of 1000000 "
            "design positions",
        ),
        (
            _both(_many(39, scientific=True), _experiment(base_sample_sizes=[2048])),
            "multi-scramble Sobol allocation exceeds the safe cap of 20000000 "
            "table cells",
        ),
        (_without_outputs, NO_INDICATOR.format("multiscramble_sobol")),
        (
            _conditional_mean,
            "multiscramble_sobol requires stochastic.target finite_seed_factor",
        ),
        (
            _objective("screening"),
            "multiscramble_sobol requires sensitivity objective fp or ff",
        ),
        (
            _dependent("a", "seed"),
            "multiscramble_sobol requires independent parameter dependence",
        ),
        (
            _objective("ff", practical_tolerance=1.01),
            "multiscramble_sobol practical_tolerance must be a dimensionless "
            "total-order variance-share tolerance in [0,1]",
        ),
        (
            _stopping(metric="rank_stability"),
            "multiscramble_sobol stopping must declare exactly the ci_width metric",
        ),
        (
            _stopping(consecutive_checks=3),
            "multiscramble_sobol stopping consecutive_checks must be at most 2 for "
            "2 checkpoints",
        ),
    ],
}


def _cases(refusals: dict[str, list[tuple]], when: str) -> list:
    return [
        pytest.param(method, change, message, id=f"{method}-{when}-{index}")
        for method, cases in refusals.items()
        for index, (change, message) in enumerate(cases)
    ]


@pytest.mark.parametrize("method", sorted(EARLY_REFUSALS))
def test_the_documents_that_the_refusals_change_are_valid(
    method: str, tmp_path: Path
) -> None:
    meta, document = _method_document(method, tmp_path)
    _write_document(meta, document)

    assert load_meta_config(meta).method == method


def test_canonical_morris_accepts_up_to_1024_levels(tmp_path: Path) -> None:
    meta, document = _method_document("canonical_morris", tmp_path)
    _experiment(levels=1024)(document)
    _write_document(meta, document)

    assert load_meta_config(meta).method_config.experiment.levels == 1024


@pytest.mark.parametrize(
    ("method", "change", "message"), _cases(EARLY_REFUSALS, "early") + _cases(LATE_REFUSALS, "late")
)
def test_the_loader_names_the_mistake_of_a_method(
    method: str, change, message: str, tmp_path: Path
) -> None:
    meta, document = _method_document(method, tmp_path)
    change(document)
    _write_document(meta, document)

    with pytest.raises((TypeError, ValueError)) as caught:
        load_meta_config(meta)
    assert str(caught.value) == message


@pytest.mark.parametrize(("method", "change", "message"), _cases(EARLY_REFUSALS, "early"))
def test_settings_are_checked_before_model_files(
    method: str, change, message: str, tmp_path: Path
) -> None:
    meta, document = _method_document(method, tmp_path)
    change(document)
    _write_document(meta, document)
    shutil.rmtree(tmp_path / "model")

    with pytest.raises(ValueError) as caught:
        load_meta_config(meta)
    assert str(caught.value) == message


def _successive_mistakes() -> list:
    """Two successive checks of a method: the first one speaks. A mistake in a
    factor does not go with the absence of any."""

    return [
        pytest.param(method, first, second, message, id=f"{method}-{index}")
        for method, early in EARLY_REFUSALS.items()
        for cases in ([*early, *LATE_REFUSALS.get(method, [])],)
        for index, ((first, message), (second, other)) in enumerate(pairwise(cases))
        if message != other and second is not NO_PARAMETER
    ]


@pytest.mark.parametrize(
    ("method", "first", "second", "message"), _successive_mistakes()
)
def test_the_loader_reports_the_first_of_two_mistakes(
    method: str, first, second, message: str, tmp_path: Path
) -> None:
    meta, document = _method_document(method, tmp_path)
    second(document)
    first(document)
    _write_document(meta, document)

    with pytest.raises((TypeError, ValueError)) as caught:
        load_meta_config(meta)
    assert str(caught.value) == message
