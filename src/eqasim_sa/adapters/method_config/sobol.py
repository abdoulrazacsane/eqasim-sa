"""The settings of ``sobol``."""

from dataclasses import dataclass

from eqasim_sa.adapters.method_config.common import (
    MethodConfig,
    check_complete_campaign,
    check_distinct_values,
    yaml_path,
)
from eqasim_sa.core.charter import AnalysisCharter, CharterStatus
from eqasim_sa.core.methods.design import SobolDesign
from eqasim_sa.core.methods.sobol import (
    SobolOptions,
    design_limits,
    experiment_limits,
    option_limits,
)
from eqasim_sa.core.methods.sobol_plan import validate_sobol_bootstrap_work

EXPERIMENT_KEYS = ("method", "seeds", "base_sample_size", "design_seed")
ANALYSIS_KEYS = ("bootstrap_resamples", "completeness_threshold", "confidence_level")
CHARTER_STATUS = CharterStatus.DEMONSTRATION
STRUCTURED_FACTORS = True


@dataclass(frozen=True)
class SobolExperiment:
    base_sample_size: int
    design_seed: int


Config = MethodConfig[SobolExperiment, SobolOptions]


def parse(experiment: dict, analysis: dict) -> Config:
    with yaml_path("experiment."):
        experiment_limits(experiment)
    check_complete_campaign("sobol", "Sobol", analysis)
    with yaml_path("analysis.", bootstrap_resamples="analysis sobol "):
        option_limits(analysis)
    return MethodConfig(
        SobolExperiment(experiment["base_sample_size"], experiment["design_seed"]),
        SobolOptions(analysis["bootstrap_resamples"], analysis["confidence_level"]),
    )


def check_values(name: str, values: list) -> None:
    check_distinct_values(name, values)


def check_design(config: Config, factors: dict[str, list], seeds: list[int]) -> None:
    size, dimensions = config.experiment.base_sample_size, len(factors) + 1
    design_limits(size, dimensions)
    validate_sobol_bootstrap_work(config.options.bootstrap_resamples, size, dimensions)


def check_charter(config: Config, charter: AnalysisCharter, seeds: list[int]) -> None:
    """A demonstration charter has nothing more to check."""


def design(common: dict, config: Config) -> SobolDesign:
    return SobolDesign(**common, **vars(config.experiment))
