import pyarrow as pa
import pytest

from eqasim_sa.core.figures.catalogue import select_figures
from eqasim_sa.core.figures.render_levels import render_by_level
from tests.figures_helpers import StubAnalysis

REPORT = {"claimAuthorized": False, "reasonCodes": ["x"], "inferenceStatus": "descriptive"}


def _level(indicator, factor, is_seed, level, index, base):
    return {
        "indicator": indicator, "factor": factor, "is_seed": is_seed, "level": level,
        "level_index": index, "n": 4, "mean": base + 0.5, "std": 1.0,
        "minimum": base - 3, "q05": base - 2, "q25": base - 1, "median": base,
        "q75": base + 1, "q95": base + 2, "maximum": base + 3,
    }


def _share(indicator, factor, is_seed, eta2):
    return {
        "indicator": indicator, "factor": factor, "is_seed": is_seed, "levels": 3,
        "eta2": eta2, "eta2_ci_low": None, "eta2_ci_high": None,
    }


def _stub(method="grid"):
    levels = []
    # level_index deliberately shuffled against row order
    for index in (2, 0, 1):
        levels.append(_level("ind", "a", False, str(index * 10), index, 10.0 * index))
    for index in (1, 0):
        levels.append(_level("ind", "seed", True, str(index), index, 5.0 * index))
    levels.append(_level("other", "a", False, "0", 0, 1.0))
    shares = [
        _share("ind", "a", False, 0.912),
        _share("ind", "seed", True, None),
        _share("other", "a", False, 0.5),
    ]
    return StubAnalysis(
        method, "descriptive", REPORT,
        {"levelSummary": pa.Table.from_pylist(levels), "varianceShare": pa.Table.from_pylist(shares)},
    )


def _first(method="grid"):
    figures = render_by_level(_stub(method))
    assert [f.indicator for f in figures] == ["ind", "other"]
    assert all(f.name == "by-level" for f in figures)
    assert all(f.sources == ("levelSummary", "varianceShare") for f in figures)
    return figures[0].figure


def test_one_panel_per_factor_one_box_per_level_in_level_index_order():
    figure = _first()
    assert len(figure.axes) == 2
    ax = figure.axes[0]
    assert [t.get_text() for t in ax.get_xticklabels()] == ["0", "10", "20"]
    assert len(ax.lines) > 0


def test_boxes_use_published_quantiles_and_mark_the_mean():
    ax = _first().axes[0]
    # level index 2: base 20 -> q05 18, q25 19, median 20, q75 21, q95 22, mean 20.5
    ys = [l.get_ydata() for l in ax.lines]
    flat = {round(float(v), 6) for y in ys for v in y}
    for expected in (18.0, 19.0, 20.0, 21.0, 22.0, 20.5):
        assert expected in flat
    assert 23.0 not in flat  # maximum is not drawn


def test_panel_title_shows_eta2_or_not_available():
    figure = _first()
    assert figure.axes[0].get_title() == "a (eta² = 0.912)"
    assert figure.axes[1].get_title() == "seed (seed, eta² n/a)"
    seed_with_value = _stub()
    t = seed_with_value.table("varianceShare").to_pylist()
    t[1]["eta2"] = 0.25
    seed_with_value._tables["varianceShare"] = pa.Table.from_pylist(t)
    assert render_by_level(seed_with_value)[0].figure.axes[1].get_title() == "seed (seed, eta² = 0.250)"


def test_by_level_is_stamped():
    figure = _first()
    assert any("claimAuthorized=false" in t.get_text() for t in figure.texts)


ROLES = frozenset({"outputSummary", "levelSummary", "varianceShare"})


@pytest.mark.parametrize("method", ["grid", "sobol", "multiscramble_sobol"])
def test_catalogue_by_level_valid_for_level_methods(method):
    assert [s.name for s in select_figures(method, ROLES, ("by-level",))] == ["by-level"]


@pytest.mark.parametrize("method", ["canonical_morris", "discrete_oat"])
def test_catalogue_by_level_refused_for_morris_and_oat(method):
    with pytest.raises(ValueError, match="by-level"):
        select_figures(method, ROLES, ("by-level",))


def test_old_generation_without_the_roles_does_not_apply():
    with pytest.raises(ValueError, match="by-level"):
        select_figures("grid", frozenset({"outputSummary"}), ("by-level",))


def test_by_level_without_any_level_is_not_applicable():
    from eqasim_sa.core.figures.common import FigureNotApplicable
    from eqasim_sa.core.methods.levels import LEVEL_SUMMARY_SCHEMA, VARIANCE_SHARE_SCHEMA

    empty = StubAnalysis(
        "grid", "descriptive", REPORT,
        {
            "levelSummary": LEVEL_SUMMARY_SCHEMA.empty_table(),
            "varianceShare": VARIANCE_SHARE_SCHEMA.empty_table(),
        },
    )
    with pytest.raises(FigureNotApplicable, match="no factor levels published"):
        render_by_level(empty)
