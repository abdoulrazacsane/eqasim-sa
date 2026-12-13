"""The discrete OAT method: adjacent levels, one factor at a time."""

import json
import math
import re
import statistics
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, replace
from itertools import batched, pairwise

import pyarrow as pa

from eqasim_sa.core.context_identity import ExecutionContextIdentity
from eqasim_sa.core.indicators import validate_outputs_declaration
from eqasim_sa.core.methods.common import (
    _json,
    allows,
    check_options_type,
    check_signed_design_seed,
    check_trajectory_cost,
    check_trajectory_factors,
    design_id,
)
from eqasim_sa.core.methods.design import DiscreteOATDesign
from eqasim_sa.core.methods.discrete_oat_plan import (
    DISCRETE_OAT_DOMAIN,
    DiscreteOATDefinition,
    _discrete_oat_positions,
    discrete_oat_candidates,
    validate_discrete_oat_values,
)
from eqasim_sa.core.methods.method import (
    Cost,
    MethodTables,
    Position,
    Sealed,
    SettingError,
)
from eqasim_sa.core.methods.structured import FIXED
from eqasim_sa.utils.arrow import rows_to_table

TRAJECTORY_ROLE = re.compile(
    r"^trajectory:(0|[1-9][0-9]*):rank:(0|[1-9][0-9]*):(start|factor:([A-Za-z_][A-Za-z0-9_]*))$"
)


@dataclass(frozen=True)
class DiscreteOATOptions:
    """The elementary effects have no analysis setting."""


def experiment_limits(values: Mapping[str, object]) -> None:
    """The limits of ``trajectories`` and ``design_seed``."""

    trajectories = values["trajectories"]
    if type(trajectories) is not int or trajectories <= 0:
        raise SettingError("trajectories", "must be a strictly positive integer")
    check_signed_design_seed(values["design_seed"])


def option_limits(values: Mapping[str, object]) -> None:
    """The elementary effects have no analysis setting."""


def design_limits(trajectories: int, levels: Collection[list]) -> None:
    """The limit that the levels of the factors set on ``trajectories``."""

    check_trajectory_factors(len(levels))
    candidates = discrete_oat_candidates(levels)
    if trajectories > candidates:
        raise SettingError(
            "trajectories", f"exceeds discrete OAT candidate count {candidates}"
        )


@dataclass(frozen=True)
class _OpenedDiscreteOAT:
    plan: pa.Table
    definition: DiscreteOATDefinition
    scientific_contract: None = None
    numerical_engine: None = None
    pilot: bool = False

    def tables(self, observations: list[tuple[str, str, float]]) -> MethodTables:
        effects = _effects(self.plan, self.definition, observations)
        return MethodTables({"sensitivity": effects})


class DiscreteOAT:
    """The ``discrete_oat`` method."""

    name = "discrete_oat"
    label = "discrete OAT"
    request_subject = "discrete_oat"
    domain = DISCRETE_OAT_DOMAIN
    seed_role: str | None = "replication"
    scientific = False
    requires_complete = True
    requires_indicator = True
    distinct_levels = True
    distinct_runs = False
    warns_capacity = False
    accepts_reordered_rows = False
    formula = "T(D+1)R"

    def validate_options(self, options: object) -> None:
        check_options_type(self, options, DiscreteOATOptions)
        option_limits(vars(options))

    def check_factors(self, design: DiscreteOATDesign) -> None:
        if design.structured_factors:
            raise ValueError("discrete_oat does not support structured factors")
        for name in sorted(design.factors):
            values = design.factors[name]
            # The common checks refuse anything but a non-empty list.
            if isinstance(values, list) and values:
                validate_discrete_oat_values(name, values)

    def check_settings(self, design: DiscreteOATDesign) -> None:
        experiment_limits(vars(design))

    def validate(self, design: DiscreteOATDesign) -> tuple[str, ...]:
        design_limits(design.trajectories, design.factors.values())
        return tuple(sorted(design.factors))

    def cost(self, design: DiscreteOATDesign) -> Cost:
        inputs = {
            "D": len(design.factors), "T": design.trajectories, "R": len(design.seeds)
        }
        return Cost(inputs, inputs["T"] * (inputs["D"] + 1) * inputs["R"])

    def check_cost(self, cost: Cost) -> None:
        check_trajectory_cost(cost)

    def seal(self, design: DiscreteOATDesign, names: tuple[str, ...]) -> Sealed:
        definition = _definition(design, names)
        return Sealed(
            b"1",
            {
                b"discreteOatDesignVersion": b"1",
                b"discreteOatDesign": _json(definition.sealed),
            },
            definition,
        )

    def positions(self, definition: DiscreteOATDefinition) -> Iterator[Position]:
        return _discrete_oat_positions(definition)

    def open(self, plan: pa.Table, options: object) -> _OpenedDiscreteOAT:
        """Validate the metadata, then compare each row with its position.

        The rows may be in any order. The plan does not seal the order of its
        seeds: the ``designId`` of their rows tells it.
        """

        definition, context_hash = _sealed_definition(plan)
        seeds = _validate_rows(plan, definition, context_hash)
        return _OpenedDiscreteOAT(plan, replace(definition, seeds=seeds))


def _definition(
    design: DiscreteOATDesign, names: tuple[str, ...]
) -> DiscreteOATDefinition:
    return DiscreteOATDefinition(
        design.design_seed,
        design.trajectories,
        names,
        tuple(design.factors[name] for name in names),
        design.seeds,
    )


def _sealed_definition(plan: pa.Table) -> tuple[DiscreteOATDefinition, str]:
    """Validate the metadata and the columns; return the definition, without its
    seeds, and the context hash."""

    from eqasim_sa.core.run import validate_model_document

    design_version_key = b"discreteOatDesignVersion"
    design_key = b"discreteOatDesign"
    metadata = plan.schema.metadata or {}
    expected_metadata = {
        b"planSchemaVersion",
        b"canonicalizationVersion",
        b"contextDescriptor",
        b"outputsDeclaration",
        b"modelDocument",
        design_version_key,
        design_key,
    }
    if set(metadata) != expected_metadata or any(
        metadata.get(name) != b"1"
        for name in (
            b"planSchemaVersion",
            b"canonicalizationVersion",
            design_version_key,
        )
    ):
        raise ValueError("Discrete OAT plan metadata is missing or unsupported")
    try:
        design = json.loads(metadata[design_key])
        context_identity = ExecutionContextIdentity.from_canonical_bytes(
            metadata[b"contextDescriptor"]
        )
    except Exception as error:
        raise ValueError("Discrete OAT metadata is invalid") from error
    validate_outputs_declaration(metadata[b"outputsDeclaration"])
    validate_model_document(metadata[b"modelDocument"])
    if set(design) != {"designSeed", "trajectories", "factors"}:
        raise ValueError("Discrete OAT design metadata keys are invalid")
    if metadata[design_key] != _json(design):
        raise ValueError("Discrete OAT design metadata is not canonical")
    if not allows(check_signed_design_seed, design["designSeed"]):
        raise ValueError("Discrete OAT designSeed metadata is invalid")
    factors = design["factors"]
    if not isinstance(factors, list) or not factors:
        raise ValueError("Discrete OAT factor domains are invalid")
    declared_names = tuple(
        factor.get("name") for factor in factors if isinstance(factor, dict)
    )
    if any(type(name) is not str for name in declared_names) or declared_names != tuple(
        sorted(declared_names)
    ):
        raise ValueError("Discrete OAT factors must be in lexicographic order")
    domains: dict[str, list] = {}
    for factor in factors:
        if not isinstance(factor, dict) or set(factor) != {"name", "values"}:
            raise ValueError("Discrete OAT factor domain is invalid")
        name, values = factor["name"], factor["values"]
        if (
            name in domains
            or name not in plan.column_names
            or not isinstance(values, list)
        ):
            raise ValueError("Discrete OAT factor domain is inconsistent with plan")
        try:
            validate_discrete_oat_values(name, values)
        except (TypeError, ValueError) as error:
            raise ValueError(f"Discrete OAT factor domain is invalid: {error}") from error
        expected_type = pa.int64() if type(values[0]) is int else pa.float64()
        field = plan.schema.field(name)
        if field.nullable or field.type != expected_type:
            raise ValueError("Discrete OAT plan factor schema does not match sealed domain")
        domains[name] = values
    if set(plan.column_names) - set(FIXED) != set(domains):
        raise ValueError("Discrete OAT plan columns do not match sealed domains")
    fixed_types = [pa.string()] * 4 + [pa.int64(), pa.string()]
    if any(
        plan.schema.field(name).nullable or plan.schema.field(name).type != kind
        for name, kind in zip(FIXED, fixed_types)
    ):
        raise ValueError("Discrete OAT fixed plan schema is invalid")
    trajectories = design["trajectories"]
    if not allows(
        experiment_limits,
        {"trajectories": trajectories, "design_seed": design["designSeed"]},
    ):
        raise ValueError("Discrete OAT trajectories metadata is invalid")
    definition = DiscreteOATDefinition(
        design["designSeed"], trajectories, tuple(domains), tuple(domains.values()), ()
    )
    if not allows(design_limits, trajectories, definition.levels):
        raise ValueError("Discrete OAT trajectories exceed candidate count")
    return definition, context_identity.sha256


def _validate_rows(
    plan: pa.Table, definition: DiscreteOATDefinition, context_hash: str
) -> tuple[int, ...]:
    """Compare each row with its position; return the seeds in their order."""

    names = definition.names
    replications = len(set(plan["seed"].to_pylist()))
    if len(plan) != definition.trajectories * (len(names) + 1) * replications:
        raise ValueError("Discrete OAT plan cardinality is inconsistent")
    # The order of the seeds is not known yet: number them instead.
    numbered = replace(definition, seeds=tuple(range(replications)))
    expected_values: dict[str, tuple] = {}
    # Role and seed number of each designId; ``None`` once a row has used it.
    expected_ids: dict[str, tuple[str, int] | None] = {}
    for position in _discrete_oat_positions(numbered):
        expected_values[position.role] = position.values
        identifier = design_id(DISCRETE_OAT_DOMAIN, position.preimage)
        expected_ids[identifier] = position.role, position.seed
    trajectories: dict[tuple, list] = {}
    numbers: dict[int, int] = {}
    config_runs: dict[tuple, str] = {}
    run_configs: dict[str, tuple] = {}
    rows = (row for batch in plan.to_batches(10_000) for row in batch.to_pylist())
    for row in rows:
        if row["contextHash"] != context_hash:
            raise ValueError("Discrete OAT contextHash is invalid or inconsistent")
        identifier, role, seed, run_id = (
            row["designId"], row["role"], row["seed"], row["runId"]
        )
        expected = expected_ids.get(identifier, (None, 0))
        if re.fullmatch(r"[0-9a-f]{32}", identifier or "") is None or expected is None:
            raise ValueError("Discrete OAT designId must be unique lowercase hexadecimal")
        match = TRAJECTORY_ROLE.fullmatch(role)
        if match is None:
            raise ValueError(f"invalid discrete OAT role: {role!r}")
        trajectory, rank, factor = int(match[1]), int(match[2]), match[4]
        if trajectory >= definition.trajectories or (rank == 0) != (factor is None):
            raise ValueError(f"invalid discrete OAT rank or role: {role!r}")
        values = tuple(row[name] for name in names)
        if role not in expected_values or values != expected_values[role]:
            raise ValueError("Discrete OAT plan value does not match its sealed trajectory")
        expected_role, number = expected
        if expected_role != role or numbers.setdefault(seed, number) != number:
            raise ValueError("Discrete OAT designId does not match role and replication")
        expected_ids[identifier] = None
        if row["method"] != "discrete_oat":
            raise ValueError("Discrete OAT method identity is invalid")
        configuration = (*values, seed)
        if (
            re.fullmatch(r"[0-9a-f]{32}", run_id or "") is None
            or config_runs.setdefault(configuration, run_id) != run_id
            or run_configs.setdefault(run_id, configuration) != configuration
        ):
            raise ValueError("Discrete OAT runId relation is inconsistent")
        trajectories.setdefault((trajectory, seed), []).append((rank, factor, values))
    _validate_trajectories(definition, trajectories, replications)
    return tuple(sorted(numbers, key=numbers.__getitem__))


def _validate_trajectories(
    definition: DiscreteOATDefinition,
    trajectories: dict[tuple, list],
    replications: int,
) -> None:
    """Check the one-at-a-time structure itself, without drawing it again."""

    names = definition.names
    signatures: dict[int, tuple] = {}
    for (trajectory, _seed), points in trajectories.items():
        points.sort(key=lambda point: point[0])
        if [point[0] for point in points] != list(range(len(names) + 1)):
            raise ValueError("Discrete OAT trajectory has missing or duplicate ranks")
        order = tuple(point[1] for point in points[1:])
        if len(set(order)) != len(names) or set(order) != set(names):
            raise ValueError("Discrete OAT trajectory must change each factor exactly once")
        signature = order, tuple(point[2] for point in points)
        if signatures.setdefault(trajectory, signature) != signature:
            raise ValueError("Discrete OAT trajectory differs between replications")
        for (_, _, before), (_, factor, after) in pairwise(points):
            changed = [
                index for index in range(len(names)) if before[index] != after[index]
            ]
            if [names[index] for index in changed] != [factor]:
                raise ValueError(
                    "Discrete OAT transition does not change exactly its named factor"
                )
            (index,) = changed
            levels = definition.levels[index]
            if abs(levels.index(before[index]) - levels.index(after[index])) != 1:
                raise ValueError(
                    "Discrete OAT transition is not between adjacent domain levels"
                )
    if (
        len(trajectories) != definition.trajectories * replications
        or set(signatures) != set(range(definition.trajectories))
        or len(set(signatures.values())) != definition.trajectories
    ):
        raise ValueError("Discrete OAT trajectory candidate signatures must be unique")


def _effects(
    plan: pa.Table,
    definition: DiscreteOATDefinition,
    rows: list[tuple[str, str, float]],
) -> pa.Table:
    """Elementary effects of a validated plan, ranked by ``mu_star``."""

    observations: dict[tuple[str, str], float] = {}
    for run_id, indicator, value in rows:
        key = run_id, indicator
        if key in observations:
            raise ValueError(
                f"multiple indicator values for runId {run_id}, indicator {indicator}"
            )
        observations[key] = value
    indicators = tuple(sorted({indicator for _, indicator, _ in rows}))
    run_ids = plan["runId"].to_pylist()
    for run_id in run_ids:
        for indicator in indicators:
            if (run_id, indicator) not in observations:
                raise ValueError(f"runId {run_id} has no indicator {indicator}")
    runs = dict(zip(zip(plan["role"].to_pylist(), plan["seed"].to_pylist()), run_ids))
    names, levels = definition.names, definition.levels
    trajectories, replications = definition.trajectories, len(definition.seeds)
    # For each indicator and factor: trajectory after trajectory, seed after seed.
    effects: dict[tuple[str, str], list[float]] = {
        (indicator, name): [] for indicator in indicators for name in names
    }
    for points in batched(_discrete_oat_positions(definition), len(names) + 1):
        for before, after in pairwise(points):
            (index,) = (
                index
                for index, (left, right) in enumerate(zip(before.values, after.values))
                if left != right
            )
            domain = levels[index]
            delta = (after.values[index] - before.values[index]) / (domain[-1] - domain[0])  # type: ignore[operator]
            first, last = runs[before.role, before.seed], runs[after.role, after.seed]
            for indicator in indicators:
                effect = (
                    observations[last, indicator] - observations[first, indicator]
                ) / delta
                if not math.isfinite(effect):
                    raise ValueError("Discrete OAT elementary effect is not finite")
                effects[indicator, names[index]].append(effect)
    result = []
    for indicator in indicators:
        statistics_by_factor = []
        for factor in names:
            values = effects[indicator, factor]
            mu, mu_star = statistics.fmean(values), statistics.fmean(map(abs, values))
            sigma = statistics.stdev(values) if len(values) > 1 else None
            seed_std = None
            if replications > 1:
                variances = map(statistics.variance, batched(values, replications))
                seed_std = math.sqrt(statistics.fmean(variances))
            if not all(
                math.isfinite(value)
                for value in (mu, mu_star, sigma, seed_std)
                if value is not None
            ):
                raise ValueError("Discrete OAT aggregate is not finite")
            statistics_by_factor.append((factor, mu, mu_star, sigma, seed_std))
        statistics_by_factor.sort(key=lambda item: (-item[2], item[0]))
        for rank, (factor, *moments) in enumerate(statistics_by_factor, 1):
            result.append(
                (
                    indicator,
                    factor,
                    rank,
                    trajectories,
                    replications,
                    trajectories * replications,
                    *moments,
                )
            )
    schema = pa.schema(
        [
            pa.field("indicator", pa.string(), False),
            pa.field("factor", pa.string(), False),
            pa.field("rank", pa.int64(), False),
            pa.field("trajectories", pa.int64(), False),
            pa.field("replications", pa.int64(), False),
            pa.field("n", pa.int64(), False),
            pa.field("mu", pa.float64(), False),
            pa.field("mu_star", pa.float64(), False),
            pa.field("sigma", pa.float64()),
            pa.field("seed_std", pa.float64()),
        ]
    )
    return rows_to_table(result, schema)
