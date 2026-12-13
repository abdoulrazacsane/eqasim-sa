"""The settings of ``multiscramble_sobol``.

``seeds_provenance`` is not one of them: the loader makes it the provenance of the
distribution of the seeds.
"""

from dataclasses import dataclass

from eqasim_sa.adapters.method_config.common import (
    MethodConfig,
    check_complete_campaign,
    check_distinct_values,
    yaml_path,
)
from eqasim_sa.core.charter import (
    AnalysisCharter,
    CharterStatus,
    FiniteSeedFactorStochastic,
    validate_scientific_stopping,
)
from eqasim_sa.core.methods.common import as_tuple
from eqasim_sa.core.methods.design import MultiScrambleSobolDesign
from eqasim_sa.core.methods.multiscramble_sobol import (
    MultiScrambleSobolOptions,
    design_limits,
    experiment_limits,
    option_limits,
)
from eqasim_sa.core.methods.multiscramble_sobol_plan import check_practical_tolerance

EXPERIMENT_KEYS = (
    "method",
    "seeds",
    "base_sample_sizes",
    "scramble_seeds",
    "seeds_provenance",
)
ANALYSIS_KEYS = ("completeness_threshold", "confidence_level")
CHARTER_STATUS = CharterStatus.SCIENTIFIC
STRUCTURED_FACTORS = True


@dataclass(frozen=True)
class MultiScrambleSobolExperiment:
    base_sample_sizes: tuple[int, ...]
    scramble_seeds: tuple[int, ...]


Config = MethodConfig[MultiScrambleSobolExperiment, MultiScrambleSobolOptions]


def parse(experiment: dict, analysis: dict) -> Config:
    settings = {
        name: as_tuple(experiment[name])
        for name in ("base_sample_sizes", "scramble_seeds")
    }
    with yaml_path("experiment."):
        experiment_limits(settings)
    check_complete_campaign("multiscramble_sobol", "multi-scramble Sobol", analysis)
    with yaml_path("analysis."):
        option_limits(analysis)
    return MethodConfig(
        MultiScrambleSobolExperiment(**settings),
        MultiScrambleSobolOptions(analysis["confidence_level"]),
    )


def check_values(name: str, values: list) -> None:
    check_distinct_values(name, values)


def check_design(config: Config, factors: dict[str, list], seeds: list[int]) -> None:
    experiment = config.experiment
    design_limits(
        experiment.base_sample_sizes, len(experiment.scramble_seeds), len(factors) + 1
    )


def check_charter(config: Config, charter: AnalysisCharter, seeds: list[int]) -> None:
    if not isinstance(charter.stochastic, FiniteSeedFactorStochastic):
        raise ValueError(
            "multiscramble_sobol requires stochastic.target finite_seed_factor"
        )
    decision = charter.decision
    if decision.objective.value not in {"fp", "ff"}:
        raise ValueError("multiscramble_sobol requires sensitivity objective fp or ff")
    if charter.dependence.kind.value != "independent":
        raise ValueError("multiscramble_sobol requires independent parameter dependence")
    check_practical_tolerance(decision.objective.value, decision.practical_tolerance)
    validate_scientific_stopping(
        "multiscramble_sobol",
        charter.stopping,
        len(config.experiment.base_sample_sizes),
    )


def design(common: dict, config: Config) -> MultiScrambleSobolDesign:
    return MultiScrambleSobolDesign(
        **common, **vars(config.experiment), **vars(config.options)
    )
