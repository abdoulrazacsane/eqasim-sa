"""The full factorial design: every combination of levels, for every seed."""

import itertools
import json
import math
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

import pyarrow as pa

from eqasim_sa.core.context_identity import ExecutionContextIdentity
from eqasim_sa.core.indicators import validate_outputs_declaration
from eqasim_sa.core.methods.common import check_options_type
from eqasim_sa.core.methods.design import GridDesign
from eqasim_sa.core.methods.method import Cost, MethodTables, Position, Sealed
from eqasim_sa.core.methods.structured import (
    FIXED,
    plan_schema_version,
    validate_structured_plan_metadata,
)


@dataclass(frozen=True)
class GridOptions:
    """A grid has no analysis setting."""


def experiment_limits(values: Mapping[str, object]) -> None:
    """A grid has no setting besides its factors and seeds."""


def option_limits(values: Mapping[str, object]) -> None:
    """A grid has no analysis setting."""


@dataclass(frozen=True)
class _Definition:
    """Levels and seeds in their declared order. A plan does not seal them."""

    names: tuple[str, ...]
    levels: tuple[list, ...]
    seeds: tuple[int, ...]


@dataclass(frozen=True)
class _OpenedGrid:
    plan: pa.Table
    definition: None = None
    scientific_contract: None = None
    numerical_engine: None = None
    pilot: bool = False

    def tables(self, observations: list[tuple[str, str, float]]) -> MethodTables:
        from eqasim_sa.core.methods import levels

        summary, share = levels.level_tables(self.plan, observations, "grid")
        return MethodTables({"levelSummary": summary, "varianceShare": share})


class Grid:
    """The ``grid`` method."""

    name = "grid"
    label = "Grid"
    request_subject = "grid"
    domain = b"eqasim-sa:design:grid:v1\0"
    seed_role: str | None = None
    scientific = False
    requires_complete = False
    requires_indicator = False
    distinct_levels = False
    distinct_runs = True
    warns_capacity = False
    accepts_reordered_rows = False
    formula = "R*prod(L)"

    def validate_options(self, options: object) -> None:
        check_options_type(self, options, GridOptions)
        option_limits(vars(options))

    def check_factors(self, design: GridDesign) -> None:
        """The common checks are enough for a grid."""

    def check_settings(self, design: GridDesign) -> None:
        experiment_limits(vars(design))

    def validate(self, design: GridDesign) -> tuple[str, ...]:
        return tuple(sorted(design.factors))

    def cost(self, design: GridDesign) -> Cost:
        levels = {name: len(values) for name, values in design.factors.items()}
        replications = len(design.seeds)
        return Cost(
            {"R": replications, "L": levels}, replications * math.prod(levels.values())
        )

    def check_cost(self, cost: Cost) -> None:
        inputs = cost.inputs
        levels = inputs.get("L") if isinstance(inputs, dict) else None
        if (
            not isinstance(inputs, dict)
            or set(inputs) != {"R", "L"}
            or type(inputs["R"]) is not int
            or inputs["R"] <= 0
            or not isinstance(levels, dict)
            or not levels
            or any(type(value) is not int or value <= 0 for value in levels.values())
        ):
            raise ValueError(
                "Grid formula inputs R and L (levels per factor) must be positive integers"
            )
        if cost.positions != inputs["R"] * math.prod(levels.values()):
            raise ValueError("Grid designPositions must equal R*prod(L)")

    def seal(self, design: GridDesign, names: tuple[str, ...]) -> Sealed:
        return Sealed(
            b"1",
            {},
            _Definition(
                names, tuple(design.factors[name] for name in names), design.seeds
            ),
        )

    def positions(self, definition: _Definition) -> Iterator[Position]:
        for point in itertools.product(*map(enumerate, definition.levels)):
            values = tuple(value for _, value in point)
            factors = [
                {"levelIndex": index, "name": name}
                for name, (index, _) in zip(definition.names, point)
            ]
            for replication, seed in enumerate(definition.seeds):
                yield Position(
                    values,
                    seed,
                    "point",
                    {"factors": factors, "replicationIndex": replication},
                )

    def open(self, plan: pa.Table, options: object) -> _OpenedGrid:
        """Validate the metadata and each row on its own.

        A plan seals neither the levels nor their order, so no ``designId`` is
        computed again: ``load_run_specs`` does it from the configuration.
        """

        structured = validate_structured_plan_metadata(dict(plan.schema.metadata or {}))
        _validate_plan(plan, bool(structured))
        return _OpenedGrid(plan)


def _validate_plan(plan: pa.Table, structured: bool) -> None:
    from eqasim_sa.core.run import validate_model_document

    fixed = list(FIXED)
    if plan.column_names[: len(fixed)] != fixed or any(
        column.null_count for column in plan.columns
    ):
        raise ValueError("Grid plan schema, column order, or null values are invalid")
    expected_types = [pa.string()] * 4 + [pa.int64(), pa.string()]
    if any(
        plan.schema.field(name).type != kind
        for name, kind in zip(fixed, expected_types)
    ):
        raise ValueError("Grid fixed plan schema types are invalid")
    metadata = dict(plan.schema.metadata or {})
    required = {
        b"planSchemaVersion",
        b"canonicalizationVersion",
        b"contextDescriptor",
        b"outputsDeclaration",
        b"modelDocument",
    }
    if structured:
        required |= {b"structuredFactorsVersion", b"structuredFactors"}
    if (
        set(metadata) != required
        or metadata.get(b"canonicalizationVersion") != b"1"
        or metadata.get(b"planSchemaVersion") != plan_schema_version(structured, b"1")
    ):
        raise ValueError("Grid plan metadata is missing or unsupported")
    validate_outputs_declaration(metadata[b"outputsDeclaration"])
    validate_model_document(metadata[b"modelDocument"])
    try:
        descriptor = json.loads(metadata[b"contextDescriptor"])
    except Exception as error:
        raise ValueError("Grid contextDescriptor metadata is invalid") from error
    try:
        context_identity = ExecutionContextIdentity.from_descriptor(descriptor)
    except ValueError as error:
        raise ValueError(
            "Grid contextDescriptor must contain exactly four string keys"
        ) from error
    if metadata[b"contextDescriptor"] != context_identity.canonical_bytes:
        raise ValueError("Grid contextDescriptor metadata is not canonical")
    expected_context = context_identity.sha256
    design_ids = set()
    contexts = set()
    for row in plan.to_pylist():
        design_id = row["designId"]
        run_id = row["runId"]
        context_hash = row["contextHash"]
        if (
            re.fullmatch(r"[0-9a-f]{32}", design_id or "") is None
            or design_id in design_ids
        ):
            raise ValueError("Grid designId must be unique lowercase hexadecimal")
        design_ids.add(design_id)
        if (
            row["method"] != "grid"
            or row["role"] != "point"
            or re.fullmatch(r"[0-9a-f]{32}", run_id or "") is None
            or type(row["seed"]) is not int
            or not -(2**63) <= row["seed"] < 2**63
            or type(context_hash) is not str
            or not context_hash
        ):
            raise ValueError("Grid frozen row identity is invalid")
        if context_hash != expected_context:
            raise ValueError("Grid contextHash does not match sealed contextDescriptor")
        contexts.add(context_hash)
        for name in plan.column_names[len(fixed) :]:
            value = row[name]
            if type(value) not in (int, float, str) or (
                type(value) is float and not math.isfinite(value)
            ):
                raise ValueError(f"Grid factor {name!r} contains an invalid scalar")
    if len(contexts) != 1:
        raise ValueError("Grid plan contextHash values are inconsistent")
