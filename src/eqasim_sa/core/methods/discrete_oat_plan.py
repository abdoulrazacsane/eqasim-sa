"""Plan generation for the discrete adjacent-level one-at-a-time method."""

import hashlib
import math
from collections.abc import Iterable, Iterator, Sized
from dataclasses import dataclass

from eqasim_sa.core.methods.common import _json, trajectory_role
from eqasim_sa.core.methods.method import Position

DISCRETE_OAT_DOMAIN = b"eqasim-sa:design:discrete-oat:v1\0"


def validate_discrete_oat_values(name: str, values: list) -> None:
    """Require finite, ordered numeric levels for an OAT factor."""

    if (
        len(values) < 2
        or type(values[0]) not in (int, float)
        or any(type(value) is not type(values[0]) for value in values)
    ):
        raise TypeError(
            f"discrete OAT factor {name!r} needs two or more numeric levels of the same type"
        )
    if any(not math.isfinite(value) for value in values):
        raise ValueError(f"discrete OAT factor {name!r} levels must be finite")
    if any(left >= right for left, right in zip(values, values[1:])):
        raise ValueError(
            f"discrete OAT factor {name!r} levels must be distinct and strictly increasing"
        )
    extent = values[-1] - values[0]
    deltas = tuple((right - left) / extent for left, right in zip(values, values[1:]))
    if not math.isfinite(extent) or any(
        not math.isfinite(delta) or delta == 0 for delta in deltas
    ):
        raise ValueError(
            f"discrete OAT factor {name!r} range and normalized deltas must be finite and representable"
        )


def discrete_oat_candidates(levels: Iterable[Sized]) -> int:
    """How many distinct trajectories the levels of the factors allow."""

    counts = [len(values) for values in levels]
    return math.factorial(len(counts)) * math.prod(2 * (count - 1) for count in counts)


@dataclass(frozen=True)
class DiscreteOATDefinition:
    """What draws the positions. A plan seals all of it, except its seeds."""

    design_seed: int
    trajectories: int
    names: tuple[str, ...]
    levels: tuple[list, ...]  # of each factor, in the order of ``names``
    seeds: tuple[int, ...]  # in their declared order: the replications

    @property
    def sealed(self) -> dict:
        return {
            "designSeed": self.design_seed,
            "trajectories": self.trajectories,
            "factors": [
                {"name": name, "values": values}
                for name, values in zip(self.names, self.levels)
            ],
        }

    @property
    def candidates(self) -> int:
        return discrete_oat_candidates(self.levels)


def _discrete_oat_positions(definition: DiscreteOATDefinition) -> Iterator[Position]:
    """Distinct trajectories, each repeated for every seed. Planning and
    analysis both draw them here."""

    names, levels = definition.names, definition.levels
    sealed, count = definition.sealed, definition.candidates
    encoded = _json({key: sealed[key] for key in ("designSeed", "factors")})
    offset = int.from_bytes(
        hashlib.sha256(DISCRETE_OAT_DOMAIN + encoded + b"\0offset").digest(), "big"
    ) % count
    stride = int.from_bytes(
        hashlib.sha256(DISCRETE_OAT_DOMAIN + encoded + b"\0stride").digest(), "big"
    ) % count or 1
    while math.gcd(stride, count) != 1:
        stride = (stride + 1) % count or 1
    for trajectory in range(definition.trajectories):
        code = (offset + trajectory * stride) % count
        choices = []
        for values in levels:
            code, digit = divmod(code, 2 * (len(values) - 1))
            choices.append((digit // 2, 1 if digit % 2 == 0 else -1))
        available, permutation = list(range(len(names))), []
        for remaining in range(len(names), 0, -1):
            block = math.factorial(remaining - 1)
            index, code = divmod(code, block)
            permutation.append(available.pop(index))
        point = [edge if direction == 1 else edge + 1 for edge, direction in choices]
        indices = [tuple(point)]
        for factor in permutation:
            point[factor] += choices[factor][1]
            indices.append(tuple(point))
        points = [
            (
                tuple(values[index] for values, index in zip(levels, chosen)),
                trajectory_role(
                    trajectory, rank, names[permutation[rank - 1]] if rank else None
                ),
            )
            for rank, chosen in enumerate(indices)
        ]
        for replication, seed in enumerate(definition.seeds):
            for chosen_levels, role in points:
                preimage = {
                    "design": sealed, "replicationIndex": replication, "role": role
                }
                yield Position(chosen_levels, seed, role, preimage)
