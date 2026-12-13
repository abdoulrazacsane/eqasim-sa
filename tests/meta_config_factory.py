"""A real ``MetaConfig`` with valid values, for the tests that read no file."""

import os
from dataclasses import replace
from pathlib import Path

import pytest

from eqasim_sa.adapters import planned_campaign
from eqasim_sa.adapters.meta_config import Execution, MetaConfig, SlurmResources
from eqasim_sa.adapters.method_config.canonical_morris import (
    CanonicalMorrisExperiment,
)
from eqasim_sa.adapters.method_config.common import MethodConfig
from eqasim_sa.adapters.method_config.discrete_oat import DiscreteOATExperiment
from eqasim_sa.adapters.method_config.grid import GridExperiment
from eqasim_sa.adapters.method_config.multiscramble_sobol import (
    MultiScrambleSobolExperiment,
)
from eqasim_sa.adapters.method_config.sobol import SobolExperiment
from eqasim_sa.core.charter import DemonstrationCharter, ScientificCharter
from eqasim_sa.core.indicators import OutputDeclaration
from eqasim_sa.core.methods.canonical_morris import CanonicalMorrisOptions
from eqasim_sa.core.methods.discrete_oat import DiscreteOATOptions
from eqasim_sa.core.methods.grid import GridOptions
from eqasim_sa.core.methods.multiscramble_sobol import MultiScrambleSobolOptions
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.methods.sobol import SobolOptions
from eqasim_sa.core.software_identity import read_software_identity
from tests.provenance_helpers import context_hash, scientific_context_descriptor
from tests.test_charter import _load_scientific


# Absolute, as the loader gives them; nothing exists there.
ABSENT = Path(os.path.abspath("absent-study"))

METHOD_SETTINGS = {
    "grid": MethodConfig(GridExperiment(), GridOptions()),
    "discrete_oat": MethodConfig(DiscreteOATExperiment(2, 7), DiscreteOATOptions()),
    "canonical_morris": MethodConfig(
        CanonicalMorrisExperiment(4, 3, 8, 7),
        CanonicalMorrisOptions(101, 0.95, (2, 3), 2),
    ),
    "sobol": MethodConfig(SobolExperiment(2, 7), SobolOptions(999, 0.95)),
    "multiscramble_sobol": MethodConfig(
        MultiScrambleSobolExperiment((2, 4), (16, 20, 21, 27)),
        MultiScrambleSobolOptions(0.95),
    ),
}


def execution(**changes: object) -> Execution:
    """The execution of one local worker, with ``changes``."""

    return replace(
        Execution(
            backend="local",
            workers=1,
            processes=1,
            scratch=ABSENT / "scratch",
            invocation=("spy",),
            overrides={},
            slurm=SlurmResources(),
            data_path=None,
        ),
        **changes,  # type: ignore[arg-type]
    )


def meta_config(**changes: object) -> MetaConfig:
    """A grid of two runs without execution, with ``changes``.

    ``context_hash`` follows a ``context_descriptor`` given alone, and the settings
    and the role of the seed follow the ``method``.
    """

    method = str(changes.setdefault("method", "grid"))
    changes.setdefault("method_config", METHOD_SETTINGS[method])
    # As the loader does for a method that accepts both roles.
    changes.setdefault("seed_role", METHODS[method].seed_role or "replication")

    descriptor = changes.setdefault(
        "context_descriptor", scientific_context_descriptor()
    )
    changes.setdefault("context_hash", context_hash(descriptor))  # type: ignore[arg-type]
    return replace(
        MetaConfig(
            campaign="demo",
            campaign_root=ABSENT / "campaign",
            model_config=ABSENT / "model" / "config.yml",
            model_root=ABSENT / "model",
            data_manifest=ABSENT / "manifest.json",
            factors={"rate": [0, 1]},
            distributions={},
            charter=DemonstrationCharter(),
            seeds=(1,),
            seed_role="replication",
            method="grid",
            method_config=METHOD_SETTINGS["grid"],
            completeness_threshold=1.0,
            context_descriptor={},
            context_hash="",
            meta_config_sha256="d" * 64,
            model_document={
                "run": ["synthesis.output", "analysis.synthesis.population"],
                "config": {"rate": 0, "sampling_rate": 1},
            },
            model_bytes=b"config: {}\n",
            execution=None,
            calibration_meta_configs=(),
            control_states=(),
            outputs={"persons": OutputDeclaration("{prefix}persons.csv", ";")},
            indicators=(),
            software_identity=read_software_identity(),
            model_source_exclusions=(),
        ),
        **changes,  # type: ignore[arg-type]
    )


def loads(monkeypatch: pytest.MonkeyPatch, meta: MetaConfig) -> None:
    """Make every configuration file give ``meta``."""

    monkeypatch.setattr(
        planned_campaign, "load_meta_config", lambda path, **options: meta
    )


def scientific_charter(folder: Path) -> ScientificCharter:
    """The charter of a scientific configuration, written in the new ``folder``."""

    folder.mkdir()
    charter = _load_scientific(folder).charter
    assert isinstance(charter, ScientificCharter)
    return charter
