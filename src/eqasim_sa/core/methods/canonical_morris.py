"""The ``canonical_morris`` method: scientific screening with Morris trajectories."""

import hashlib
import json
import math
import re
import statistics
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal

import numpy as np
import pyarrow as pa

from eqasim_sa.core.charter import (
    validate_scientific_contract,
    validate_scientific_stopping,
)
from eqasim_sa.core.context_identity import ExecutionContextIdentity
from eqasim_sa.core.indicators import validate_outputs_declaration
from eqasim_sa.core.methods.canonical_morris_plan import (
    CANONICAL_MORRIS_DOMAIN,
    MAX_CANONICAL_MORRIS_CANDIDATES,
    MAX_CANONICAL_MORRIS_LEVELS,
    MAX_CANONICAL_MORRIS_DISTANCE_TERMS,
    CanonicalMorrisDefinition,
    SeedCollision,
    UnchangedStep,
    _canonical_definition,
    _canonical_morris_positions,
    _selected_trajectories,
    canonical_morris_distance_terms,
    changed_factor,
    is_morris_candidates,
    is_morris_levels,
    is_morris_trajectories,
    validate_canonical_morris_bootstrap_work,
)
from eqasim_sa.core.methods.common import (
    _json,
    allows,
    as_tuple,
    check_bootstrap_resamples,
    check_confidence_level,
    check_options_type,
    check_signed_design_seed,
    check_trajectory_cost,
    check_trajectory_factors,
    design_id,
    is_signed_int64,
    trajectory_role,
    validate_scientific_software_binding,
)
from eqasim_sa.core.methods.design import CanonicalMorrisDesign
from eqasim_sa.core.methods.method import (
    Cost,
    MethodTables,
    Position,
    Sealed,
    SettingError,
)
from eqasim_sa.core.methods.structured import FIXED
from eqasim_sa.utils.arrow import rows_to_table

CANONICAL_MORRIS_BOOTSTRAP_DOMAIN = b"eqasim-sa:bootstrap:canonical-morris:v1\0"


@dataclass(frozen=True)
class CanonicalMorrisOptions:
    """The bootstrap, the checkpoints and the screening. The plan seals them."""

    bootstrap_resamples: int
    confidence_level: float
    convergence_checkpoints: tuple[int, ...]
    screening_top_k: int


def experiment_limits(values: Mapping[str, object]) -> None:
    """The limits of the settings that draw and select the trajectories."""

    levels, trajectories = values["levels"], values["trajectories"]
    candidates = values["candidate_trajectories"]
    if not is_morris_levels(levels):
        raise SettingError(
            "levels",
            "must be an even integer greater than or equal to 4 "
            f"and at most {MAX_CANONICAL_MORRIS_LEVELS}",
        )
    if not is_morris_trajectories(trajectories):
        raise SettingError("trajectories", "must be an integer at least 2")
    if not is_morris_candidates(candidates, trajectories):
        raise SettingError(
            "candidate_trajectories",
            "must be an integer strictly greater than trajectories "
            f"and at most {MAX_CANONICAL_MORRIS_CANDIDATES}",
        )
    check_signed_design_seed(values["design_seed"])


def option_limits(values: Mapping[str, object]) -> None:
    """The limits of ``CanonicalMorrisOptions``.

    The last checkpoint is compared with ``trajectories`` when the values have it:
    the options of an analysis do not. ``screening_top_k`` may be missing: a
    configuration checks it later, once it knows the factors.
    """

    _check_resamples(values["bootstrap_resamples"])
    check_confidence_level(values["confidence_level"])
    checkpoints = values["convergence_checkpoints"]
    if (
        not isinstance(checkpoints, tuple)
        or not checkpoints
        or any(type(value) is not int or value < 2 for value in checkpoints)
        or tuple(sorted(set(checkpoints))) != checkpoints
        or checkpoints[-1] != values.get("trajectories", checkpoints[-1])
    ):
        raise SettingError(
            "convergence_checkpoints",
            "must be sorted unique integers at least 2 ending at trajectories",
        )
    if "screening_top_k" in values:
        _check_screening(values["screening_top_k"])


def _check_resamples(value: object) -> None:
    check_bootstrap_resamples(value, minimum=100)


def _check_screening(top_k: object, factors: int | None = None) -> None:
    if type(top_k) is not int or top_k < 1 or factors is not None and top_k > factors:
        raise SettingError(
            "screening_top_k",
            "must be a positive integer no greater than factor count",
        )


def design_limits(
    values: Mapping[str, object], factors: int, replications: int
) -> None:
    """The limits that depend on the factors and on the seeds.

    ``values`` holds the settings of the experiment and of the analysis, already
    within their own limits, except ``screening_top_k``.
    """

    trajectories = values["trajectories"]
    candidates = values["candidate_trajectories"]
    check_trajectory_factors(factors)
    _check_candidate_count(candidates, values["levels"], factors)
    _check_distances(candidates, trajectories, factors)
    _check_screening(values["screening_top_k"], factors)
    validate_canonical_morris_bootstrap_work(
        values["bootstrap_resamples"],
        factors,
        trajectories,
        replications,
        values["convergence_checkpoints"],
    )


def _check_candidate_count(candidates: int, levels: int, factors: int) -> None:
    universe = math.factorial(factors) * levels**factors
    if candidates > universe:
        raise SettingError(
            "candidate_trajectories",
            f"exceeds canonical candidate count {universe}",
        )


def _check_distances(candidates: int, trajectories: int, factors: int) -> None:
    if canonical_morris_distance_terms(
        factors, candidates, trajectories
    ) > MAX_CANONICAL_MORRIS_DISTANCE_TERMS:
        raise ValueError(
            "canonical Morris candidate selection exceeds the deterministic "
            "distance-computation budget"
        )


def replication_limits(
    seeds: int, *, pilot: bool, minimum: int, selected: int | None
) -> None:
    """The number of seeds that the allocation of the charter requires."""

    if pilot:
        if seeds < minimum:
            raise ValueError(
                "canonical_morris pilot replication seed count must be at least "
                "minimum_replications"
            )
    elif seeds != selected:
        raise ValueError(
            "canonical_morris production replication seed count must equal "
            "selected_replications"
        )


@dataclass(frozen=True)
class _OpenedCanonicalMorris:
    plan: pa.Table
    definition: CanonicalMorrisDefinition
    places: list[int]  # of each row of the plan, among the positions

    @property
    def scientific_contract(self) -> dict:
        return self.definition.design["scientificContract"]

    @property
    def numerical_engine(self) -> dict:
        return self.definition.design["numericalEngine"]

    @property
    def pilot(self) -> bool:
        stochastic = self.scientific_contract["charter"]["stochastic"]
        return stochastic["allocation"]["phase"] == "pilot"

    def tables(self, observations: list[tuple[str, str, float]]) -> MethodTables:
        ranking, convergence, reversals, noise = _canonical_morris_tables(
            self, observations
        )
        outputs: dict[str, pa.Table | bytes] = {
            "sensitivity": ranking,
            "convergence": convergence,
            "rankReversals": reversals,
            "noiseFloor": noise,
        }
        if self.pilot:
            outputs["replicationAllocation"] = json.dumps(
                _replication_allocation(self.definition.design, noise),
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode()
        return MethodTables(outputs, ranking, convergence)


class CanonicalMorris:
    """The ``canonical_morris`` method."""

    name = "canonical_morris"
    label = "canonical Morris"
    request_subject = "canonical_morris"
    domain = CANONICAL_MORRIS_DOMAIN
    seed_role: str | None = "replication"
    scientific = True
    requires_complete = True
    requires_indicator = True
    distinct_levels = True
    distinct_runs = False
    warns_capacity = False
    accepts_reordered_rows = False
    formula = "T(D+1)R"

    def validate_options(self, options) -> None:  # type: ignore[no-untyped-def]
        check_options_type(self, options, CanonicalMorrisOptions)
        option_limits(vars(options))

    def check_factors(self, design: CanonicalMorrisDesign) -> None:
        if design.structured_factors:
            raise ValueError("canonical_morris does not support structured factors")

    def check_settings(self, design: CanonicalMorrisDesign) -> None:
        experiment_limits(vars(design))

    def validate(self, design: CanonicalMorrisDesign) -> tuple[str, ...]:
        names = tuple(sorted(design.factors))
        option_limits(vars(design))
        design_limits(vars(design), len(names), len(design.seeds))
        if set(design.distributions) != set(names):
            raise ValueError("distributions must exactly match canonical Morris factors")
        for name in names:
            distribution = design.distributions[name]
            if not isinstance(distribution, dict) or set(distribution) != {
                "family", "transform", "provenance"
            }:
                raise ValueError(f"distribution for factor {name!r} has invalid keys")
            if (
                distribution["family"] != "discrete_uniform"
                or distribution["transform"] != "identity"
                or not isinstance(distribution["provenance"], str)
                or not distribution["provenance"]
            ):
                raise ValueError(
                    f"distribution for factor {name!r} must be discrete_uniform/identity with provenance"
                )
        if not isinstance(design.scientific_contract, dict):
            raise TypeError("scientific_contract must be a mapping")
        _json(design.scientific_contract)
        validate_scientific_contract(
            design.scientific_contract, design.factors, design.distributions
        )
        validate_scientific_software_binding(
            design.scientific_contract, design.context_descriptor
        )
        stochastic = design.scientific_contract["charter"]["stochastic"]
        if stochastic["target"] != "conditional_mean":
            raise ValueError(
                "canonical Morris scientific_contract requires conditional_mean"
            )
        allocation = stochastic["allocation"]
        replication_limits(
            len(design.seeds),
            pilot=allocation["phase"] == "pilot",
            minimum=allocation["minimum_replications"],
            selected=allocation["selected_replications"],
        )
        validate_scientific_stopping(
            "canonical_morris",
            design.scientific_contract["charter"]["stopping"],
            len(design.convergence_checkpoints),
        )
        return names

    def cost(self, design: CanonicalMorrisDesign) -> Cost:
        inputs = {
            "D": len(design.factors),
            "T": design.trajectories,
            "R": len(design.seeds),
        }
        return Cost(inputs, inputs["T"] * (inputs["D"] + 1) * inputs["R"])

    def check_cost(self, cost: Cost) -> None:
        check_trajectory_cost(cost)

    def seal(self, design: CanonicalMorrisDesign, names: tuple[str, ...]) -> Sealed:
        sealed, selected = _canonical_definition(design, names)
        return Sealed(
            b"2",
            {
                b"canonicalMorrisDesignVersion": b"3",
                b"canonicalMorrisDesign": _json(sealed),
            },
            CanonicalMorrisDefinition(sealed, selected),
        )

    def positions(self, definition: CanonicalMorrisDefinition) -> Iterator[Position]:
        return _canonical_morris_positions(definition)

    def open(self, plan: pa.Table, options) -> _OpenedCanonicalMorris:  # type: ignore[no-untyped-def]
        """Validate the metadata, select the trajectories again, then compare each
        row with its position.

        The rows may be in any order: their ``designId`` identifies them.
        """

        design, context_hash = _sealed_design(plan, options)
        candidates = design["candidateDefinition"]
        definition = CanonicalMorrisDefinition(
            design,
            _selected_trajectories(
                tuple(factor["name"] for factor in design["factors"]),
                candidates=candidates["candidateTrajectories"],
                trajectories=design["trajectories"],
                levels=design["p"],
                seed=candidates["designSeed"],
            ),
        )
        _validate_trajectories(definition)
        return _OpenedCanonicalMorris(
            plan, definition, _validate_rows(plan, definition, context_hash)
        )


def _sealed_design(plan: pa.Table, options) -> tuple[dict, str]:  # type: ignore[no-untyped-def]
    """Validate the metadata, the columns and the number of rows; return the
    sealed design and the context hash."""

    from eqasim_sa.core.run import validate_model_document
    from eqasim_sa.core.sensitivity import morris_engine_descriptor

    metadata = plan.schema.metadata or {}
    required_metadata = {
        b"planSchemaVersion",
        b"canonicalizationVersion",
        b"contextDescriptor",
        b"outputsDeclaration",
        b"modelDocument",
        b"canonicalMorrisDesignVersion",
        b"canonicalMorrisDesign",
    }
    if (
        set(metadata) != required_metadata
        or metadata.get(b"planSchemaVersion") != b"2"
        or metadata.get(b"canonicalizationVersion") != b"1"
        or metadata.get(b"canonicalMorrisDesignVersion") != b"3"
    ):
        raise ValueError("canonical Morris plan metadata is missing or unsupported")
    validate_outputs_declaration(metadata[b"outputsDeclaration"])
    validate_model_document(metadata[b"modelDocument"])
    try:
        design = json.loads(metadata[b"canonicalMorrisDesign"])
        descriptor = json.loads(metadata[b"contextDescriptor"])
        design_bytes = _json(design)
    except Exception as error:
        raise ValueError("canonical Morris metadata is invalid") from error
    try:
        context_identity = ExecutionContextIdentity.from_descriptor(descriptor)
    except ValueError as error:
        raise ValueError(
            "canonical Morris contextDescriptor must contain exactly four string keys"
        ) from error
    if (
        metadata[b"canonicalMorrisDesign"] != design_bytes
        or metadata[b"contextDescriptor"] != context_identity.canonical_bytes
    ):
        raise ValueError("canonical Morris metadata is not canonical")
    definition_keys = {
        "bootstrapResamples",
        "candidateDefinition",
        "confidenceLevel",
        "convergenceCheckpoints",
        "delta",
        "distributions",
        "factors",
        "inverseCdfMap",
        "numericalEngine",
        "p",
        "replicationBaseSeeds",
        "scientificContract",
        "screeningTopK",
        "seedDerivation",
        "selectedTrajectories",
        "trajectories",
    }
    if not isinstance(design, dict) or set(design) != definition_keys:
        raise ValueError("canonical Morris design metadata keys are invalid")

    factors = design["factors"]
    distributions = design["distributions"]
    if not isinstance(factors, list) or not factors or not isinstance(distributions, list):
        raise ValueError("canonical Morris factors or distributions are invalid")
    supports, distribution_by_name, support_types = {}, {}, {}
    for factor in factors:
        if not isinstance(factor, dict) or set(factor) != {"name", "support"}:
            raise ValueError("canonical Morris factor definition is invalid")
        name, support = factor["name"], factor["support"]
        if (
            type(name) is not str
            or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) is None
            or name in supports
            or name in {"designId", "method", "role", "runId", "seed", "contextHash"}
            or not isinstance(support, list)
            or len(support) < 2
        ):
            raise ValueError("canonical Morris factor support is invalid")
        kind = type(support[0])
        if (
            kind not in (int, float, str)
            or any(type(value) is not kind for value in support)
            or len(set(support)) != len(support)
            or kind is int
            and any(not -(2**63) <= value < 2**63 for value in support)
            or kind is float
            and any(not math.isfinite(value) for value in support)
            or kind is str
            and any(not value or "\0" in value for value in support)
        ):
            raise ValueError("canonical Morris supports must contain distinct finite scalars")
        supports[name] = support
        support_types[name] = {int: pa.int64(), float: pa.float64(), str: pa.string()}[
            kind
        ]
    names = tuple(supports)
    if names != tuple(sorted(names)):
        raise ValueError("canonical Morris factors must be in lexicographic order")
    for distribution in distributions:
        if (
            not isinstance(distribution, dict)
            or set(distribution) != {"name", "family", "transform", "provenance"}
            or distribution.get("name") in distribution_by_name
            or distribution.get("family") != "discrete_uniform"
            or distribution.get("transform") != "identity"
            or type(distribution.get("provenance")) is not str
            or not distribution["provenance"]
        ):
            raise ValueError("canonical Morris distribution definition is invalid")
        distribution_by_name[distribution["name"]] = {
            key: distribution[key] for key in ("family", "transform", "provenance")
        }
    if tuple(distribution_by_name) != names:
        raise ValueError("canonical Morris distributions must match sorted factors")

    p = design["p"]
    trajectories = design["trajectories"]
    candidate_definition = design["candidateDefinition"]
    candidate_count = (
        candidate_definition.get("candidateTrajectories")
        if isinstance(candidate_definition, dict)
        else None
    )
    candidate_seed = (
        candidate_definition.get("designSeed")
        if isinstance(candidate_definition, dict)
        else None
    )
    candidate_expected = {
        "designSeed": candidate_seed,
        "factors": [
            {
                "name": name,
                "support": supports[name],
                "distribution": distribution_by_name[name],
            }
            for name in names
        ],
        "levels": p,
        "candidateTrajectories": candidate_count,
    }
    if (
        not isinstance(candidate_definition, dict)
        or set(candidate_definition)
        != {"designSeed", "factors", "levels", "candidateTrajectories"}
        or candidate_definition != candidate_expected
        or not allows(
            experiment_limits,
            {
                "levels": p,
                "trajectories": trajectories,
                "candidate_trajectories": candidate_count,
                "design_seed": candidate_seed,
            },
        )
        or not allows(_check_candidate_count, candidate_count, p, len(names))
    ):
        raise ValueError("canonical Morris candidate definition is invalid")
    _check_distances(candidate_count, trajectories, len(names))
    base_seeds = design["replicationBaseSeeds"]
    checkpoints = design["convergenceCheckpoints"]
    try:
        _check_resamples(design["bootstrapResamples"])
    except SettingError as error:
        raise ValueError(f"canonical Morris {error}") from None
    if (
        not isinstance(base_seeds, list)
        or not base_seeds
        or not all(is_signed_int64(seed) for seed in base_seeds)
        or len(set(base_seeds)) != len(base_seeds)
        or not allows(
            option_limits,
            {
                "bootstrap_resamples": design["bootstrapResamples"],
                "confidence_level": design["confidenceLevel"],
                "convergence_checkpoints": as_tuple(checkpoints),
                "screening_top_k": design["screeningTopK"],
                "trajectories": trajectories,
            },
        )
        or not allows(_check_screening, design["screeningTopK"], len(names))
    ):
        raise ValueError("canonical Morris sealed analysis settings are invalid")
    if (
        options.bootstrap_resamples != design["bootstrapResamples"]
        or options.confidence_level != design["confidenceLevel"]
        or list(options.convergence_checkpoints) != checkpoints
        or options.screening_top_k != design["screeningTopK"]
    ):
        raise ValueError("canonical Morris requested analysis settings do not match the plan")
    validate_canonical_morris_bootstrap_work(
        design["bootstrapResamples"],
        len(names),
        trajectories,
        len(base_seeds),
        checkpoints,
    )
    if (
        design["delta"] != {"numerator": p // 2, "denominator": p - 1}
        or design["inverseCdfMap"]
        != "discrete-uniform-generalized-inverse-v1"
        or design["numericalEngine"]
        != morris_engine_descriptor(
            sample_size=candidate_count,
            sample_seed=candidate_seed,
            levels=p,
            selected_trajectories=trajectories,
        )
        or design["seedDerivation"]
        != {
            "algorithm": "sha256-first-64-bits-signed",
            "domain": "eqasim-sa:canonical-morris-seed:v1",
            "fields": [
                "version",
                "designSeed",
                "baseSeed",
                "trajectoryId",
                "replicationIndex",
            ],
            "version": 1,
        }
    ):
        raise ValueError("canonical Morris algorithm versions or delta are invalid")
    validate_scientific_contract(
        design["scientificContract"], supports, distribution_by_name
    )
    if (
        design["scientificContract"]["software"]["eqasimSaVersion"]
        != descriptor["eqasimSaVersion"]
    ):
        raise ValueError(
            "canonical Morris scientific software version does not match contextDescriptor"
        )
    validate_scientific_stopping(
        "canonical_morris",
        design["scientificContract"]["charter"]["stopping"],
        len(checkpoints),
    )
    stochastic = design["scientificContract"]["charter"]["stochastic"]
    if stochastic["target"] != "conditional_mean":
        raise ValueError("canonical Morris requires sealed conditional_mean stochastic target")
    allocation = stochastic["allocation"]
    pilot = allocation["phase"] == "pilot"
    if not allows(
        replication_limits,
        len(base_seeds),
        pilot=pilot,
        minimum=allocation["minimum_replications"],
        selected=allocation["selected_replications"],
    ):
        raise ValueError(
            "canonical Morris pilot replications are below sealed minimum_replications"
            if pilot
            else "canonical Morris production replications do not equal "
            "selected_replications"
        )
    expected_schema = pa.schema(
        [
            *(
                pa.field(name, pa.string(), False)
                for name in ("designId", "method", "role", "runId")
            ),
            pa.field("seed", pa.int64(), False),
            pa.field("contextHash", pa.string(), False),
            *(pa.field(name, support_types[name], False) for name in names),
        ]
    )
    if plan.column_names != [*FIXED, *names] or not plan.schema.remove_metadata().equals(
        expected_schema
    ):
        raise ValueError("canonical Morris plan schema does not match sealed supports")
    # Before the selection of the trajectories, which may be long.
    if len(plan) != trajectories * (len(names) + 1) * len(base_seeds):
        raise ValueError("canonical Morris plan cardinality is inconsistent")
    return design, context_identity.sha256


def _validate_trajectories(definition: CanonicalMorrisDefinition) -> None:
    """Compare the trajectories with the sealed ones, then check their structure
    without relying on what selected them."""

    design, dimensions = definition.design, len(definition.names)
    if design["selectedTrajectories"] != [
        {"matrix": matrix, "trajectoryId": identity}
        for identity, matrix in definition.selected
    ]:
        raise ValueError("canonical Morris SALib-selected trajectories are invalid")
    levels, half = design["p"], design["p"] // 2
    for _, matrix in definition.selected:
        if any(
            type(value) is not int or not 0 <= value < levels
            for point in matrix
            for value in point
        ):
            raise ValueError("canonical Morris unit matrix is outside its level grid")
        changed_factors = []
        for before, after in zip(matrix, matrix[1:]):
            changed = [
                index
                for index, (left, right) in enumerate(zip(before, after))
                if left != right
            ]
            if len(changed) != 1 or after[changed[0]] - before[changed[0]] not in {-half, half}:
                raise ValueError("canonical Morris unit step must change one coordinate by p/2")
            changed_factors.append(changed[0])
        if sorted(changed_factors) != list(range(dimensions)):
            raise ValueError("canonical Morris trajectory must change every factor once")


def _sealed_positions(definition: CanonicalMorrisDefinition) -> Iterator[Position]:
    """The positions, with the errors of the generator in the words of the reader:
    the mistake is in the sealed plan, not in a design."""

    try:
        yield from _canonical_morris_positions(definition)
    except SeedCollision as error:
        raise ValueError("canonical Morris derived seed collision between blocks") from error
    except UnchangedStep as error:
        raise ValueError(
            "canonical Morris mapped step must change exactly its named factor"
        ) from error


def _validate_rows(
    plan: pa.Table, definition: CanonicalMorrisDefinition, context_hash: str
) -> list[int]:
    """Compare each row with its position; return the place of that position."""

    names = definition.names
    # Place, role, seed and values of each designId that no row has used yet.
    expected = {
        design_id(CANONICAL_MORRIS_DOMAIN, position.preimage): (
            place, position.role, position.seed, position.values
        )
        for place, position in enumerate(_sealed_positions(definition))
    }
    places = []
    config_runs: dict[tuple, str] = {}
    run_configs: dict[str, tuple] = {}
    rows = (row for batch in plan.to_batches(10_000) for row in batch.to_pylist())
    for row in rows:
        position = expected.pop(row["designId"], None)
        if position is None:
            raise ValueError("canonical Morris designId is missing, duplicate or invalid")
        place, role, seed, values = position
        actual, run_id = tuple(row[name] for name in names), row["runId"]
        if (
            row["method"] != "canonical_morris"
            or row["role"] != role
            or row["seed"] != seed
            or row["contextHash"] != context_hash
            or actual != values
            or re.fullmatch(r"[0-9a-f]{32}", run_id or "") is None
        ):
            raise ValueError("canonical Morris sealed row identity or mapped value is invalid")
        configuration = (*actual, seed)
        if (
            config_runs.setdefault(configuration, run_id) != run_id
            or run_configs.setdefault(run_id, configuration) != configuration
        ):
            raise ValueError("canonical Morris runId relation is inconsistent")
        places.append(place)
    if expected:
        raise ValueError("canonical Morris plan rows are incomplete")
    return places


def _canonical_morris_tables(
    opened: _OpenedCanonicalMorris, rows: list[tuple[str, str, float]]
) -> tuple[pa.Table, pa.Table, pa.Table, pa.Table]:
    """Ranking, convergence, rank reversals and noise floor."""

    design, names = opened.definition.design, opened.definition.names
    # As sealed: the bootstrap draws from these bytes.
    design_bytes = opened.plan.schema.metadata[b"canonicalMorrisDesign"]
    matrices = [matrix for _, matrix in opened.definition.selected]
    p, trajectories = design["p"], design["trajectories"]
    half, replications = p // 2, len(design["replicationBaseSeeds"])
    checkpoints, screening_top_k = design["convergenceCheckpoints"], design["screeningTopK"]
    bootstrap_resamples = design["bootstrapResamples"]
    confidence_level = design["confidenceLevel"]
    observations = {}
    for run_id, indicator, value in rows:
        key = run_id, indicator
        if key in observations:
            raise ValueError("multiple indicator values for one canonical Morris runId")
        observations[key] = value
    indicators = tuple(sorted({indicator for _, indicator, _ in rows}))
    primary_indicator = design["scientificContract"]["charter"]["decision"][
        "primary_indicator"
    ]
    if primary_indicator not in indicators:
        raise ValueError("canonical Morris primary indicator is absent from analysis rows")
    ranks = len(names) + 1
    run_ids = opened.plan["runId"].to_pylist()
    noise_groups = {}
    for run_id, place in zip(run_ids, opened.places):
        block, rank = divmod(place, ranks)
        for indicator in indicators:
            try:
                value = observations[run_id, indicator]
            except KeyError as error:
                raise ValueError(
                    f"canonical Morris indicator {indicator!r} is incomplete"
                ) from error
            noise_groups.setdefault(
                (indicator, block // replications, rank), []
            ).append(value)
    noise_rows = []
    for (indicator, trajectory, rank), values in sorted(noise_groups.items()):
        variance = statistics.variance(values) if len(values) > 1 else None
        intrinsic_sd = math.sqrt(variance) if variance is not None else None
        mcse = intrinsic_sd / math.sqrt(len(values)) if intrinsic_sd is not None else None
        noise_rows.append(
            (
                indicator,
                trajectory,
                rank,
                trajectory_role(
                    trajectory,
                    rank,
                    names[changed_factor(matrices[trajectory], rank)] if rank else None,
                ),
                len(values),
                statistics.fmean(values),
                variance,
                intrinsic_sd,
                mcse,
                indicator == primary_indicator,
            )
        )
    noise_schema = pa.schema(
        [
            pa.field("indicator", pa.string(), False),
            pa.field("trajectory", pa.int64(), False),
            pa.field("rank", pa.int64(), False),
            pa.field("role", pa.string(), False),
            pa.field("replications", pa.int64(), False),
            pa.field("mean", pa.float64(), False),
            pa.field("intrinsic_variance", pa.float64()),
            pa.field("intrinsic_sd", pa.float64()),
            pa.field("mcse", pa.float64()),
            pa.field("is_primary_indicator", pa.bool_(), False),
        ]
    )
    noise_table = rows_to_table(noise_rows, noise_schema)
    mean_outputs = {
        indicator: [
            [
                statistics.fmean(noise_groups[indicator, trajectory, rank])
                for rank in range(ranks)
            ]
            for trajectory in range(trajectories)
        ]
        for indicator in indicators
    }
    effects = {
        indicator: {
            factor: [[None] * replications for _ in range(trajectories)]
            for factor in names
        }
        for indicator in indicators
    }
    delta = half / (p - 1)
    ordered_runs = [run_id for _, run_id in sorted(zip(opened.places, run_ids))]
    for place, after in enumerate(ordered_runs):
        block, rank = divmod(place, ranks)
        if rank == 0:
            continue
        before = ordered_runs[place - 1]
        trajectory, replication = divmod(block, replications)
        matrix = matrices[trajectory]
        changed = changed_factor(matrix, rank)
        direction = (matrix[rank][changed] - matrix[rank - 1][changed]) // half
        for indicator in indicators:
            left, right = observations[before, indicator], observations[after, indicator]
            effect = (right - left) / (direction * delta)
            if not math.isfinite(effect):
                raise ValueError("canonical Morris elementary effect is not finite")
            effects[indicator][names[changed]][trajectory][replication] = effect

    ranking_rows, convergence_rows, reversal_rows = [], [], []
    for indicator in indicators:
        for checkpoint in checkpoints:
            estimates, boot_mu_star, boot_ranks, boot_top_k = _canonical_checkpoint_statistics(
                effects[indicator],
                names,
                checkpoint,
                bootstrap_resamples,
                confidence_level,
                screening_top_k,
                design_bytes,
                indicator,
                matrices,
                mean_outputs[indicator],
                p,
            )
            ordered = sorted(names, key=lambda name: (-estimates[name][1], name))
            point_ranks = _average_ranks(
                {factor: estimates[factor][1] for factor in names}
            )
            for factor in ordered:
                mu, mu_star, sigma, seed_std = estimates[factor]
                samples = boot_mu_star[factor]
                alpha = 1 - confidence_level
                ci_low, ci_high = np.quantile(
                    samples, (alpha / 2, 1 - alpha / 2)
                )  # NumPy's default linear percentile convention.
                rank_low = float(
                    np.quantile(boot_ranks[factor], alpha / 2, method="lower")
                )
                rank_high = float(
                    np.quantile(
                        boot_ranks[factor], 1 - alpha / 2, method="higher"
                    )
                )
                top_probability = statistics.fmean(boot_top_k[factor])
                values = (
                    indicator,
                    factor,
                    point_ranks[factor],
                    rank_low,
                    rank_high,
                    top_probability,
                    checkpoint,
                    replications,
                    checkpoint * replications,
                    delta,
                    mu,
                    mu_star,
                    float(ci_low),
                    float(ci_high),
                    sigma,
                    seed_std,
                    bootstrap_resamples,
                    confidence_level,
                )
                convergence_rows.append(values)
                if checkpoint == trajectories:
                    sigma_over_mu_star = (
                        None
                        if sigma is None or mu_star == 0
                        else sigma / mu_star
                    )
                    ranking_rows.append((*values, sigma_over_mu_star))
            for left_index, factor_a in enumerate(ordered):
                for factor_b in ordered[left_index + 1 :]:
                    point_tie = estimates[factor_a][1] == estimates[factor_b][1]
                    point_order = 0 if point_tie else 1
                    reversal_probability = (
                        None
                        if point_tie
                        else statistics.fmean(
                            left < right
                            for left, right in zip(
                                boot_mu_star[factor_a], boot_mu_star[factor_b]
                            )
                        )
                    )
                    tie_probability = statistics.fmean(
                        left == right
                        for left, right in zip(
                            boot_mu_star[factor_a], boot_mu_star[factor_b]
                        )
                    )
                    reversal_rows.append(
                        (
                            indicator,
                            checkpoint,
                            factor_a,
                            factor_b,
                            point_order,
                            reversal_probability,
                            tie_probability,
                            bootstrap_resamples,
                        )
                    )
    convergence_schema = _canonical_effect_schema("checkpoint_trajectories")
    ranking_schema = _canonical_effect_schema("trajectories", ratio=True)
    reversal_schema = pa.schema(
        [
            pa.field("indicator", pa.string(), False),
            pa.field("checkpoint_trajectories", pa.int64(), False),
            pa.field("factor_a", pa.string(), False),
            pa.field("factor_b", pa.string(), False),
            pa.field("point_order", pa.int64(), False),
            pa.field("reversal_probability", pa.float64()),
            pa.field("tie_probability", pa.float64(), False),
            pa.field("bootstrap_resamples", pa.int64(), False),
        ]
    )
    return (
        rows_to_table(ranking_rows, ranking_schema),
        rows_to_table(convergence_rows, convergence_schema),
        rows_to_table(reversal_rows, reversal_schema),
        noise_table,
    )


def _replication_allocation(design: dict, noise_floor: pa.Table) -> dict:
    stochastic = design["scientificContract"]["charter"]["stochastic"]
    allocation = stochastic["allocation"]
    if stochastic["target"] != "conditional_mean" or allocation["phase"] != "pilot":
        raise ValueError("replication allocation requires a canonical Morris pilot")
    primary_indicator = design["scientificContract"]["charter"]["decision"][
        "primary_indicator"
    ]
    variances = np.asarray(
        [
            row["intrinsic_variance"]
            for row in noise_floor.to_pylist()
            if row["indicator"] == primary_indicator
        ],
        dtype=np.float64,
    )
    if not len(variances) or not np.all(np.isfinite(variances)):
        raise ValueError("primary-indicator noise-floor variances are incomplete")
    quantile_value = float(np.quantile(variances, allocation["variance_quantile"]))
    ratio = Decimal(str(quantile_value)) / Decimal(str(allocation["target_mcse"])) ** 2
    raw_required = max(allocation["minimum_replications"], math.ceil(ratio))
    selected = min(raw_required, allocation["maximum_replications"])
    positions = design["trajectories"] * (len(design["factors"]) + 1) * selected
    budget = design["scientificContract"]["charter"]["budget"]
    available = int(
        Decimal(budget["maximum_runs"])
        * (Decimal(1) - Decimal(str(budget["reserve_fraction"])))
    )
    status = (
        "infeasible"
        if positions > available
        else "capped"
        if raw_required > allocation["maximum_replications"]
        else "recommended"
    )
    current = len(design["replicationBaseSeeds"])
    return {
        "version": 1,
        "status": status,
        "primaryIndicator": primary_indicator,
        "varianceQuantile": allocation["variance_quantile"],
        "varianceQuantileValue": quantile_value,
        "targetMcse": allocation["target_mcse"],
        "rawRequiredReplications": raw_required,
        "selectedReplications": selected,
        "currentReplications": current,
        "maximumReplications": allocation["maximum_replications"],
        "estimatedProductionPositions": positions,
        "availableRuns": available,
        "withinTarget": current >= raw_required,
        "seedPolicy": "canonical-morris-derived-crn-v1",
    }


def _canonical_checkpoint_statistics(
    effects: dict[str, list[list[float]]],
    names: tuple[str, ...],
    checkpoint: int,
    bootstrap_resamples: int,
    confidence_level: float,
    screening_top_k: int,
    design_bytes: bytes,
    indicator: str,
    unit_matrices: list[list[list[int]]],
    point_outputs: list[list[float]],
    levels: int,
) -> tuple[dict, dict, dict, dict]:
    from eqasim_sa.core.sensitivity import morris_statistics

    del confidence_level
    unit_inputs = (
        np.asarray(unit_matrices[:checkpoint], dtype=np.float64).reshape(
            -1, len(names)
        )
        / (levels - 1)
    )
    outputs = np.asarray(point_outputs[:checkpoint], dtype=np.float64).reshape(-1)
    point_statistics = morris_statistics(
        names,
        unit_inputs,
        outputs,
        levels=levels,
    )
    trajectory_means, estimates = {}, {}
    for factor in names:
        values = [list(row) for row in effects[factor][:checkpoint]]
        if any(any(value is None for value in row) for row in values):
            raise ValueError("canonical Morris elementary effects are incomplete")
        means = [statistics.fmean(row) for row in values]
        trajectory_means[factor] = means
        mu, mu_star, sigma = point_statistics[factor]
        seed_std = None
        if len(values[0]) > 1:
            seed_std = math.sqrt(
                statistics.fmean(statistics.variance(row) for row in values)
            )
        estimates[factor] = (mu, mu_star, sigma, seed_std)
    seed = int.from_bytes(
        hashlib.sha256(
            CANONICAL_MORRIS_BOOTSTRAP_DOMAIN
            + design_bytes
            + b"\0"
            + indicator.encode("utf-8")
            + b"\0"
            + str(checkpoint).encode("ascii")
        ).digest()[:16],
        "big",
    )
    rng = np.random.default_rng(seed)
    boot_mu_star = {factor: [] for factor in names}
    boot_ranks = {factor: [] for factor in names}
    boot_top_k = {factor: [] for factor in names}
    for _ in range(bootstrap_resamples):
        selected = rng.integers(0, checkpoint, size=checkpoint)
        current = {
            factor: statistics.fmean(
                abs(trajectory_means[factor][int(index)]) for index in selected
            )
            for factor in names
        }
        ranks = _average_ranks(current)
        top_k = _top_k_weights(current, screening_top_k)
        for factor in names:
            boot_mu_star[factor].append(current[factor])
            boot_ranks[factor].append(ranks[factor])
            boot_top_k[factor].append(top_k[factor])
    return estimates, boot_mu_star, boot_ranks, boot_top_k


def _average_ranks(values: dict[str, float]) -> dict[str, float]:
    return {
        factor: 1.0
        + sum(other > value for other in values.values())
        + (sum(other == value for other in values.values()) - 1) / 2
        for factor, value in values.items()
    }


def _top_k_weights(values: dict[str, float], top_k: int) -> dict[str, float]:
    weights = {factor: 0.0 for factor in values}
    remaining = top_k
    for value in sorted(set(values.values()), reverse=True):
        group = [factor for factor, current in values.items() if current == value]
        if remaining >= len(group):
            weight = 1.0
        elif remaining > 0:
            weight = remaining / len(group)
        else:
            weight = 0.0
        for factor in group:
            weights[factor] = weight
        remaining = max(0, remaining - len(group))
    return weights


def _canonical_effect_schema(
    trajectory_name: str, *, ratio: bool = False
) -> pa.Schema:
    ratio_fields = [pa.field("sigma_over_mu_star", pa.float64())] if ratio else []
    return pa.schema(
        [
            pa.field("indicator", pa.string(), False),
            pa.field("factor", pa.string(), False),
            pa.field("rank", pa.float64(), False),
            pa.field("rank_ci_low", pa.float64(), False),
            pa.field("rank_ci_high", pa.float64(), False),
            pa.field("top_k_probability", pa.float64(), False),
            pa.field(trajectory_name, pa.int64(), False),
            pa.field("replications", pa.int64(), False),
            pa.field("elementary_effects", pa.int64(), False),
            pa.field("delta", pa.float64(), False),
            pa.field("mu", pa.float64(), False),
            pa.field("mu_star", pa.float64(), False),
            pa.field("mu_star_ci_low", pa.float64(), False),
            pa.field("mu_star_ci_high", pa.float64(), False),
            pa.field("sigma", pa.float64()),
            pa.field("seed_std", pa.float64()),
            pa.field("bootstrap_resamples", pa.int64(), False),
            pa.field("confidence_level", pa.float64(), False),
            *ratio_fields,
        ]
    )
