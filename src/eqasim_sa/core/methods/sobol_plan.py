"""Plan generation and validation for single-scramble Sobol designs."""

import math
from collections.abc import Iterator
from dataclasses import dataclass

from eqasim_sa.core.methods.common import MAX_BOOTSTRAP_WORK_CELLS
from eqasim_sa.core.methods.method import Position

SOBOL_DOMAIN = b"eqasim-sa:design:sobol:v1\0"


def validate_sobol_bootstrap_work(
    bootstrap_resamples: int, base_sample_size: int, dimensions: int
) -> None:
    """Reject Sobol bootstrap workloads above the safe cap."""

    work = bootstrap_resamples * base_sample_size * (2 * dimensions + 2)
    if work > MAX_BOOTSTRAP_WORK_CELLS:
        raise ValueError(
            "Sobol bootstrap B*N*(2D+2) exceeds the operational safe cap of "
            f"{MAX_BOOTSTRAP_WORK_CELLS} work cells"
        )


@dataclass(frozen=True)
class SobolDefinition:
    """What draws the positions, and what their ``designId`` binds.

    ``design`` is the sealed design without its ``structuredFactors``.
    ``designId`` identifies a position among the labels and does not bind the
    configurations behind them. The analysis compares those with the plan
    metadata, and each one enters the ``runId`` of the runs that use its label.
    """

    design: dict

    @property
    def names(self) -> tuple[str, ...]:
        """The sorted factors, the special factor ``seed`` included."""

        return tuple(factor["name"] for factor in self.design["factors"])


def _sobol_positions(definition: SobolDefinition) -> Iterator[Position]:
    """The A and B points of each row of the sample, and their hybrids. Planning
    and analysis both draw them here."""

    # Not at the top: the registry of the methods must not load scipy.
    from scipy.stats import qmc

    design, names = definition.design, definition.names
    domains = [factor["values"] for factor in design["factors"]]
    sample = qmc.Sobol(
        d=2 * len(names),
        scramble=True,
        bits=64,
        rng=design["designSeed"],
        optimization=None,
    ).random_base2(m=design["baseSampleSize"].bit_length() - 1)
    projected = [
        tuple(
            values[math.floor(float(value) * len(values))]
            for values, value in zip(domains * 2, point)
        )
        for point in sample
    ]
    validate_sobol_effective_hybrid_contrasts(projected, names)
    seed = names.index("seed")
    for row, point in enumerate(projected):
        a, b = point[: len(names)], point[len(names) :]
        positions = [(f"A:row:{row}", a), (f"B:row:{row}", b)]
        for index, name in enumerate(names):
            ab = (*a[:index], b[index], *a[index + 1 :])
            ba = (*b[:index], a[index], *b[index + 1 :])
            positions.append((f"AB:factor:{name}:row:{row}", ab))
            positions.append((f"BA:factor:{name}:row:{row}", ba))
        for role, values in positions:
            yield Position(
                (*values[:seed], *values[seed + 1 :]),
                values[seed],
                role,
                {"design": design, "role": role},
            )


def validate_sobol_effective_hybrid_contrasts(points, names):  # type: ignore[no-untyped-def]
    """Require at least one effective projected hybrid per factor."""

    dimensions = len(names)
    for factor, name in enumerate(names):
        if not any(point[factor] != point[dimensions + factor] for point in points):
            raise ValueError(
                f"Sobol factor {name!r} has no effective hybrid contrast after "
                "discrete projection; increase base_sample_size or change its domain"
            )
