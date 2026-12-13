"""The ``multiscramble_sobol`` method: Sobol indices from independent scrambles."""

import bisect
import json
import math
import re
import statistics
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

import numpy as np
import pyarrow as pa

from eqasim_sa.core.charter import validate_scientific_stopping
from eqasim_sa.core.context_identity import ExecutionContextIdentity
from eqasim_sa.core.indicators import validate_outputs_declaration
from eqasim_sa.core.methods.common import (
    MAX_SOBOL_FACTORS,
    _json,
    allows,
    as_tuple,
    check_confidence_level,
    check_options_type,
    design_id,
    is_sobol_sample_size,
    validate_scientific_software_binding,
)
from eqasim_sa.core.methods.design import MultiScrambleSobolDesign
from eqasim_sa.core.methods.method import (
    Cost,
    MethodTables,
    Position,
    Sealed,
    SettingError,
)
from eqasim_sa.core.methods.multiscramble_sobol_plan import (
    MAX_MULTISCRAMBLE_DESIGN_POSITIONS,
    MAX_MULTISCRAMBLE_TABLE_CELLS,
    MULTISCRAMBLE_SOBOL_DOMAIN,
    DuplicateRoles,
    MultiScrambleSobolDefinition,
    _multiscramble_definition,
    _multiscramble_sobol_positions,
    validate_multiscramble_scientific_contract,
)
from eqasim_sa.core.methods.structured import (
    FIXED,
    plan_schema_version,
    validate_structured_factor_supports,
    validate_structured_plan_metadata,
)


@dataclass(frozen=True)
class MultiScrambleSobolOptions:
    """The level of the intervals between scrambles. The plan seals it."""

    confidence_level: float


def experiment_limits(values: Mapping[str, object]) -> None:
    """The limits of ``base_sample_sizes`` and ``scramble_seeds``, two tuples."""

    sizes, scrambles = values["base_sample_sizes"], values["scramble_seeds"]
    if (
        not isinstance(sizes, tuple)
        or not sizes
        or not all(is_sobol_sample_size(value) for value in sizes)
        or tuple(sorted(set(sizes))) != sizes
        or any(right != 2 * left for left, right in zip(sizes, sizes[1:]))
    ):
        raise SettingError(
            "base_sample_sizes", "must be sorted powers of two at least 2, each doubling"
        )
    if (
        not isinstance(scrambles, tuple)
        or len(scrambles) < 4
        or any(type(seed) is not int or not 0 <= seed < 2**64 for seed in scrambles)
        or len(set(scrambles)) != len(scrambles)
    ):
        raise SettingError(
            "scramble_seeds", "must contain at least four unique uint64 integers"
        )


def option_limits(values: Mapping[str, object]) -> None:
    """The limits of ``MultiScrambleSobolOptions``."""

    check_confidence_level(values["confidence_level"])


def design_limits(
    base_sample_sizes: tuple[int, ...], scrambles: int, dimensions: int
) -> None:
    """The limits of the size of the design. ``dimensions`` includes the seed."""

    check_dimensions(dimensions)
    positions = scrambles * base_sample_sizes[-1] * (2 * dimensions + 2)
    check_positions(positions)
    check_cells(positions, dimensions)


def check_dimensions(dimensions: int) -> None:
    """The limits of the number of factors, the seed included."""

    if not 2 <= dimensions <= MAX_SOBOL_FACTORS:
        raise ValueError(
            f"multi-scramble Sobol requires 2 to {MAX_SOBOL_FACTORS} factors "
            "including seed"
        )


def check_positions(positions: int) -> None:
    """The caps on the rows of the plan."""

    if positions > 2**63 - 1:
        raise ValueError("multi-scramble Sobol S*N*(2D+2) must fit in signed int64")
    if positions > MAX_MULTISCRAMBLE_DESIGN_POSITIONS:
        raise ValueError(
            "multi-scramble Sobol allocation exceeds the safe cap of "
            f"{MAX_MULTISCRAMBLE_DESIGN_POSITIONS} design positions"
        )


def check_cells(positions: int, dimensions: int) -> None:
    """The cap on the rows times the columns of the plan."""

    if positions * (dimensions + 5) > MAX_MULTISCRAMBLE_TABLE_CELLS:
        raise ValueError(
            "multi-scramble Sobol allocation exceeds the safe cap of "
            f"{MAX_MULTISCRAMBLE_TABLE_CELLS} table cells"
        )


@dataclass(frozen=True)
class _OpenedMultiScrambleSobol:
    plan: pa.Table
    definition: MultiScrambleSobolDefinition
    pilot: bool = False

    @property
    def scientific_contract(self) -> dict:
        return self.definition.design["scientificContract"]

    @property
    def numerical_engine(self) -> dict:
        return self.definition.design["numericalEngine"]

    def tables(self, observations: list[tuple[str, str, float]]) -> MethodTables:
        from eqasim_sa.core.methods import levels

        indices, by_scramble, convergence, diagnostics = _multiscramble_sobol_tables(
            self, observations
        )
        outputs: dict[str, pa.Table | bytes] = {
            "sensitivity": indices,
            "byScramble": by_scramble,
            "convergence": convergence,
            "diagnostics": diagnostics,
        }
        # Without bootstrap: the uncertainty comes from the scrambles.
        outputs["levelSummary"], outputs["varianceShare"] = levels.level_tables(
            self.plan, observations, "multiscramble_sobol"
        )
        return MethodTables(outputs, indices, convergence)


class MultiScrambleSobol:
    """The ``multiscramble_sobol`` method. The seed is always one of its factors."""

    name = "multiscramble_sobol"
    label = "multiscramble_sobol"
    request_subject = "Sobol"
    domain = MULTISCRAMBLE_SOBOL_DOMAIN
    seed_role: str | None = "factor"
    scientific = True
    requires_complete = True
    requires_indicator = True
    distinct_levels = True
    distinct_runs = False
    warns_capacity = True
    accepts_reordered_rows = True
    formula = "S*N(2D+2)"

    def validate_options(self, options) -> None:  # type: ignore[no-untyped-def]
        check_options_type(self, options, MultiScrambleSobolOptions)
        option_limits(vars(options))

    def check_factors(self, design: MultiScrambleSobolDesign) -> None:
        if "seed" in design.factors:
            raise ValueError(
                "MultiScrambleSobolDesign factors must not contain the special factor seed"
            )

    def check_settings(self, design: MultiScrambleSobolDesign) -> None:
        experiment_limits(vars(design))
        design_limits(
            design.base_sample_sizes, len(design.scramble_seeds), len(design.factors) + 1
        )

    def validate(self, design: MultiScrambleSobolDesign) -> tuple[str, ...]:
        names = tuple(sorted((*design.factors, "seed")))
        if set(design.distributions) != set(names):
            raise ValueError("distributions must exactly match multi-scramble Sobol factors")
        for name in names:
            distribution = design.distributions[name]
            if (
                not isinstance(distribution, dict)
                or set(distribution) != {"family", "transform", "provenance"}
                or distribution["family"] != "discrete_uniform"
                or distribution["transform"] != "identity"
                or not isinstance(distribution["provenance"], str)
                or not distribution["provenance"]
            ):
                raise ValueError(f"distribution for factor {name!r} is invalid")
        option_limits(vars(design))
        validate_multiscramble_scientific_contract(
            design.scientific_contract,
            {**design.factors, "seed": list(design.seeds)},
            design.distributions,
        )
        validate_scientific_software_binding(
            design.scientific_contract, design.context_descriptor
        )
        validate_scientific_stopping(
            "multiscramble_sobol",
            design.scientific_contract["charter"]["stopping"],
            len(design.base_sample_sizes),
        )
        return names

    def cost(self, design: MultiScrambleSobolDesign) -> Cost:
        inputs = {
            "D": len(design.factors) + 1,
            "N": design.base_sample_sizes[-1],
            "S": len(design.scramble_seeds),
        }
        return Cost(inputs, inputs["S"] * inputs["N"] * (2 * inputs["D"] + 2))

    def check_cost(self, cost: Cost) -> None:
        inputs = cost.inputs
        if (
            not isinstance(inputs, dict)
            or set(inputs) != {"D", "N", "S"}
            or any(type(value) is not int or value <= 0 for value in inputs.values())
        ):
            raise ValueError("multi-scramble Sobol formula inputs D, N and S must be positive integers")
        if cost.positions != inputs["S"] * inputs["N"] * (2 * inputs["D"] + 2):
            raise ValueError("multi-scramble Sobol designPositions must equal S*N*(2*D+2)")

    def seal(self, design: MultiScrambleSobolDesign, names: tuple[str, ...]) -> Sealed:
        sealed = _multiscramble_definition(design, names)
        return Sealed(
            b"2",
            {
                b"multiScrambleSobolDesignVersion": b"3",
                b"multiScrambleSobolDesign": _json(sealed),
            },
            MultiScrambleSobolDefinition(sealed),
        )

    def positions(self, definition: MultiScrambleSobolDefinition) -> Iterator[Position]:
        return _multiscramble_sobol_positions(definition)

    def open(self, plan: pa.Table, options) -> _OpenedMultiScrambleSobol:  # type: ignore[no-untyped-def]
        """Validate the metadata, then compare each row with its position.

        The rows may be in any order: their roles identify them.
        """

        definition, context_hash = _sealed_definition(plan, options.confidence_level)
        _validate_rows(plan, definition, context_hash)
        return _OpenedMultiScrambleSobol(plan, definition)


def _objective_average_ranks(
    values: dict[str, float], *, descending: bool
) -> dict[str, float]:
    ordered = sorted(
        values,
        key=lambda name: (
            (-values[name]) if descending else values[name],
            name,
        ),
    )
    result, index = {}, 0
    while index < len(ordered):
        end = index + 1
        while end < len(ordered) and values[ordered[end]] == values[ordered[index]]:
            end += 1
        rank = ((index + 1) + end) / 2
        result.update((name, rank) for name in ordered[index:end])
        index = end
    return result


def _finite_population_variance(values: np.ndarray, indicator: str) -> float:
    minimum, maximum = float(np.min(values)), float(np.max(values))
    if minimum == maximum:
        return 0.0
    center = minimum / 2 + maximum / 2
    scale = max(abs(minimum - center), abs(maximum - center))
    normalized = (values - center) / scale
    normalized_mean = float(np.mean(normalized))
    variance = float(np.mean((normalized - normalized_mean) ** 2))
    log_result = math.log(variance) + 2 * math.log(scale)
    if log_result > math.log(np.finfo(np.float64).max):
        raise ValueError(
            f"Sobol indicator {indicator!r} output variance exceeds float64 range"
        )
    if log_result < math.log(np.nextafter(0.0, 1.0)):
        raise ValueError(
            f"Sobol indicator {indicator!r} output variance is below float64 range"
        )
    result = variance * scale * scale
    if not math.isfinite(result):
        raise ValueError(
            f"Sobol indicator {indicator!r} output variance exceeds float64 range"
        )
    return result


def _sealed_definition(
    plan: pa.Table, confidence_level: float
) -> tuple[MultiScrambleSobolDefinition, str]:
    """Validate the metadata, the number of rows and the columns; return the
    definition and the context hash."""

    from eqasim_sa.core.run import validate_model_document
    from eqasim_sa.core.sensitivity import multiscramble_engine_descriptor

    metadata = plan.schema.metadata or {}
    required = {
        b"planSchemaVersion",
        b"canonicalizationVersion",
        b"contextDescriptor",
        b"outputsDeclaration",
        b"modelDocument",
        b"multiScrambleSobolDesignVersion",
        b"multiScrambleSobolDesign",
    }
    structured = validate_structured_plan_metadata(dict(metadata))
    if structured:
        required |= {b"structuredFactorsVersion", b"structuredFactors"}
    if (
        set(metadata) != required
        or metadata.get(b"planSchemaVersion") != plan_schema_version(structured, b"2")
        or metadata.get(b"canonicalizationVersion") != b"1"
        or metadata.get(b"multiScrambleSobolDesignVersion") != b"3"
    ):
        raise ValueError("multi-scramble Sobol plan metadata is missing or unsupported")
    validate_outputs_declaration(metadata[b"outputsDeclaration"])
    validate_model_document(metadata[b"modelDocument"])
    try:
        design = json.loads(metadata[b"multiScrambleSobolDesign"])
        descriptor = json.loads(metadata[b"contextDescriptor"])
        design_bytes = _json(design)
    except Exception as error:
        raise ValueError("multi-scramble Sobol metadata is invalid") from error
    try:
        context_identity = ExecutionContextIdentity.from_descriptor(descriptor)
    except ValueError as error:
        raise ValueError("multi-scramble Sobol contextDescriptor is invalid") from error
    if (
        metadata[b"multiScrambleSobolDesign"] != design_bytes
        or metadata[b"contextDescriptor"] != context_identity.canonical_bytes
    ):
        raise ValueError("multi-scramble Sobol metadata is not canonical")
    keys = {
        "baseSampleSizes",
        "confidenceLevel",
        "factors",
        "mapping",
        "maximumBaseSampleSize",
        "numericalEngine",
        "saltelliEstimator",
        "scientificContract",
        "scrambleSeeds",
    }
    if structured:
        keys.add("structuredFactors")
    if not isinstance(design, dict) or set(design) != keys:
        raise ValueError("multi-scramble Sobol design metadata keys are invalid")
    if structured and design["structuredFactors"] != structured:
        raise ValueError(
            "multi-scramble Sobol method structuredFactors do not match structured plan metadata"
        )
    sizes, scramble_seeds = design["baseSampleSizes"], design["scrambleSeeds"]
    if (
        not allows(
            experiment_limits,
            {
                "base_sample_sizes": as_tuple(sizes),
                "scramble_seeds": as_tuple(scramble_seeds),
            },
        )
        or design["maximumBaseSampleSize"] != sizes[-1]
        or design["mapping"] != "equal-width-v1"
        or design["numericalEngine"]
        != multiscramble_engine_descriptor(
            sample_size=sizes[-1],
            sample_seeds=scramble_seeds,
        )
        or design["saltelliEstimator"]
        != "symmetric-forward-reverse-salib-v1"
        or not allows(option_limits, {"confidence_level": design["confidenceLevel"]})
        or confidence_level != design["confidenceLevel"]
    ):
        raise ValueError("multi-scramble Sobol sealed settings are invalid")
    factors = design["factors"]
    supports, distributions, support_types = {}, {}, {}
    if not isinstance(factors, list):
        raise ValueError("multi-scramble Sobol factors are invalid")
    for factor in factors:
        if not isinstance(factor, dict) or set(factor) != {"name", "support", "distribution"}:
            raise ValueError("multi-scramble Sobol factor definition is invalid")
        name, support, distribution = factor["name"], factor["support"], factor["distribution"]
        if (
            type(name) is not str
            or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) is None
            or name in supports
            or not isinstance(support, list)
            or len(support) < 2
            or len(set(support)) != len(support)
        ):
            raise ValueError("multi-scramble Sobol factor support is invalid")
        kind = type(support[0])
        if (
            kind not in (int, float, str)
            or any(type(value) is not kind for value in support)
            or kind is int and any(not -(2**63) <= value < 2**63 for value in support)
            or kind is float and any(not math.isfinite(value) for value in support)
            or kind is str and any(not value or "\0" in value for value in support)
            or not isinstance(distribution, dict)
            or set(distribution) != {"family", "transform", "provenance"}
            or distribution.get("family") != "discrete_uniform"
            or distribution.get("transform") != "identity"
            or type(distribution.get("provenance")) is not str
            or not distribution["provenance"]
        ):
            raise ValueError("multi-scramble Sobol support or distribution is invalid")
        supports[name], distributions[name] = support, distribution
        support_types[name] = {int: pa.int64(), float: pa.float64(), str: pa.string()}[kind]
    names = tuple(supports)
    if (
        names != tuple(sorted(names))
        or "seed" not in supports
        or not allows(check_dimensions, len(names))
    ):
        raise ValueError("multi-scramble Sobol factors must be sorted and include seed")
    positions = len(scramble_seeds) * sizes[-1] * (2 * len(names) + 2)
    if not allows(check_positions, positions):
        raise ValueError("multi-scramble Sobol design cardinality exceeds the allocation cap")
    if not allows(check_cells, positions, len(names)):
        raise ValueError("multi-scramble Sobol table cells exceed the allocation cap")
    # Before the drawing, which a changed sample size could make very long.
    if len(plan) != positions:
        raise ValueError("multi-scramble Sobol plan cardinality is inconsistent")
    validate_multiscramble_scientific_contract(
        design["scientificContract"],
        supports,
        distributions,
    )
    if (
        design["scientificContract"]["software"]["eqasimSaVersion"]
        != descriptor["eqasimSaVersion"]
    ):
        raise ValueError(
            "multi-scramble Sobol scientific software version does not match contextDescriptor"
        )
    validate_scientific_stopping(
        "multiscramble_sobol",
        design["scientificContract"]["charter"]["stopping"],
        len(sizes),
    )
    # The supports of the contract are equal to these: it was just checked.
    validate_structured_factor_supports(structured, supports)
    columns = tuple(name for name in names if name != "seed")
    expected_schema = pa.schema(
        [
            *(
                pa.field(name, pa.string(), False)
                for name in ("designId", "method", "role", "runId")
            ),
            pa.field("seed", pa.int64(), False),
            pa.field("contextHash", pa.string(), False),
            *(pa.field(name, support_types[name], False) for name in columns),
        ]
    )
    if plan.column_names != expected_schema.names or not plan.schema.remove_metadata().equals(
        expected_schema
    ):
        raise ValueError("multi-scramble Sobol plan schema does not match sealed factors")
    return MultiScrambleSobolDefinition(design), context_identity.sha256


def _sealed_positions(definition: MultiScrambleSobolDefinition) -> Iterator[Position]:
    """The positions, with the error of the generator in the words of the reader."""

    try:
        yield from _multiscramble_sobol_positions(definition)
    except DuplicateRoles as error:
        raise ValueError("multi-scramble Sobol SALib roles are duplicate") from error


def _validate_rows(
    plan: pa.Table, definition: MultiScrambleSobolDefinition, context_hash: str
) -> None:
    """Compare each row with its position."""

    # Seed, other values and designId of each role that no row has used yet.
    expected = {
        position.role: (
            position.seed,
            *position.values,
            design_id(MULTISCRAMBLE_SOBOL_DOMAIN, position.preimage),
        )
        for position in _sealed_positions(definition)
    }
    columns = plan.column_names[len(FIXED) :]
    config_runs: dict[tuple, str] = {}
    run_configs: dict[str, tuple] = {}
    rows = (row for batch in plan.to_batches(10_000) for row in batch.to_pylist())
    for row in rows:
        role, run_id = row["role"], row["runId"]
        position = expected.pop(role, None)
        if position is None:
            raise ValueError(
                f"multi-scramble Sobol role is duplicate or invalid: {role!r}"
            )
        configuration = (row["seed"], *(row[name] for name in columns))
        if (
            (*configuration, row["designId"]) != position
            or row["method"] != "multiscramble_sobol"
            or row["contextHash"] != context_hash
        ):
            raise ValueError(
                "multi-scramble Sobol role, designId, context, or mapped value is invalid"
            )
        if (
            config_runs.setdefault(configuration, run_id) != run_id
            or run_configs.setdefault(run_id, configuration) != configuration
        ):
            raise ValueError("multi-scramble Sobol runId relation is inconsistent")
    if expected:
        raise ValueError("multi-scramble Sobol roles are incomplete")


@dataclass(frozen=True)
class _Prefix:
    """The first base rows of one scramble, whatever the indicator."""

    effective: list[int]  # base rows where A and B differ, for each factor
    positions: int
    unique_runs: int
    maximum_multiplicity: int


def _prefixes(
    opened: _OpenedMultiScrambleSobol, places: dict[str, int], run_ids: list[str]
) -> dict[tuple[int, int], _Prefix]:
    """The prefix of each ``(checkpoint, scramble)``. ``places`` gives the row of
    each role in the plan."""

    plan, design = opened.plan, opened.definition.design
    sizes = design["baseSampleSizes"]
    # How often each run appears in the base rows that each checkpoint adds.
    added = [[Counter() for _ in sizes] for _ in design["scrambleSeeds"]]
    for role, place in places.items():
        scramble, row = int(role.split(":", 2)[1]), int(role.rsplit(":", 1)[1])
        added[scramble][bisect.bisect_right(sizes, row)][run_ids[place]] += 1
    prefixes = {}
    for scramble, counters in enumerate(added):
        a, b = (
            pa.array(
                [places[f"scramble:{scramble}:{base}:row:{row}"] for row in range(sizes[-1])]
            )
            for base in ("A", "B")
        )
        # For each factor, the effective contrasts up to each base row.
        effective = [
            np.cumsum(plan[name].take(a).to_numpy() != plan[name].take(b).to_numpy())
            for name in opened.definition.names
        ]
        runs: Counter[str] = Counter()
        for checkpoint, counter in zip(sizes, counters):
            runs.update(counter)
            prefixes[checkpoint, scramble] = _Prefix(
                [int(counts[checkpoint - 1]) for counts in effective],
                runs.total(),
                len(runs),
                max(runs.values()),
            )
    return prefixes


def _multiscramble_sobol_tables(
    opened: _OpenedMultiScrambleSobol, rows: list[tuple[str, str, float]]
) -> tuple[pa.Table, pa.Table, pa.Table, pa.Table]:
    """Indices at the last checkpoint, then estimates of each scramble, means over
    the scrambles at each checkpoint, and diagnostics."""

    from scipy.stats import t as student_t

    from eqasim_sa.core.sensitivity import sobol_symmetric_indices

    plan, design, names = opened.plan, opened.definition.design, opened.definition.names
    sizes, scramble_seeds = design["baseSampleSizes"], design["scrambleSeeds"]
    confidence_level = design["confidenceLevel"]
    decision = design["scientificContract"]["charter"]["decision"]
    objective = decision["objective"]
    primary_indicator = decision["primary_indicator"]
    tolerance = decision["practical_tolerance"]
    observations = {}
    for run_id, indicator, value in rows:
        if (run_id, indicator) in observations:
            raise ValueError("multiple indicator values for one multi-scramble Sobol runId")
        observations[run_id, indicator] = value
    indicators = tuple(sorted({indicator for _, indicator, _ in rows}))
    places = {role: place for place, role in enumerate(plan["role"].to_pylist())}
    run_ids = plan["runId"].to_pylist()
    prefixes = _prefixes(opened, places, run_ids)
    estimates, by_scramble_rows, diagnostic_rows = {}, [], []
    for indicator in indicators:
        for checkpoint in sizes:
            for scramble in range(len(scramble_seeds)):
                def values(prefix: str, factor: str | None = None) -> np.ndarray:
                    roles = (
                        f"scramble:{scramble}:{prefix}:row:{row}"
                        if factor is None
                        else f"scramble:{scramble}:{prefix}:factor:{factor}:row:{row}"
                        for row in range(checkpoint)
                    )
                    try:
                        return np.asarray(
                            [
                                observations[run_ids[places[role]], indicator]
                                for role in roles
                            ],
                            dtype=np.float64,
                        )
                    except KeyError as error:
                        raise ValueError(
                            f"multi-scramble Sobol indicator {indicator!r} is incomplete"
                        ) from error

                f_a, f_b = values("A"), values("B")
                f_ab = np.asarray([values("AB", factor) for factor in names])
                f_ba = np.asarray([values("BA", factor) for factor in names])
                first, total = sobol_symmetric_indices(
                    names,
                    f_a,
                    f_b,
                    f_ab,
                    f_ba,
                    indicator=indicator,
                )
                output_variance = _finite_population_variance(
                    np.concatenate((f_a, f_b)), indicator
                )
                sample = prefixes[checkpoint, scramble]
                for index, factor in enumerate(names):
                    first_order = float(first[index])
                    total_order = float(total[index])
                    gap = total_order - first_order
                    if not math.isfinite(gap):
                        raise ValueError(
                            "multi-scramble Sobol derived statistic is not finite"
                        )
                    item = {
                        "indicator": indicator,
                        "checkpoint": checkpoint,
                        "scramble": scramble,
                        "factor": factor,
                        "is_actionable": factor != "seed",
                        "first_order": first_order,
                        "total_order": total_order,
                        "output_variance": output_variance,
                        "effective_contrasts": sample.effective[index],
                        "effective_contrast_rate": sample.effective[index] / checkpoint,
                        "ST_minus_S": gap,
                        "first_order_out_of_range": bool(first_order < 0 or first_order > 1),
                        "total_order_out_of_range": bool(total_order < 0 or total_order > 1),
                    }
                    by_scramble_rows.append(item)
                    estimates[indicator, checkpoint, scramble, factor] = item
                try:
                    sum_first_order = math.fsum(float(value) for value in first)
                except OverflowError as error:
                    raise ValueError(
                        "multi-scramble Sobol diagnostic is not finite"
                    ) from error
                if not math.isfinite(sum_first_order):
                    raise ValueError("multi-scramble Sobol diagnostic is not finite")
                diagnostic_rows.append(
                    {
                        "indicator": indicator,
                        "checkpoint": checkpoint,
                        "scramble": scramble,
                        "sum_first_order": sum_first_order,
                        "first_order_out_of_range_count": int(np.sum((first < 0) | (first > 1))),
                        "total_order_out_of_range_count": int(np.sum((total < 0) | (total > 1))),
                        "negative_gap_count": int(np.sum(total < first)),
                        "design_positions": sample.positions,
                        "unique_run_ids": sample.unique_runs,
                        "duplicate_fraction": 1 - sample.unique_runs / sample.positions,
                        "maximum_multiplicity": sample.maximum_multiplicity,
                    }
                )
    convergence_rows = []
    previous = {}
    critical = float(
        student_t.ppf((1 + confidence_level) / 2, len(scramble_seeds) - 1)
    )
    for indicator in indicators:
        for checkpoint in sizes:
            aggregates = {}
            is_primary_indicator = indicator == primary_indicator
            for factor in names:
                first_values = [
                    estimates[indicator, checkpoint, scramble, factor]["first_order"]
                    for scramble in range(len(scramble_seeds))
                ]
                total_values = [
                    estimates[indicator, checkpoint, scramble, factor]["total_order"]
                    for scramble in range(len(scramble_seeds))
                ]
                try:
                    first_mean = statistics.fmean(first_values)
                    total_mean = statistics.fmean(total_values)
                    first_sd = statistics.stdev(first_values)
                    total_sd = statistics.stdev(total_values)
                except OverflowError as error:
                    raise ValueError(
                        "multi-scramble Sobol aggregate is not finite"
                    ) from error
                root_scrambles = math.sqrt(len(scramble_seeds))
                first_se = first_sd / root_scrambles
                total_se = total_sd / root_scrambles
                first_margin, total_margin = critical * first_se, critical * total_se
                previous_value = previous.get((indicator, factor))
                first_change = (
                    first_mean - previous_value[0]
                    if previous_value is not None
                    else None
                )
                total_change = (
                    total_mean - previous_value[1]
                    if previous_value is not None
                    else None
                )
                derived = (
                    first_mean - first_margin,
                    first_mean + first_margin,
                    2 * first_margin,
                    total_mean - total_margin,
                    total_mean + total_margin,
                    2 * total_margin,
                    first_change,
                    total_change,
                )
                if not all(
                    math.isfinite(value)
                    for value in (
                        first_mean,
                        total_mean,
                        first_sd,
                        total_sd,
                        first_se,
                        total_se,
                        first_margin,
                        total_margin,
                        *(value for value in derived if value is not None),
                    )
                ):
                    raise ValueError("multi-scramble Sobol aggregate is not finite")
                aggregates[factor] = {
                    "indicator": indicator,
                    "factor": factor,
                    "checkpoint": checkpoint,
                    "scrambles": len(scramble_seeds),
                    "confidence_level": confidence_level,
                    "first_order_mean": first_mean,
                    "first_order_sd": first_sd,
                    "first_order_se": first_se,
                    "first_order_ci_low": derived[0],
                    "first_order_ci_high": derived[1],
                    "first_order_ci_width": derived[2],
                    "total_order_mean": total_mean,
                    "total_order_sd": total_sd,
                    "total_order_se": total_se,
                    "total_order_ci_low": derived[3],
                    "total_order_ci_high": derived[4],
                    "total_order_ci_width": derived[5],
                    "first_order_change": first_change,
                    "total_order_change": total_change,
                    "is_primary_indicator": is_primary_indicator,
                    "is_actionable": factor != "seed",
                    "objective": objective,
                    "within_practical_tolerance": (
                        derived[4] <= tolerance
                    )
                    if objective == "ff"
                    and is_primary_indicator
                    and factor != "seed"
                    else None,
                }
            rank_values = (
                {
                    factor: item["first_order_mean"]
                    for factor, item in aggregates.items()
                    if factor != "seed"
                }
                if objective == "fp"
                else {
                    factor: item["total_order_ci_high"]
                    for factor, item in aggregates.items()
                    if factor != "seed"
                }
            )
            ranks = _objective_average_ranks(
                rank_values, descending=objective == "fp"
            )
            for factor in names:
                aggregates[factor]["rank"] = ranks.get(factor)
                convergence_rows.append(aggregates[factor])
                previous[indicator, factor] = (
                    aggregates[factor]["first_order_mean"],
                    aggregates[factor]["total_order_mean"],
                )
    final_size = sizes[-1]
    index_rows = [row for row in convergence_rows if row["checkpoint"] == final_size]
    by_schema = pa.schema(
        [
            pa.field("indicator", pa.string(), False),
            pa.field("checkpoint", pa.int64(), False),
            pa.field("scramble", pa.int64(), False),
            pa.field("factor", pa.string(), False),
            pa.field("is_actionable", pa.bool_(), False),
            pa.field("first_order", pa.float64(), False),
            pa.field("total_order", pa.float64(), False),
            pa.field("output_variance", pa.float64(), False),
            pa.field("effective_contrasts", pa.int64(), False),
            pa.field("effective_contrast_rate", pa.float64(), False),
            pa.field("ST_minus_S", pa.float64(), False),
            pa.field("first_order_out_of_range", pa.bool_(), False),
            pa.field("total_order_out_of_range", pa.bool_(), False),
        ]
    )
    convergence_schema = pa.schema(
        [
            pa.field("indicator", pa.string(), False),
            pa.field("factor", pa.string(), False),
            pa.field("checkpoint", pa.int64(), False),
            pa.field("scrambles", pa.int64(), False),
            pa.field("confidence_level", pa.float64(), False),
            *[
                pa.field(f"{order}_{statistic}", pa.float64(), False)
                for order in ("first_order", "total_order")
                for statistic in ("mean", "sd", "se", "ci_low", "ci_high", "ci_width")
            ],
            pa.field("first_order_change", pa.float64()),
            pa.field("total_order_change", pa.float64()),
            pa.field("is_primary_indicator", pa.bool_(), False),
            pa.field("is_actionable", pa.bool_(), False),
            pa.field("objective", pa.string(), False),
            pa.field("within_practical_tolerance", pa.bool_()),
            pa.field("rank", pa.float64()),
        ]
    )
    diagnostics_schema = pa.schema(
        [
            pa.field("indicator", pa.string(), False),
            pa.field("checkpoint", pa.int64(), False),
            pa.field("scramble", pa.int64(), False),
            pa.field("sum_first_order", pa.float64(), False),
            pa.field("first_order_out_of_range_count", pa.int64(), False),
            pa.field("total_order_out_of_range_count", pa.int64(), False),
            pa.field("negative_gap_count", pa.int64(), False),
            pa.field("design_positions", pa.int64(), False),
            pa.field("unique_run_ids", pa.int64(), False),
            pa.field("duplicate_fraction", pa.float64(), False),
            pa.field("maximum_multiplicity", pa.int64(), False),
        ]
    )
    index_schema = convergence_schema
    return (
        pa.Table.from_pylist(index_rows, schema=index_schema),
        pa.Table.from_pylist(by_scramble_rows, schema=by_schema),
        pa.Table.from_pylist(convergence_rows, schema=convergence_schema),
        pa.Table.from_pylist(diagnostic_rows, schema=diagnostics_schema),
    )
