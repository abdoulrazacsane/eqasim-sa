"""Estimate campaign resource needs from sealed campaign snapshots."""

import time
from pathlib import Path

from eqasim_sa.adapters.planned_campaign import PlannedCampaign, Use
from eqasim_sa.core.campaign_snapshot import CampaignSnapshot
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.plan import estimate_plan
from eqasim_sa.core.run import compute_run_id
from eqasim_sa.utils.filesystem import path_state


def _remaining(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError("static check time budget exhausted")


def _estimate_state(
    target: PlannedCampaign,
    calibration_paths: tuple[Path, ...],
    deadline: float | None = None,
    snapshot: list | None = None,
    captured: list | None = None,
) -> tuple[dict, int]:
    """Estimate ``target`` from its own runs and those of the calibrations.

    ``target`` must not have read its plan yet: it is verified here, between two
    looks at the state of the file.
    """

    if target.plan_read:
        raise RuntimeError("estimate requires a campaign that has not read its plan")
    target.require_plan()
    target_root = target.meta.campaign_root.resolve(strict=True)
    target_plan_state = None
    design_positions = 0
    observations: list[tuple[float, int, int]] = []
    target_durable = 0
    seen: set[Path] = set()
    calibration_names: list[str] = []
    calibrations = (
        PlannedCampaign.open(item, Use.PLAN, deadline) for item in calibration_paths
    )
    for campaign in (target, *calibrations):
        meta = campaign.meta
        _remaining(deadline)
        campaign.require_plan()
        if snapshot is not None:
            snapshot.extend(meta.control_states)
        root = meta.campaign_root.resolve(strict=True)
        if root in seen:
            continue
        seen.add(root)
        if root != target_root:
            calibration_names.append(meta.campaign)
        plan = root / "plan.parquet"
        try:
            plan_snapshot = CampaignSnapshot.inspect_plan(plan)
            plan_state = plan_snapshot.source.state
            campaign.specs()
            _remaining(deadline)
            campaign_snapshot = CampaignSnapshot.capture(
                root,
                plan,
                meta.campaign,
                inspected_plan=plan_snapshot,
            )
        except RuntimeError as error:
            if str(plan) in str(error):
                raise RuntimeError(f"plan mutated while estimating {plan}") from error
            raise RuntimeError(
                f"calibration source mutated while reading {root}"
            ) from error
        positions = len(campaign_snapshot.plan_table)
        if root == target_root:
            target_plan_state, design_positions = plan_state, positions
        if snapshot is not None:
            snapshot.extend(campaign_snapshot.tracked_states)
        if captured is not None:
            captured.append(campaign_snapshot)
        observations.extend(campaign_snapshot.measurements)
        if root == target_root:
            target_durable += campaign_snapshot.durable_bytes
    target_plan = target_root / "plan.parquet"
    if target_plan_state is None or path_state(target_plan) != target_plan_state:
        raise RuntimeError(f"target plan mutated while estimating {target_plan}")
    if target.meta.execution is None:
        raise ValueError("execution section is required for estimate")
    if not observations:
        # Without a calibration campaign, the target's own runs are measured.
        raise ValueError(
            "no completed calibration run yet: run "
            + (
                f"campaign {target.meta.campaign}"
                if not calibration_names
                else f"the calibration campaign {calibration_names[0]}"
                if len(calibration_names) == 1
                else "one of the calibration campaigns " + ", ".join(calibration_names)
            )
            + " first"
        )
    payload = estimate_plan(
        design_positions,
        tuple(
            compute_run_id(spec.resolved_config, spec.seed) for spec in target.specs()
        ),
        target_plan_state.size,
        tuple(observations),
        target.meta.execution.workers,
        target.meta.method,
        METHODS[target.meta.method].cost(target.design).inputs,
    )
    durable = target_plan_state.size + target_durable
    return payload, durable


def estimate_from_meta_config(path: Path, calibration_paths: tuple[Path, ...]) -> dict:
    """Estimate pending resources from explicit and configured calibrations."""

    target = PlannedCampaign.open(path, Use.PLAN)
    calibrations = tuple(
        dict.fromkeys((*calibration_paths, *target.meta.calibration_meta_configs))
    )
    return _estimate_state(target, calibrations)[0]
