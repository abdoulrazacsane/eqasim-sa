"""Plan generation and contract validation for replicated-scramble Sobol."""

import math
from collections.abc import Iterator
from dataclasses import dataclass

from eqasim_sa.core.charter import validate_scientific_contract
from eqasim_sa.core.methods.common import MAX_PLAN_CELLS, MAX_PLAN_POSITIONS
from eqasim_sa.core.methods.design import MultiScrambleSobolDesign
from eqasim_sa.core.methods.method import Position
from eqasim_sa.core.methods.sobol_plan import validate_sobol_effective_hybrid_contrasts

MULTISCRAMBLE_SOBOL_DOMAIN = b"eqasim-sa:design:multiscramble-sobol:v3\0"
MAX_MULTISCRAMBLE_DESIGN_POSITIONS = MAX_PLAN_POSITIONS
MAX_MULTISCRAMBLE_TABLE_CELLS = MAX_PLAN_CELLS


def check_practical_tolerance(objective: str, tolerance: float | None) -> None:
    """The tolerance of factor fixing is a share of the output variance."""

    if objective == "ff" and tolerance is not None and tolerance > 1:
        raise ValueError(
            "multiscramble_sobol practical_tolerance must be a dimensionless "
            "total-order variance-share tolerance in [0,1]"
        )


def validate_multiscramble_scientific_contract(
    contract: dict,
    factors: dict[str, list],
    distributions: dict,
) -> None:
    """Validate the FP/FF and finite-seed contract for multi-scramble Sobol."""

    validate_scientific_contract(
        contract,
        factors,
        distributions,
        allowed_objectives=frozenset({"fp", "ff"}),
    )
    if contract["charter"]["stochastic"]["target"] != "finite_seed_factor":
        raise ValueError(
            "multi-scramble Sobol scientific_contract requires finite_seed_factor"
        )
    decision = contract["charter"]["decision"]
    check_practical_tolerance(decision["objective"], decision["practical_tolerance"])


def _multiscramble_definition(
    design: MultiScrambleSobolDesign, names: tuple[str, ...]
) -> dict:
    # Not at the top: the registry of the methods must not load SALib.
    from eqasim_sa.core.sensitivity import multiscramble_engine_descriptor

    domains = {**design.factors, "seed": list(design.seeds)}
    definition = {
        "baseSampleSizes": list(design.base_sample_sizes),
        "confidenceLevel": design.confidence_level,
        "factors": [
            {
                "name": name,
                "support": domains[name],
                "distribution": design.distributions[name],
            }
            for name in names
        ],
        "mapping": "equal-width-v1",
        "maximumBaseSampleSize": design.base_sample_sizes[-1],
        "numericalEngine": multiscramble_engine_descriptor(
            sample_size=design.base_sample_sizes[-1],
            sample_seeds=design.scramble_seeds,
        ),
        "saltelliEstimator": "symmetric-forward-reverse-salib-v1",
        "scientificContract": design.scientific_contract,
        "scrambleSeeds": list(design.scramble_seeds),
    }
    if design.structured_factors:
        definition["structuredFactors"] = design.structured_factors
    return definition


class DuplicateRoles(RuntimeError):
    """SALib gave the same role to two positions of one scramble."""


@dataclass(frozen=True)
class MultiScrambleSobolDefinition:
    """What draws the positions, and what their ``designId`` binds.

    ``design`` is the sealed design as it stands, ``structuredFactors`` included:
    unlike the one of ``sobol``, this ``designId`` binds the configurations.
    """

    design: dict

    @property
    def names(self) -> tuple[str, ...]:
        """The sorted factors, the special factor ``seed`` included."""

        return tuple(factor["name"] for factor in self.design["factors"])


def _multiscramble_sobol_positions(
    definition: MultiScrambleSobolDefinition,
) -> Iterator[Position]:
    """The positions of each scramble, drawn from its own seed. Planning and
    analysis both draw them here."""

    # Not at the top: the registry of the methods must not load SALib.
    from eqasim_sa.core.sensitivity import sobol_unit_positions

    design, names = definition.design, definition.names
    supports = [factor["support"] for factor in design["factors"]]
    sizes = design["baseSampleSizes"]
    seed = names.index("seed")
    for scramble, scramble_seed in enumerate(design["scrambleSeeds"]):
        positions = [
            (
                role,
                tuple(
                    support[math.floor(value * len(support))]
                    for support, value in zip(supports, point)
                ),
            )
            for role, point in sobol_unit_positions(names, sizes[-1], scramble_seed)
        ]
        by_role = dict(positions)
        if len(by_role) != len(positions):
            raise DuplicateRoles("SALib returned duplicate multi-scramble Sobol roles")
        pairs = [
            by_role[f"A:row:{row}"] + by_role[f"B:row:{row}"]
            for row in range(sizes[-1])
        ]
        for checkpoint in sizes:
            try:
                validate_sobol_effective_hybrid_contrasts(pairs[:checkpoint], names)
            except ValueError as error:
                raise ValueError(
                    f"multi-scramble Sobol scramble {scramble}, checkpoint {checkpoint}: {error}"
                ) from error
        for role, values in positions:
            sealed_role = f"scramble:{scramble}:{role}"
            yield Position(
                (*values[:seed], *values[seed + 1 :]),
                values[seed],
                sealed_role,
                {"design": design, "role": sealed_role},
            )
