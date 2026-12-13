"""Plan generation and limits for canonical Morris designs."""

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass

from eqasim_sa.core.methods.common import (
    MAX_BOOTSTRAP_WORK_CELLS,
    _json,
    trajectory_role,
)
from eqasim_sa.core.methods.design import CanonicalMorrisDesign
from eqasim_sa.core.methods.method import Position

CANONICAL_MORRIS_DOMAIN = b"eqasim-sa:design:canonical-morris:v3\0"
CANONICAL_MORRIS_SEED_DOMAIN = b"eqasim-sa:canonical-morris-seed:v1\0"
MAX_CANONICAL_MORRIS_CANDIDATES = 500
MAX_CANONICAL_MORRIS_DISTANCE_TERMS = 50_000_000
# SALib draws the grid as floats: at 1024 levels, their distance to the grid stays
# about ten times below the tolerance of ``morris_unit_trajectories``. Well beyond,
# whether a sample is accepted depends on the seed.
MAX_CANONICAL_MORRIS_LEVELS = 1024


def is_morris_levels(value: object) -> bool:
    """The step is half of the grid: the levels are even."""

    return (
        type(value) is int
        and 4 <= value <= MAX_CANONICAL_MORRIS_LEVELS
        and not value % 2
    )


def is_morris_trajectories(value: object) -> bool:
    return type(value) is int and value >= 2


def is_morris_candidates(value: object, trajectories: int) -> bool:
    """SALib selects ``trajectories`` among more candidates."""

    return type(value) is int and (
        trajectories < value <= MAX_CANONICAL_MORRIS_CANDIDATES
    )


def validate_canonical_morris_bootstrap_work(
    bootstrap_resamples: int,
    factors: int,
    trajectories: int,
    replications: int,
    checkpoints: tuple[int, ...] | list[int],
) -> None:
    """Reject canonical Morris bootstrap workloads above the safe cap."""

    pairwise_rankings = factors * (factors - 1) // 2
    work = bootstrap_resamples * len(checkpoints) * (
        factors * trajectories * replications
        + factors * factors
        + pairwise_rankings
    )
    if work > MAX_BOOTSTRAP_WORK_CELLS:
        raise ValueError(
            "canonical Morris bootstrap work exceeds the operational safe cap of "
            f"{MAX_BOOTSTRAP_WORK_CELLS} work cells"
        )


def canonical_morris_distance_terms(
    dimensions: int, candidates: int, trajectories: int
) -> int:
    """Count distance terms required by candidate selection."""

    pair_distances = candidates * (candidates - 1) // 2
    greedy_distances = sum(
        (candidates - selected) * selected
        for selected in range(2, trajectories)
    )
    return (pair_distances + greedy_distances) * dimensions * (dimensions + 1) ** 2


def _discrete_uniform_generalized_inverse_index(
    support_length: int, levels: int, grid_index: int
) -> int:
    if grid_index == 0:
        return 0
    return min(
        (support_length * grid_index - 1) // (levels - 1),
        support_length - 1,
    )


def _canonical_replication_seed(
    design_seed: int,
    base_seed: int,
    trajectory_id: str,
    replication_index: int,
) -> int:
    preimage = {
        "baseSeed": base_seed,
        "designSeed": design_seed,
        "replicationIndex": replication_index,
        "trajectoryId": trajectory_id,
        "version": 1,
    }
    unsigned = int.from_bytes(
        hashlib.sha256(CANONICAL_MORRIS_SEED_DOMAIN + _json(preimage)).digest()[:8],
        "big",
    )
    return unsigned if unsigned < 2**63 else unsigned - 2**64


class SeedCollision(RuntimeError):
    """Two blocks derive the same replication seed."""


class UnchangedStep(ValueError):
    """A step of a trajectory does not change exactly one value of the supports."""


@dataclass(frozen=True)
class CanonicalMorrisDefinition:
    """What draws the positions, and what their ``designId`` binds.

    ``design`` is the sealed design as it stands. ``selected`` holds the
    identifier and the unit matrix of each trajectory. They come from SALib and
    not from ``design``, which repeats them; choosing them may be long, so it is
    done once, before the positions.
    """

    design: dict
    selected: list[tuple[str, list[list[int]]]]

    @property
    def names(self) -> tuple[str, ...]:
        """The sorted factors."""

        return tuple(factor["name"] for factor in self.design["factors"])


def _selected_trajectories(
    names: tuple[str, ...], *, candidates: int, trajectories: int, levels: int, seed: int
) -> list[tuple[str, list[list[int]]]]:
    """The identifier and the unit matrix of each trajectory that SALib selects."""

    # Not at the top: the registry of the methods must not load SALib.
    from eqasim_sa.core.sensitivity import morris_unit_trajectories

    matrices = morris_unit_trajectories(
        names,
        candidate_trajectories=candidates,
        selected_trajectories=trajectories,
        levels=levels,
        seed=seed,
    )
    return [
        (
            hashlib.sha256(
                CANONICAL_MORRIS_DOMAIN
                + _json({"matrix": matrix, "selectedIndex": index})
            ).hexdigest(),
            matrix,
        )
        for index, matrix in enumerate(matrices)
    ]


def _canonical_definition(
    design: CanonicalMorrisDesign, names: tuple[str, ...]
) -> tuple[dict, list[tuple[str, list[list[int]]]]]:
    from eqasim_sa.core.sensitivity import morris_engine_descriptor

    candidate_definition = {
        "designSeed": design.design_seed,
        "factors": [
            {
                "name": name,
                "support": design.factors[name],
                "distribution": design.distributions[name],
            }
            for name in names
        ],
        "levels": design.levels,
        "candidateTrajectories": design.candidate_trajectories,
    }
    selected = _selected_trajectories(
        names,
        candidates=design.candidate_trajectories,
        trajectories=design.trajectories,
        levels=design.levels,
        seed=design.design_seed,
    )
    definition = {
        "bootstrapResamples": design.bootstrap_resamples,
        "candidateDefinition": candidate_definition,
        "confidenceLevel": design.confidence_level,
        "convergenceCheckpoints": list(design.convergence_checkpoints),
        "delta": {"numerator": design.levels // 2, "denominator": design.levels - 1},
        "distributions": [
            {"name": name, **design.distributions[name]} for name in names
        ],
        "factors": [
            {"name": name, "support": design.factors[name]} for name in names
        ],
        "inverseCdfMap": "discrete-uniform-generalized-inverse-v1",
        "numericalEngine": morris_engine_descriptor(
            sample_size=design.candidate_trajectories,
            sample_seed=design.design_seed,
            levels=design.levels,
            selected_trajectories=design.trajectories,
        ),
        "p": design.levels,
        "replicationBaseSeeds": list(design.seeds),
        "scientificContract": design.scientific_contract,
        "screeningTopK": design.screening_top_k,
        "seedDerivation": {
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
        },
        "selectedTrajectories": [
            {"matrix": matrix, "trajectoryId": identity}
            for identity, matrix in selected
        ],
        "trajectories": design.trajectories,
    }
    return definition, selected


def _canonical_morris_positions(
    definition: CanonicalMorrisDefinition,
) -> Iterator[Position]:
    """Each trajectory, once per replication seed. Planning and analysis both
    draw the positions here."""

    design, names = definition.design, definition.names
    supports = [factor["support"] for factor in design["factors"]]
    design_seed = design["candidateDefinition"]["designSeed"]
    actual_seeds = set()
    for trajectory, (trajectory_id, matrix) in enumerate(definition.selected):
        mapped = [
            tuple(
                support[
                    _discrete_uniform_generalized_inverse_index(
                        len(support), design["p"], grid_index
                    )
                ]
                for support, grid_index in zip(supports, point)
            )
            for point in matrix
        ]
        for rank in range(1, len(mapped)):
            changed = [
                index
                for index, (before, after) in enumerate(zip(mapped[rank - 1], mapped[rank]))
                if before != after
            ]
            if len(changed) != 1:
                raise UnchangedStep(
                    "canonical Morris mapped step endpoints must differ in exactly one factor"
                )
        for replication, base_seed in enumerate(design["replicationBaseSeeds"]):
            seed = _canonical_replication_seed(
                design_seed, base_seed, trajectory_id, replication
            )
            if seed in actual_seeds:
                raise SeedCollision("canonical Morris derived seed collision between blocks")
            actual_seeds.add(seed)
            for rank, values in enumerate(mapped):
                role = trajectory_role(
                    trajectory,
                    rank,
                    names[changed_factor(matrix, rank)] if rank else None,
                )
                yield Position(
                    values,
                    seed,
                    role,
                    {"design": design, "replicationIndex": replication, "role": role},
                )


def changed_factor(matrix: list[list[int]], rank: int) -> int:
    """Return the factor index changed at a trajectory step."""

    return next(
        index
        for index, (before, after) in enumerate(zip(matrix[rank - 1], matrix[rank]))
        if before != after
    )
