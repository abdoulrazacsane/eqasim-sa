from __future__ import annotations

import json

import numpy as np
import pyarrow as pa
import pytest

from eqasim_sa.core.methods.levels import level_tables


def _grid_plan(points: list[dict]) -> tuple[pa.Table, list[str]]:
    run_ids = [f"{i:032x}" for i in range(len(points))]
    data = {
        "designId": [f"{i:032x}" for i in range(len(points))],
        "method": ["grid"] * len(points),
        "role": ["point"] * len(points),
        "runId": run_ids,
        "seed": [p["seed"] for p in points],
        "contextHash": ["c" * 64] * len(points),
    }
    for name in points[0]:
        if name != "seed":
            data[name] = [p[name] for p in points]
    return pa.table(data), run_ids


def _sobol_plan(roles, factor_rows, domains, key=b"sobolDesign", dkey="values"):
    n = len(roles)
    data = {
        "designId": [f"{i:032x}" for i in range(n)],
        "method": ["sobol"] * n,
        "role": roles,
        "runId": [r[0] for r in factor_rows],
        "seed": [r[1]["seed"] for r in factor_rows],
        "contextHash": ["c" * 64] * n,
    }
    for name in domains:
        if name != "seed":
            data[name] = [r[1][name] for r in factor_rows]
    design = {"factors": [{"name": k, dkey: v} for k, v in domains.items()]}
    return pa.table(data).replace_schema_metadata({key: json.dumps(design).encode()})


def _dicts(table: pa.Table, *keys: str) -> dict:
    return {tuple(r[k] for k in keys): r for r in table.to_pylist()}


def test_grid_eta2_is_exact_variance_share_of_additive_model() -> None:
    points = [
        {"a": a, "b": b, "seed": s} for a in (0, 1, 2) for b in ("x", "y") for s in (1, 2)
    ]
    plan, ids = _grid_plan(points)
    rows = [(i, "v", 2.0 * p["a"] + (p["b"] == "y")) for i, p in zip(ids, points)]
    _, shares = level_tables(plan, rows, "grid")
    eta2 = {r["factor"]: r["eta2"] for r in shares.to_pylist()}
    assert set(eta2) == {"a", "b"}
    assert eta2["a"] == pytest.approx(8 / 3 / (8 / 3 + 0.25))
    assert eta2["b"] == pytest.approx(0.25 / (8 / 3 + 0.25))
    assert all(r["eta2_ci_low"] is None for r in shares.to_pylist())
    assert not any(r["is_seed"] for r in shares.to_pylist())


def test_level_summary_quantiles_order_and_counts() -> None:
    points = [{"a": a, "seed": s} for a in (10, 2, 7) for s in range(5)]
    plan, ids = _grid_plan(points)
    rng = np.random.default_rng(1)
    vals = rng.normal(size=len(points))
    rows = [(i, "v", float(v)) for i, v in zip(ids, vals)]
    summary, _ = level_tables(plan, rows, "grid")
    got = _dicts(summary, "level")
    assert [r["level_index"] for r in summary.to_pylist()] == [0, 1, 2]
    assert [r["level"] for r in summary.to_pylist()] == ["2", "7", "10"]
    for level in (2, 7, 10):
        obs = vals[[p["a"] == level for p in points]]
        r = got[(str(level),)]
        assert r["n"] == 5
        assert r["mean"] == pytest.approx(obs.mean())
        assert r["std"] == pytest.approx(obs.std(ddof=1))
        assert r["q05"] == pytest.approx(np.quantile(obs, 0.05))
        assert r["median"] == pytest.approx(np.quantile(obs, 0.5))
        assert r["q95"] == pytest.approx(np.quantile(obs, 0.95))
        assert r["minimum"] == obs.min() and r["maximum"] == obs.max()
    assert summary.schema.field("std").nullable


def _sobol_fixture():
    rows = [
        ("r0", {"a": 1, "seed": 11}),
        ("r1", {"a": 0, "seed": 12}),
        ("r1", {"a": 0, "seed": 12}),
        ("r2", {"a": 2, "seed": 11}),
        ("r3", {"a": 2, "seed": 12}),
    ]
    roles = ["A:row:0", "A:row:1", "B:row:1", "AB:factor:a:row:0", "BA:factor:a:row:0"]
    domains = {"a": [2, 0, 1], "seed": [12, 11]}
    return _sobol_plan(roles, rows, domains), [("r0", "v", 1.0), ("r1", "v", 5.0), ("r2", "v", 100.0), ("r3", "v", 100.0)]


def test_sobol_uses_only_base_rows_and_keeps_duplicate_rows() -> None:
    plan, obs = _sobol_fixture()
    summary, shares = level_tables(plan, obs, "sobol")
    got = _dicts(summary, "factor", "level")
    assert got[("a", "0")]["n"] == 2 and got[("a", "0")]["mean"] == 5.0
    assert ("a", "2") not in got
    assert got[("a", "1")]["n"] == 1 and got[("a", "1")]["std"] is None
    assert got[("a", "0")]["level_index"] == 1 and got[("a", "1")]["level_index"] == 2
    assert got[("seed", "11")]["is_seed"] is True
    assert got[("seed", "11")]["level_index"] == 1
    assert got[("seed", "12")]["n"] == 2
    assert [r["factor"] for r in shares.to_pylist()] == ["a", "seed"]
    assert shares.to_pylist()[0]["levels"] == 2


def test_multiscramble_roles_and_structured_labels() -> None:
    rows = [
        ("r0", {"cfg": "left", "seed": 1}),
        ("r1", {"cfg": "right", "seed": 1}),
        ("r2", {"cfg": "right", "seed": 1}),
    ]
    roles = ["scramble:16:A:row:0", "scramble:16:B:row:0", "scramble:16:AB:factor:cfg:row:0"]
    plan = _sobol_plan(
        roles, rows, {"cfg": ["left", "right"], "seed": [1, 2]},
        key=b"multiScrambleSobolDesign", dkey="support",
    )
    summary, _ = level_tables(
        plan, [("r0", "v", 1.0), ("r1", "v", 3.0), ("r2", "v", 9.0)], "multiscramble_sobol"
    )
    got = _dicts(summary, "factor", "level")
    assert got[("cfg", "left")]["mean"] == 1.0 and got[("cfg", "right")]["n"] == 1


def test_structured_factor_publishes_label_in_grid() -> None:
    points = [{"cfg": c, "seed": 1} for c in ("alpha", "beta")]
    plan, ids = _grid_plan(points)
    summary, _ = level_tables(plan, [(ids[0], "v", 1.0), (ids[1], "v", 2.0)], "grid")
    assert [r["level"] for r in summary.to_pylist()] == ["alpha", "beta"]


def test_constant_indicator_gives_null_eta2_and_single_observation_null_std() -> None:
    plan, ids = _grid_plan([{"a": 0, "seed": 1}, {"a": 1, "seed": 1}])
    summary, shares = level_tables(plan, [(i, "v", 3.0) for i in ids], "grid")
    assert shares.to_pylist()[0]["eta2"] is None
    assert all(r["std"] is None for r in summary.to_pylist())


def test_eta2_bootstrap_is_deterministic() -> None:
    points = [{"a": a, "seed": s} for a in (0, 1) for s in range(6)]
    plan, ids = _grid_plan(points)
    rows = [(i, "v", p["a"] + 0.3 * p["seed"] % 1 + p["seed"] * 0.1) for i, p in zip(ids, points)]
    kw = {"bootstrap_resamples": 200, "confidence_level": 0.9}
    first = level_tables(plan, rows, "grid", **kw)[1].to_pylist()[0]
    second = level_tables(plan, rows, "grid", **kw)[1].to_pylist()[0]
    assert first == second
    assert 0 <= first["eta2_ci_low"] <= first["eta2"] <= first["eta2_ci_high"] <= 1


def test_grid_level_index_is_stable_across_indicators_missing_a_level() -> None:
    points = [{"a": a, "seed": s} for a in (0, 1, 2) for s in (1, 2)]
    plan, ids = _grid_plan(points)
    rows = [(i, "full", float(p["a"])) for i, p in zip(ids, points)]
    rows += [(i, "partial", float(p["a"])) for i, p in zip(ids, points) if p["a"] != 0]
    summary, _ = level_tables(plan, rows, "grid")
    index = _dicts(summary, "indicator", "level")
    assert index[("full", "1")]["level_index"] == 1
    assert index[("partial", "1")]["level_index"] == 1
    assert index[("partial", "2")]["level_index"] == 2
    assert ("partial", "0") not in index


@pytest.mark.parametrize("constant", [0.1, 2.7])
def test_constant_non_integer_indicator_gives_null_eta2(constant: float) -> None:
    points = [{"a": a, "seed": s} for a in (0, 1, 2) for s in (1, 2, 3)][:7]
    plan, ids = _grid_plan(points)
    kw = {"bootstrap_resamples": 50, "confidence_level": 0.9}
    _, shares = level_tables(plan, [(i, "v", constant) for i in ids], "grid", **kw)
    (row,) = shares.to_pylist()
    assert row["eta2"] is None
    assert row["eta2_ci_low"] is None and row["eta2_ci_high"] is None


def test_eta2_bootstrap_skips_constant_resamples() -> None:
    # Three observations, two of them equal to 0.1: many resamples are constant.
    plan, ids = _grid_plan([{"a": a, "seed": 1} for a in (0, 1, 2)])
    rows = [(ids[0], "v", 0.1), (ids[1], "v", 0.1), (ids[2], "v", 0.7)]
    kw = {"bootstrap_resamples": 200, "confidence_level": 0.9}
    first = level_tables(plan, rows, "grid", **kw)[1].to_pylist()[0]
    second = level_tables(plan, rows, "grid", **kw)[1].to_pylist()[0]
    assert first == second
    assert first["eta2"] == pytest.approx(1.0)
    # Every non-constant resample of three distinct levels is fully explained.
    assert first["eta2_ci_low"] == pytest.approx(1.0)
    assert first["eta2_ci_high"] == pytest.approx(1.0)


def test_single_observed_level_gives_null_eta2() -> None:
    points = [{"a": a, "seed": s} for a in (0, 1) for s in (1, 2, 3)]
    plan, ids = _grid_plan(points)
    rows = [(i, "v", 0.1 * p["seed"]) for i, p in zip(ids, points) if p["a"] == 0]
    kw = {"bootstrap_resamples": 50, "confidence_level": 0.9}
    _, shares = level_tables(plan, rows, "grid", **kw)
    (row,) = shares.to_pylist()
    assert row["levels"] == 1
    assert row["eta2"] is None
    assert row["eta2_ci_low"] is None and row["eta2_ci_high"] is None
