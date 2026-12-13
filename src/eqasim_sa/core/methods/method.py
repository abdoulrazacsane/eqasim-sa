"""What a sensitivity method provides to planning, estimation and analysis."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import NamedTuple, Protocol

import pyarrow as pa


class SettingError(ValueError):
    """A setting outside the limits of its method.

    ``field`` is the name of the setting, in the design or in the options of the
    analysis. A configuration puts its YAML path before it.
    """

    def __init__(self, field: str, reason: str) -> None:
        super().__init__(field, reason)  # both: a worker process may send it back
        self.field = field
        self.reason = reason

    def __str__(self) -> str:
        return f"{self.field} {self.reason}"


class Position(NamedTuple):
    """One row of a plan."""

    values: tuple[object, ...]  # in the order of the sorted factors, without the seed
    seed: int
    role: str
    preimage: dict  # hashed after the domain of the method: the designId


@dataclass(frozen=True)
class Sealed:
    """What a method adds to the metadata of its plan.

    ``schema_version`` is the one of a plan without structured factors. The common
    code seals the structured factors, and the version that announces them.
    """

    schema_version: bytes
    metadata: dict[bytes, bytes]
    definition: object  # only the method reads it


@dataclass(frozen=True)
class Cost:
    """The size of a design: the inputs of the formula, and its result."""

    inputs: dict  # ``formulaInputs`` of ``estimate``
    positions: int


@dataclass(frozen=True)
class MethodTables:
    """What a method publishes, by output role.

    ``sensitivity`` and ``convergence`` repeat the tables that the governed
    report reads. Only scientific methods set them.
    """

    outputs: dict[str, pa.Table | bytes]
    sensitivity: pa.Table | None = None
    convergence: pa.Table | None = None


class OpenedPlan(Protocol):
    """A sealed plan, read again and validated. Its attributes are read-only.

    So are their contents: ``definition``, ``scientific_contract`` and
    ``numerical_engine`` may be parts of one sealed design, which ``tables`` reads
    and the analysis publishes. A caller that needs another value copies them.
    """

    @property
    def definition(self) -> object:
        """What ``positions`` reads, or ``None`` when the plan does not seal it."""

    @property
    def scientific_contract(self) -> dict | None:
        """The sealed contract: ``None`` unless the method is scientific."""

    @property
    def numerical_engine(self) -> dict | None:
        """The sealed versions of the numerical libraries, if any."""

    @property
    def pilot(self) -> bool:
        """Whether the results only serve to size the real campaign."""

    def tables(self, observations: list[tuple[str, str, float]]) -> MethodTables:
        """The statistics of ``(runId, indicator, value)`` observations."""


class Method(Protocol):
    """One sensitivity method. ``plan.py`` and ``analyze.py`` hold what is common.

    Planning calls ``check_factors``, then, after the checks common to every
    method, ``check_settings``, ``cost`` for the caps on positions and cells,
    ``validate``, ``seal`` and ``positions``. ``cost`` must then only rely on
    ``check_settings``, and ``validate`` may be expensive. Analysis calls
    ``validate_options``, then ``open`` once the common code has checked the plan
    file, its structured factors and its method.

    The limits of the settings are functions of the module of the method, because a
    configuration checks them before any design exists: ``experiment_limits`` and
    ``option_limits`` take the settings by name and raise ``SettingError``, and
    ``design_limits`` holds those that depend on the factors.
    """

    name: str
    label: str  # in the message about the execution budget: "canonical Morris"
    request_subject: str  # in the messages about the analysis request: "Sobol"
    domain: bytes
    seed_role: str | None  # ``None``: the analysis accepts both roles
    scientific: bool
    requires_complete: bool  # the completeness threshold must be 1.0
    requires_indicator: bool
    distinct_levels: bool  # every factor has two or more values, all different
    distinct_runs: bool  # ``check`` refuses two positions that are the same run
    warns_capacity: bool  # ``run`` says how many waves of workers the runs need
    # In ``load_run_specs``, which compares a published plan with the one of its
    # configuration. ``open`` may accept more.
    accepts_reordered_rows: bool
    formula: str

    def validate_options(self, options: object) -> None:
        """Check the analysis settings, an instance of the options of the method,
        before the plan is read."""

    def check_factors(self, design) -> None:  # type: ignore[no-untyped-def]
        """Refuse factors in the words of the method, before the common checks.

        Nothing is known yet of their names and levels: leave to the common
        checks what they refuse themselves.
        """

    def check_settings(self, design) -> None:  # type: ignore[no-untyped-def]
        """Check the types and bounds of the experiment settings."""

    def validate(self, design) -> tuple[str, ...]:  # type: ignore[no-untyped-def]
        """Check the other rules of the method; return the sorted factor names."""

    def cost(self, design) -> Cost:  # type: ignore[no-untyped-def]
        """The size of the design."""

    def check_cost(self, cost: Cost) -> None:
        """Refuse inputs that are not those of ``formula``, or another result."""

    def seal(self, design, names: tuple[str, ...]) -> Sealed:  # type: ignore[no-untyped-def]
        """The metadata of the plan, and the definition of its positions."""

    def positions(self, definition) -> Iterator[Position]:  # type: ignore[no-untyped-def]
        """The rows of the plan, generated one at a time."""

    def open(self, plan: pa.Table, options: object) -> OpenedPlan:
        """Validate a sealed plan, its rows included, without any observation."""
