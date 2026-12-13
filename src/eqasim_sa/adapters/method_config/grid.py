"""The settings of ``grid``: it has none."""

from dataclasses import dataclass

from eqasim_sa.adapters.method_config.common import MethodConfig
from eqasim_sa.core.charter import AnalysisCharter
from eqasim_sa.core.methods.design import GridDesign
from eqasim_sa.core.methods.grid import GridOptions, experiment_limits, option_limits

EXPERIMENT_KEYS = ("method", "seeds")
ANALYSIS_KEYS = ("completeness_threshold",)
CHARTER_STATUS = None
STRUCTURED_FACTORS = True


@dataclass(frozen=True)
class GridExperiment:
    """A grid has no setting besides its factors and seeds."""


Config = MethodConfig[GridExperiment, GridOptions]


def parse(experiment: dict, analysis: dict) -> Config:
    experiment_limits(experiment)
    option_limits(analysis)
    return MethodConfig(GridExperiment(), GridOptions())


def check_values(name: str, values: list) -> None:
    """The checks of the plan are enough for a grid."""


def check_design(config: Config, factors: dict[str, list], seeds: list[int]) -> None:
    """A grid takes any factors and seeds."""


def check_charter(config: Config, charter: AnalysisCharter, seeds: list[int]) -> None:
    """A grid requires nothing of its charter."""


def design(common: dict, config: Config) -> GridDesign:
    return GridDesign(**common)
