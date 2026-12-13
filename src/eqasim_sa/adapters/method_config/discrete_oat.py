"""The settings of ``discrete_oat``."""

from dataclasses import dataclass

from eqasim_sa.adapters.method_config.common import (
    MethodConfig,
    check_complete_campaign,
    yaml_path,
)
from eqasim_sa.core.charter import AnalysisCharter, CharterStatus
from eqasim_sa.core.methods.design import DiscreteOATDesign
from eqasim_sa.core.methods.discrete_oat import (
    DiscreteOATOptions,
    design_limits,
    experiment_limits,
    option_limits,
)
from eqasim_sa.core.methods.discrete_oat_plan import validate_discrete_oat_values

EXPERIMENT_KEYS = ("method", "seeds", "trajectories", "design_seed")
ANALYSIS_KEYS = ("completeness_threshold",)
CHARTER_STATUS = CharterStatus.DEMONSTRATION
STRUCTURED_FACTORS = False


@dataclass(frozen=True)
class DiscreteOATExperiment:
    trajectories: int
    design_seed: int


Config = MethodConfig[DiscreteOATExperiment, DiscreteOATOptions]


def parse(experiment: dict, analysis: dict) -> Config:
    with yaml_path("experiment."):
        experiment_limits(experiment)
    check_complete_campaign("discrete_oat", "adjacent OAT", analysis)
    option_limits(analysis)
    return MethodConfig(
        DiscreteOATExperiment(experiment["trajectories"], experiment["design_seed"]),
        DiscreteOATOptions(),
    )


def check_values(name: str, values: list) -> None:
    validate_discrete_oat_values(name, values)


def check_design(config: Config, factors: dict[str, list], seeds: list[int]) -> None:
    with yaml_path("experiment."):
        design_limits(config.experiment.trajectories, factors.values())


def check_charter(config: Config, charter: AnalysisCharter, seeds: list[int]) -> None:
    """A demonstration charter has nothing more to check."""


def design(common: dict, config: Config) -> DiscreteOATDesign:
    return DiscreteOATDesign(**common, **vars(config.experiment))
