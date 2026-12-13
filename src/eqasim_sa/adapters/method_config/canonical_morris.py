"""The settings of ``canonical_morris``."""

from dataclasses import dataclass

from eqasim_sa.adapters.method_config.common import (
    MethodConfig,
    check_complete_campaign,
    check_distinct_values,
    yaml_path,
)
from eqasim_sa.core.charter import (
    AllocationPhase,
    AnalysisCharter,
    CharterStatus,
    ConditionalMeanStochastic,
    validate_scientific_stopping,
)
from eqasim_sa.core.methods.canonical_morris import (
    CanonicalMorrisOptions,
    design_limits,
    experiment_limits,
    option_limits,
    replication_limits,
)
from eqasim_sa.core.methods.common import as_tuple
from eqasim_sa.core.methods.design import CanonicalMorrisDesign

EXPERIMENT_KEYS = (
    "method",
    "seeds",
    "levels",
    "trajectories",
    "candidate_trajectories",
    "design_seed",
)
ANALYSIS_KEYS = (
    "bootstrap_resamples",
    "completeness_threshold",
    "confidence_level",
    "convergence_checkpoints",
    "screening_top_k",
)
CHARTER_STATUS = CharterStatus.SCIENTIFIC
STRUCTURED_FACTORS = False


@dataclass(frozen=True)
class CanonicalMorrisExperiment:
    levels: int
    trajectories: int
    candidate_trajectories: int
    design_seed: int


Config = MethodConfig[CanonicalMorrisExperiment, CanonicalMorrisOptions]


def parse(experiment: dict, analysis: dict) -> Config:
    with yaml_path("experiment."):
        experiment_limits(experiment)
    check_complete_campaign("canonical_morris", "canonical Morris", analysis)
    checkpoints = as_tuple(analysis["convergence_checkpoints"])
    with yaml_path("analysis.", bootstrap_resamples="analysis canonical_morris "):
        # Without ``screening_top_k``: ``check_design`` checks it.
        option_limits(
            {
                "bootstrap_resamples": analysis["bootstrap_resamples"],
                "confidence_level": analysis["confidence_level"],
                "convergence_checkpoints": checkpoints,
                "trajectories": experiment["trajectories"],
            }
        )
    return MethodConfig(
        CanonicalMorrisExperiment(
            experiment["levels"],
            experiment["trajectories"],
            experiment["candidate_trajectories"],
            experiment["design_seed"],
        ),
        CanonicalMorrisOptions(
            analysis["bootstrap_resamples"],
            analysis["confidence_level"],
            checkpoints,
            analysis["screening_top_k"],
        ),
    )


def check_values(name: str, values: list) -> None:
    check_distinct_values(name, values)


def check_design(config: Config, factors: dict[str, list], seeds: list[int]) -> None:
    values = {**vars(config.experiment), **vars(config.options)}
    with yaml_path("experiment.", screening_top_k="analysis."):
        design_limits(values, len(factors), len(seeds))


def check_charter(config: Config, charter: AnalysisCharter, seeds: list[int]) -> None:
    if not isinstance(charter.stochastic, ConditionalMeanStochastic):
        raise ValueError("canonical_morris requires stochastic.target conditional_mean")
    allocation = charter.stochastic.allocation
    replication_limits(
        len(seeds),
        pilot=allocation.phase is AllocationPhase.PILOT,
        minimum=allocation.minimum_replications,
        selected=allocation.selected_replications,
    )
    if charter.decision.objective.value != "screening":
        raise ValueError("canonical_morris requires sensitivity objective screening")
    if charter.dependence.kind.value != "independent":
        raise ValueError("canonical_morris requires independent parameter dependence")
    validate_scientific_stopping(
        "canonical_morris",
        charter.stopping,
        len(config.options.convergence_checkpoints),
    )


def design(common: dict, config: Config) -> CanonicalMorrisDesign:
    return CanonicalMorrisDesign(
        **common, **vars(config.experiment), **vars(config.options)
    )
