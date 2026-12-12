"""Canonical serialization and operational limits shared by scientific methods."""

import hashlib
import json

import numpy as np

from eqasim_sa.core.methods.method import Cost

MAX_BOOTSTRAP_RESAMPLES = 100_000
MAX_BOOTSTRAP_WORK_CELLS = 50_000_000
MAX_PLAN_POSITIONS = 1_000_000
MAX_PLAN_CELLS = 20_000_000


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


def validate_bootstrap_resamples(
    value: object, *, method: str, minimum: int
) -> int:
    """Validate a method's bootstrap count against shared operational limits."""

    if (
        type(value) is not int
        or not minimum <= value <= MAX_BOOTSTRAP_RESAMPLES
    ):
        raise ValueError(
            f"{method} bootstrap_resamples must be a signed-int64 integer "
            f"between {minimum} and the operational safe cap "
            f"{MAX_BOOTSTRAP_RESAMPLES}"
        )
    return value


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
