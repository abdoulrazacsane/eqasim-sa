"""Meta-config entry point of ``eqasim-sa plot``."""

from pathlib import Path

from eqasim_sa.adapters.planned_campaign import PlannedCampaign, Use
from eqasim_sa.core.figures.plot import plot_campaign


def plot_from_meta_config(path: Path, figures: tuple[str, ...] = ()) -> dict:
    """Draw the figures valid for the published analysis of a campaign."""

    campaign = PlannedCampaign.open(path, Use.ANALYZE)
    return plot_campaign(campaign.meta.campaign_root, tuple(figures))
