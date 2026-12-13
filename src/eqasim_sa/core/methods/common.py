"""Canonical serialization and operational limits shared by scientific methods."""

import hashlib
import json
import math
from collections.abc import Callable, Sequence

import numpy as np

from eqasim_sa.core.methods.method import Cost, Method, SettingError

MAX_BOOTSTRAP_RESAMPLES = 100_000
MAX_BOOTSTRAP_WORK_CELLS = 50_000_000
MAX_PLAN_POSITIONS = 1_000_000
MAX_PLAN_CELLS = 20_000_000
MAX_SOBOL_FACTORS = 10_600  # seed included: a point has 2D values, scipy draws up to 21 201


class DegenerateOutput(ValueError):
    """Sobol indices are undefined: the base output does not vary."""


def sobol_evaluations(  # type: ignore[no-untyped-def]
    f_a, f_b, f_ab, f_ba, indicator: str
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return the A, B, AB and BA evaluations as valid float64 arrays.

    The base A and B must not be constant. The test is ``min == max``: the
    computed variance of a constant such as 0.1 can be non-zero by rounding.
    """

    a, b, ab, ba = arrays = tuple(
        np.asarray(value, dtype=np.float64) for value in (f_a, f_b, f_ab, f_ba)
    )
    if (
        a.ndim != 1
        or len(a) == 0
        or b.shape != a.shape
        or ab.ndim != 2
        or ab.shape[1] != len(a)
        or ba.shape != ab.shape
    ):
        raise ValueError(f"Sobol indicator {indicator!r} has invalid arrays")
    if any(not np.all(np.isfinite(value)) for value in arrays):
        raise ValueError(f"Sobol indicator {indicator!r} contains a non-finite value")
    if min(a.min(), b.min()) == max(a.max(), b.max()):
        raise DegenerateOutput(
            f"Sobol indicator {indicator!r} has constant or invalid variance"
        )
    return arrays


def trajectory_role(trajectory: int, rank: int, factor: str | None = None) -> str:
    """Return the canonical role name for one OAT trajectory position."""
    if rank == 0:
        return f"trajectory:{trajectory}:rank:0:start"
    if factor is None:
        raise ValueError("a non-start trajectory role requires a factor")
    return f"trajectory:{trajectory}:rank:{rank}:factor:{factor}"


def check_trajectory_cost(cost: Cost) -> None:
    """Check the size of a design of T trajectories over D factors and R seeds."""

    inputs = cost.inputs
    if (
        not isinstance(inputs, dict)
        or set(inputs) != {"D", "T", "R"}
        or any(type(value) is not int or value <= 0 for value in inputs.values())
    ):
        raise ValueError("trajectory formula inputs D, T and R must be positive integers")
    if cost.positions != inputs["T"] * (inputs["D"] + 1) * inputs["R"]:
        raise ValueError("trajectory designPositions must equal T*(D+1)*R")


def allows(limits: Callable[..., None], *values: object, **named: object) -> bool:
    """Whether ``limits`` accepts the values.

    The reader of a plan calls the limits of its method through this: they are
    written once, and the reader keeps its own message.
    """

    try:
        limits(*values, **named)
    except ValueError:
        return False
    return True


def as_tuple(value: object) -> object:
    """A list of a YAML or JSON document as the tuple that the limits expect,
    anything else as it is."""

    return tuple(value) if isinstance(value, list) else value


def is_signed_int64(value: object) -> bool:
    return type(value) is int and -(2**63) <= value < 2**63


def is_sobol_sample_size(value: object) -> bool:
    """A Sobol sequence is balanced when its size is a power of two."""

    return type(value) is int and value >= 2 and not value & (value - 1)


def check_options_type(method: Method, options: object, expected: type) -> None:
    """Refuse the options of another method."""

    if not isinstance(options, expected):
        raise TypeError(f"{method.name} analysis requires {expected.__name__}")


def check_completeness(method: Method, threshold: float) -> None:
    """Refuse a partial campaign when the method needs every run."""

    if method.requires_complete and threshold != 1.0:
        raise SettingError("completeness_threshold", "must equal 1.0")


def check_bootstrap_resamples(value: object, minimum: int) -> None:
    """Check a bootstrap count against the operational limit of every method."""

    if (
        type(value) is not int
        or not minimum <= value <= MAX_BOOTSTRAP_RESAMPLES
    ):
        raise SettingError(
            "bootstrap_resamples",
            f"must be a signed-int64 integer between {minimum} and the "
            f"operational safe cap {MAX_BOOTSTRAP_RESAMPLES}",
        )


def check_confidence_level(value: object) -> None:
    """Check the level of a confidence interval."""

    if type(value) is not float or not math.isfinite(value) or not 0 < value < 1:
        raise SettingError("confidence_level", "must be a finite float in (0,1)")


def check_signed_design_seed(value: object) -> None:
    """Check the seed of the methods that hash it."""

    if not is_signed_int64(value):
        raise SettingError("design_seed", "must be a signed int64")


def check_seed_factor(method: Method, seeds: Sequence[int]) -> None:
    """Require two seeds when the seed is a factor of the method."""

    if method.seed_role == "factor" and len(seeds) < 2:
        raise SettingError(
            "seeds", f"requires at least two values for {method.name}"
        )


def check_trajectory_factors(count: int) -> None:
    """A trajectory changes one factor at each step."""

    if not count:
        raise ValueError("trajectory design requires at least one factor")


def validate_scientific_software_binding(
    contract: dict, context_descriptor: dict
) -> None:
    """Compare the software version of the contract with the one of the context."""

    try:
        software = contract["software"]
        version = context_descriptor["eqasimSaVersion"]
    except (KeyError, TypeError) as error:
        raise ValueError(
            "scientific design context must bind eqasimSaVersion"
        ) from error
    if software.get("eqasimSaVersion") != version:
        raise ValueError(
            "scientific contract software version does not match the plan context descriptor"
        )


def _json(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def design_id(domain: bytes, preimage: dict) -> str:
    """The identifier of a design position."""

    return hashlib.sha256(domain + _json(preimage)).hexdigest()[:32]
