"""The `by-level` figure: one box per level of each factor, from the published tables."""

from matplotlib.figure import Figure

from eqasim_sa.core.figures.common import (
    FigureNotApplicable,
    RenderedFigure,
    ordered_indicators,
    stamp,
)
from eqasim_sa.core.figures.published import PublishedAnalysis


def _title(factor: str, is_seed: bool, eta2: float | None) -> str:
    share = "eta² n/a" if eta2 is None else f"eta² = {eta2:.3f}"
    return f"{factor} (seed, {share})" if is_seed else f"{factor} ({share})"


def render_by_level(analysis: PublishedAnalysis) -> list[RenderedFigure]:
    levels = analysis.table("levelSummary")
    if levels.num_rows == 0:
        raise FigureNotApplicable("no factor levels published")
    shares = {
        (r["indicator"], r["factor"]): r["eta2"]
        for r in analysis.table("varianceShare").to_pylist()
    }
    rows = levels.to_pylist()

    figures: list[RenderedFigure] = []
    for indicator in ordered_indicators(analysis, levels):
        subset = [r for r in rows if r["indicator"] == indicator]
        factors: dict[str, list[dict]] = {}
        for row in sorted(subset, key=lambda r: r["level_index"]):
            factors.setdefault(row["factor"], []).append(row)
        ordered = sorted(factors, key=lambda f: (factors[f][0]["is_seed"], f))
        widest = max(len(v) for v in factors.values())
        figure = Figure(figsize=(min(max(5.0, 2.2 + 0.8 * widest * len(ordered)), 16.0), 4.8))
        axes = figure.subplots(1, len(ordered), squeeze=False)[0]
        figure.subplots_adjust(left=0.08, right=0.98, top=0.84, bottom=0.26, wspace=0.3)
        for ax, factor in zip(axes, ordered):
            group = factors[factor]
            stats = [
                {
                    "label": row["level"], "whislo": row["q05"], "q1": row["q25"],
                    "med": row["median"], "q3": row["q75"], "whishi": row["q95"],
                    "mean": row["mean"], "fliers": [],
                }
                for row in group
            ]
            ax.bxp(stats, showmeans=True, showfliers=False)
            ax.set_title(
                _title(factor, group[0]["is_seed"], shares.get((indicator, factor))),
                fontsize=9,
            )
            ax.set_xlabel("level")
            ax.tick_params(axis="x", labelrotation=45, labelsize=7)
            for label in ax.get_xticklabels():
                label.set_ha("right")
        axes[0].set_ylabel(indicator)
        figure.suptitle(f"{indicator} by factor level", y=0.97, fontsize=10)
        stamp(figure, analysis)
        figures.append(
            RenderedFigure("by-level", indicator, figure, ("levelSummary", "varianceShare"), ())
        )
    return figures
