"""Meta-config entry point of ``eqasim-sa plot``."""

from pathlib import Path

from eqasim_sa.adapters.planned_campaign import PlannedCampaign, Use


def plot_from_meta_config(path: Path, figures: tuple[str, ...] = ()) -> dict:
    """Draw the figures valid for the published analysis of a campaign."""

    # Not at the top: the command line must not load matplotlib when it starts.
    from eqasim_sa.core.figures.plot import plot_campaign

    campaign = PlannedCampaign.open(path, Use.ANALYZE)
    return plot_campaign(campaign.meta.campaign_root, tuple(figures))
