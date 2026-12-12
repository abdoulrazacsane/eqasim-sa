"""The design of each method: what a campaign plans, before it is sealed."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from eqasim_sa.core.indicators import OutputDeclaration


@dataclass(frozen=True)
class GridDesign:
    """Cartesian demonstration design over factor supports and seeds."""

    base_config: dict
    factors: dict[str, list]
    seeds: tuple[int, ...]
    context_hash: str
    context_descriptor: dict
    campaign_root: Path
    method: str = "grid"
    structured_factors: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    outputs: Mapping[str, OutputDeclaration] = field(default_factory=dict)


@dataclass(frozen=True)
class DiscreteOATDesign:
    """Adjacent-level one-at-a-time demonstration design."""

    base_config: dict
    factors: dict[str, list]
    seeds: tuple[int, ...]
    context_hash: str
    context_descriptor: dict
    campaign_root: Path
    trajectories: int
    design_seed: int
    method: str = "discrete_oat"
    structured_factors: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    outputs: Mapping[str, OutputDeclaration] = field(default_factory=dict)


@dataclass(frozen=True)
class CanonicalMorrisDesign:
    """Scientific Morris screening design with replication metadata."""

    base_config: dict
    factors: dict[str, list]
    seeds: tuple[int, ...]
    context_hash: str
    context_descriptor: dict
    campaign_root: Path
    trajectories: int
    levels: int
    candidate_trajectories: int
    design_seed: int
    distributions: dict[str, dict]
    scientific_contract: dict
    bootstrap_resamples: int
    confidence_level: float
    convergence_checkpoints: tuple[int, ...]
    screening_top_k: int
    method: str = "canonical_morris"
    structured_factors: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    outputs: Mapping[str, OutputDeclaration] = field(default_factory=dict)


@dataclass(frozen=True)
class SobolDesign:
    """Single-scramble Sobol demonstration design."""

    base_config: dict
    factors: dict[str, list]
    seeds: tuple[int, ...]
    context_hash: str
    context_descriptor: dict
    campaign_root: Path
    base_sample_size: int
    design_seed: int
    method: str = "sobol"
    structured_factors: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    outputs: Mapping[str, OutputDeclaration] = field(default_factory=dict)


@dataclass(frozen=True)
class MultiScrambleSobolDesign:
    """Scientific Sobol design across independent declared QMC scrambles."""

    base_config: dict
    factors: dict[str, list]
    seeds: tuple[int, ...]
    context_hash: str
    context_descriptor: dict
    campaign_root: Path
    base_sample_sizes: tuple[int, ...]
    scramble_seeds: tuple[int, ...]
    distributions: dict[str, dict]
    scientific_contract: dict
    confidence_level: float
    method: str = "multiscramble_sobol"
    structured_factors: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    outputs: Mapping[str, OutputDeclaration] = field(default_factory=dict)
