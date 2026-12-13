"""Open a planned campaign: configuration, design, sealed plan and runs."""

import hashlib
import os
from enum import Enum
from functools import cached_property
from pathlib import Path

from eqasim_sa.adapters.campaign_design import _design
from eqasim_sa.adapters.execution_seal import current_machine_identity
from eqasim_sa.adapters.meta_config import MetaConfig, load_meta_config
from eqasim_sa.core.campaign_snapshot import CampaignSnapshot
from eqasim_sa.core.context_identity import ExecutionContextIdentity
from eqasim_sa.core.plan import Design, load_run_specs, settle_plan
from eqasim_sa.core.run import RunSpec, pending_run_specs, require_same_machine
from eqasim_sa.ports.simulator import ExecutionEvidence


class Use(Enum):
    """What a campaign is opened for: it decides how its configuration is read."""

    PLAN = "plan"
    RUN = "run"
    WORKER = "worker"
    INSPECT = "inspect"
    ANALYZE = "analyze"


_LOADER_OPTIONS: dict[Use, dict[str, bool]] = {
    # ``check`` names all the unknown factors itself.
    Use.INSPECT: {"validate_factors": False},
    # What the plan sealed is analyzed, possibly where eqasim never ran.
    Use.ANALYZE: {"verify_data": False, "use_sealed_plan": True},
}


class PlannedCampaign:
    """A configuration and what its sealed plan says.

    Only the configuration is read by ``open``. The rest is read when it is first
    asked for, so that each command keeps its own order of refusals, and once per
    object. Build another object to read the plan again after it may have changed.
    """

    def __init__(
        self, meta: MetaConfig, path: Path, deadline: float | None = None
    ) -> None:
        self.meta = meta
        self.path = path
        self._deadline = deadline

    @classmethod
    def open(
        cls, path: Path, use: Use, deadline: float | None = None
    ) -> "PlannedCampaign":
        """Read the configuration at ``path`` with the options of ``use``."""

        if use is not Use.RUN:
            options = _LOADER_OPTIONS.get(use, {})
            return cls(
                load_meta_config(path, deadline=deadline, **options), path, deadline
            )
        try:
            source = path.resolve(strict=True)
        except FileNotFoundError:
            raise FileNotFoundError(f"meta-config not found: {path}") from None
        content = source.read_bytes()
        meta = load_meta_config(source, deadline=deadline)
        # The loader may have read other bytes, replaced since by the first ones.
        if (
            source.read_bytes() != content
            or hashlib.sha256(content).hexdigest() != meta.meta_config_sha256
        ):
            raise RuntimeError("meta-config changed while preparing execution")
        return cls(meta, source, deadline)

    @cached_property
    def design(self) -> Design:
        """The design that the configuration describes."""

        return _design(self.meta)

    @cached_property
    def _specs(self) -> tuple[RunSpec, ...]:
        return load_run_specs(
            self.meta.campaign_root / "plan.parquet", self.design, self.meta.campaign
        )

    @cached_property
    def completed(self) -> frozenset[str]:
        """Identifiers of the runs proved complete. Reads every archive."""

        return CampaignSnapshot.completed_specs(self.meta.campaign_root, self.specs())

    @cached_property
    def evidence(self) -> dict[str, ExecutionEvidence]:
        """Where each completed run was executed, for those that recorded it."""

        recorded = CampaignSnapshot.completed_evidence(
            self.meta.campaign_root, self.specs()
        )
        return {run_id: item for run_id, item in recorded.items() if item is not None}

    def specs(self) -> tuple[RunSpec, ...]:
        """The unique runs of the sealed plan, verified against the design."""

        return self._specs

    @property
    def plan_read(self) -> bool:
        """Whether ``specs`` has read the sealed plan, which it will not read again."""

        return "_specs" in self.__dict__

    def pending(self) -> tuple[RunSpec, ...]:
        """The runs that remain to be executed."""

        return pending_run_specs(self.meta.campaign_root, self.specs(), self.completed)

    def require_plan(self) -> None:
        """Refuse, with the next step, a campaign that has not been planned yet.

        An interrupted publication is finished here: that changes the state of
        ``plan.parquet``, which the callers capture afterwards.
        """

        if not os.path.lexists(self.meta.campaign_root / "plan.parquet"):
            raise ValueError(
                f"campaign {self.meta.campaign} has no plan yet: run plan first"
            )
        settle_plan(self.meta.campaign_root)

    def require_context(self) -> None:
        """Refuse a context hash that is not the one of the context descriptor."""

        try:
            ExecutionContextIdentity.from_descriptor(
                self.meta.context_descriptor
            ).require_sha256(self.meta.context_hash)
        except ValueError:
            raise ValueError("context descriptor does not match contextHash")

    def require_same_machine(self) -> None:
        """Refuse to resume runs executed on another machine."""

        if self.evidence:
            require_same_machine(
                self.evidence,
                current_machine_identity(self.meta, deadline=self._deadline),
            )
