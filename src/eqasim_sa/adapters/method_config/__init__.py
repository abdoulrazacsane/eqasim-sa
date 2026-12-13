"""The settings of each method in a configuration: their keys and their parsing.

The numeric limits are those of the methods, in ``core/methods``. Here their
messages receive the YAML path of the setting.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Protocol

from eqasim_sa.adapters.method_config import (
    canonical_morris,
    discrete_oat,
    grid,
    multiscramble_sobol,
    sobol,
)
from eqasim_sa.adapters.method_config.common import MethodConfig
from eqasim_sa.core.charter import AnalysisCharter, CharterStatus
from eqasim_sa.core.plan import Design


class MethodSettings(Protocol):
    """What a module of this package provides. ``load_meta_config`` calls the
    functions in this order, each as soon as it knows their arguments."""

    EXPERIMENT_KEYS: tuple[str, ...]  # all required, in the order of the message
    ANALYSIS_KEYS: tuple[str, ...]  # the same, ``completeness_threshold`` included
    CHARTER_STATUS: CharterStatus | None  # ``None``: checked with the design
    STRUCTURED_FACTORS: bool

    def parse(self, experiment: dict, analysis: dict) -> MethodConfig:
        """Check the settings that depend on nothing else, before any file of the
        model is read. Both sections have their exact keys."""

    def check_values(self, name: str, values: list) -> None:
        """Check the values of one factor."""

    def check_design(
        self, config: MethodConfig, factors: dict[str, list], seeds: list[int]
    ) -> None:
        """Check the settings against the factors and the seeds."""

    def check_charter(
        self, config: MethodConfig, charter: AnalysisCharter, seeds: list[int]
    ) -> None:
        """Check what the method requires of the charter."""

    def design(self, common: dict, config: MethodConfig) -> Design:
        """The design; ``common`` holds the arguments that the settings do not
        give, for a scientific method its distributions and contract included."""


# In the order of the message that lists the methods.
METHOD_CONFIGS: Mapping[str, MethodSettings] = MappingProxyType(
    {
        "grid": grid,
        "discrete_oat": discrete_oat,
        "canonical_morris": canonical_morris,
        "sobol": sobol,
        "multiscramble_sobol": multiscramble_sobol,
    }
)
