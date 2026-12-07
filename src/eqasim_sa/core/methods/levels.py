"""Per-level summaries and main-effect variance shares (eta squared)."""

from __future__ import annotations

import hashlib
import json
import re

import numpy as np
import pyarrow as pa

from eqasim_sa.core.ledger import RESERVED_COLUMNS

_BASE_ROLES = {
    "grid": None,
    "sobol": re.compile(r"^(?:A|B):row:\d+$"),
    "multiscramble_sobol": re.compile(r"^scramble:\d+:(?:A|B):row:\d+$"),
}
_GRID_EXCLUDED = {*RESERVED_COLUMNS, "designId", "method", "role", "contextHash"}
_STATS = ("minimum", "q05", "q25", "median", "q75", "q95", "maximum")

LEVEL_SUMMARY_SCHEMA = pa.schema(
    [
        ("indicator", pa.string()),
        ("factor", pa.string()),
        ("is_seed", pa.bool_()),
        ("level", pa.string()),
        ("level_index", pa.int64()),
        ("n", pa.int64()),
        ("mean", pa.float64()),
        ("std", pa.float64()),
        *((name, pa.float64()) for name in _STATS),
    ]
)
VARIANCE_SHARE_SCHEMA = pa.schema(
    [
        ("indicator", pa.string()),
        ("factor", pa.string()),
        ("is_seed", pa.bool_()),
        ("levels", pa.int64()),
        ("eta2", pa.float64()),
        ("eta2_ci_low", pa.float64()),
        ("eta2_ci_high", pa.float64()),
    ]
)


def _label(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, float):
        return repr(value)
    return str(value)


def _sealed_domains(plan: pa.Table, method: str) -> dict[str, list]:
    metadata = plan.schema.metadata or {}
    if method == "sobol":
        design = json.loads(metadata[b"sobolDesign"])
        return {f["name"]: list(f["values"]) for f in design["factors"]}
    design = json.loads(metadata[b"multiScrambleSobolDesign"])
    return {f["name"]: list(f["support"]) for f in design["factors"]}


def _eta2(codes: np.ndarray, values: np.ndarray, size: int) -> float | None:
    """Main-effect share SSB/SST, or None when it is undefined.

    It is undefined when the observations are all equal (checked exactly,
    before any sum of squares polluted by rounding) or when fewer than two
    levels are observed (no main effect can be identified).
    """
    if values.max() == values.min():
        return None
    counts = np.bincount(codes, minlength=size)
    used = counts > 0
    if int(used.sum()) < 2:
        return None
    total = float(values.sum())
    count = len(values)
    mean = total / count
    sst = float(((values - mean) ** 2).sum())
    if sst <= 0.0:
        return None
    sums = np.bincount(codes, weights=values, minlength=size)
    ssb = float((counts[used] * (sums[used] / counts[used] - mean) ** 2).sum())
    return ssb / sst


def _bootstrap_rng(indicator: str, factor: str) -> np.random.Generator:
    digest = hashlib.sha256(
        b"eqasim-sa:level-eta2-bootstrap:v1\0"
        + indicator.encode()
        + b"\0"
        + factor.encode()
    ).digest()
    return np.random.default_rng(int.from_bytes(digest, "big"))


def level_tables(
    plan: pa.Table,
    rows: list[tuple[str, str, float]],
    method: str,
    *,
    bootstrap_resamples: int | None = None,
    confidence_level: float | None = None,
) -> tuple[pa.Table, pa.Table]:
    if method not in _BASE_ROLES:
        raise ValueError(f"unsupported method for level tables: {method}")
    if bootstrap_resamples is not None and (
        bootstrap_resamples < 1 or confidence_level is None
    ):
        raise ValueError("bootstrap_resamples requires a confidence_level")
    pattern = _BASE_ROLES[method]
    columns = {name: plan.column(name).to_pylist() for name in plan.column_names}
    keep = [
        i
        for i in range(plan.num_rows)
        if pattern is None or pattern.fullmatch(columns["role"][i])
    ]
    if method == "grid":
        factors = {
            name: sorted({columns[name][i] for i in keep})
            for name in plan.column_names
            if name not in _GRID_EXCLUDED
        }
    else:
        factors = _sealed_domains(plan, method)

    observed: dict[str, dict[str, float]] = {}
    for run_id, indicator, value in rows:
        observed.setdefault(indicator, {})[run_id] = float(value)

    summary: list[dict] = []
    shares: list[dict] = []
    for indicator in sorted(observed):
        lookup = observed[indicator]
        selected = [i for i in keep if columns["runId"][i] in lookup]
        if not selected:
            continue
        values = np.array([lookup[columns["runId"][i]] for i in selected])
        for factor, domain in factors.items():
            raw = [columns[factor][i] for i in selected]
            order = domain
            index = {value: position for position, value in enumerate(order)}
            codes = np.array([index[value] for value in raw], dtype=np.int64)
            present = []
            for position, level in enumerate(order):
                group = values[codes == position]
                if not len(group):
                    continue
                present.append(position)
                quantiles = np.quantile(group, [0.0, 0.05, 0.25, 0.5, 0.75, 0.95, 1.0])
                summary.append(
                    {
                        "indicator": indicator,
                        "factor": factor,
                        "is_seed": factor == "seed" and method != "grid",
                        "level": _label(level),
                        "level_index": position,
                        "n": len(group),
                        "mean": float(group.mean()),
                        "std": float(group.std(ddof=1)) if len(group) > 1 else None,
                        **dict(zip(_STATS, map(float, quantiles))),
                    }
                )
            eta2 = _eta2(codes, values, len(order))
            low = high = None
            if bootstrap_resamples is not None and eta2 is not None:
                rng = _bootstrap_rng(indicator, factor)
                draws = []
                for _ in range(bootstrap_resamples):
                    pick = rng.integers(0, len(values), len(values))
                    draw = _eta2(codes[pick], values[pick], len(order))
                    if draw is not None:
                        draws.append(draw)
                if draws:
                    alpha = 1.0 - confidence_level
                    low, high = (
                        float(q)
                        for q in np.quantile(draws, [alpha / 2, 1.0 - alpha / 2])
                    )
            shares.append(
                {
                    "indicator": indicator,
                    "factor": factor,
                    "is_seed": factor == "seed" and method != "grid",
                    "levels": len(present),
                    "eta2": eta2,
                    "eta2_ci_low": low,
                    "eta2_ci_high": high,
                }
            )
    return (
        pa.Table.from_pylist(summary, schema=LEVEL_SUMMARY_SCHEMA),
        pa.Table.from_pylist(shares, schema=VARIANCE_SHARE_SCHEMA),
    )
