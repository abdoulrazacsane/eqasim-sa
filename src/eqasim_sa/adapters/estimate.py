"""Estimate campaign resource needs from sealed campaign snapshots."""

import os
import time
from pathlib import Path

from eqasim_sa.adapters.campaign_design import _design
from eqasim_sa.adapters.meta_config import load_meta_config
from eqasim_sa.core.campaign_snapshot import CampaignSnapshot
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.plan import estimate_plan, load_run_specs, settle_plan
from eqasim_sa.core.run import compute_run_id
from eqasim_sa.utils.filesystem import path_state


def require_plan(meta) -> None:  # type: ignore[no-untyped-def]
    """Refuse, with the next step, a campaign that has not been planned yet.

    An interrupted publication is finished here: that changes the state of
    ``plan.parquet``, which the callers capture afterwards.
    """

    if not os.path.lexists(meta.campaign_root / "plan.parquet"):
        raise ValueError(f"campaign {meta.campaign} has no plan yet: run plan first")
    settle_plan(meta.campaign_root)


def _remaining(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError("static check time budget exhausted")


def _estimate_state(
    path: Path,
    calibration_paths: tuple[Path, ...],
    target=None,
    deadline: float | None = None,
    snapshot: list | None = None,
    captured: list | None = None,
):  # type: ignore[no-untyped-def]
    target = target or (
        load_meta_config(path, deadline=deadline)
        if deadline
        else load_meta_config(path)
    )
    require_plan(target)
    target_root = target.campaign_root.resolve(strict=True)
    target_design = None
    target_specs = ()
    target_plan_state = None
    design_positions = 0
    observations: list[tuple[float, int, int]] = []
    target_durable = 0
    seen: set[Path] = set()
    calibration_names: list[str] = []
    calibrations = (
        load_meta_config(item, deadline=deadline)
        if deadline
        else load_meta_config(item)
        for item in calibration_paths
    )
    for meta in (target, *calibrations):
        _remaining(deadline)
        require_plan(meta)
        if snapshot is not None:
            snapshot.extend(getattr(meta, "control_states", ()))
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
            design = _design(meta)
            specs = load_run_specs(plan, design, meta.campaign)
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
            target_design, target_specs, target_plan_state, design_positions = (
                design,
                specs,
                plan_state,
                positions,
            )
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
    if target.execution is None:
        raise ValueError("execution section is required for estimate")
    if not observations:
        # Without a calibration campaign, the target's own runs are measured.
        raise ValueError(
            "no completed calibration run yet: run "
            + (
                f"campaign {target.campaign}"
                if not calibration_names
                else f"the calibration campaign {calibration_names[0]}"
                if len(calibration_names) == 1
                else "one of the calibration campaigns " + ", ".join(calibration_names)
            )
            + " first"
        )
    method = getattr(target, "method", "grid")
    payload = estimate_plan(
        design_positions,
        tuple(compute_run_id(spec.resolved_config, spec.seed) for spec in target_specs),
        target_plan_state.size,
        tuple(observations),
        target.execution.workers,
        method,
        (
            METHODS[method].cost(target_design).inputs
            if method in METHODS
            else _unregistered_inputs(target, method)
        ),
    )
    durable = target_plan_state.size + target_durable
    return payload, target, target_specs, durable


def _unregistered_inputs(meta, method: str) -> dict | None:  # type: ignore[no-untyped-def]
    """Formula inputs of a method that is not in ``METHODS`` yet."""

    if method in {"discrete_oat", "canonical_morris"}:
        return {"D": len(meta.factors), "T": meta.trajectories, "R": len(meta.seeds)}
    if method == "sobol":
        return {"D": len(meta.factors) + 1, "N": meta.base_sample_size}
    if method == "multiscramble_sobol":
        return {
            "D": len(meta.factors) + 1,
            "N": meta.base_sample_sizes[-1],
            "S": len(meta.scramble_seeds),
        }
    return None


def estimate_from_meta_config(path: Path, calibration_paths: tuple[Path, ...]) -> dict:
    """Estimate pending resources from explicit and configured calibrations."""

    target = load_meta_config(path)
    calibrations = tuple(
        dict.fromkeys((*calibration_paths, *target.calibration_meta_configs))
    )
    return _estimate_state(path, calibrations, target)[0]
