"""Translate a validated meta-configuration into a campaign design."""

from typing import cast

from eqasim_sa.adapters.meta_config import MetaConfig
from eqasim_sa.adapters.method_config import METHOD_CONFIGS
from eqasim_sa.core.charter import ScientificCharter, serialize_scientific_contract
from eqasim_sa.core.methods.registry import METHODS
from eqasim_sa.core.plan import Design


def _validate_scientific_method(meta: MetaConfig) -> None:
    if meta.charter.status == "scientific" and not METHODS[meta.method].scientific:
        raise ValueError(
            "no current method satisfies the scientific contract; "
            f"{meta.method} is demonstration-only"
        )


def _design(meta: MetaConfig) -> Design:
    """Build the design whose base config carries the eqasim ``run:`` list as is.

    A meta-config loaded against its sealed plan (analysis) uses the sealed
    eqasim model document and context instead of the current ones.
    """

    _validate_scientific_method(meta)
    inputs = meta if meta.sealed is None else meta.sealed
    common = {
        "base_config": inputs.model_document,
        "factors": meta.factors,
        "seeds": meta.seeds,
        "context_hash": inputs.context_hash,
        "context_descriptor": inputs.context_descriptor,
        "campaign_root": meta.campaign_root,
        "structured_factors": meta.structured_factors,
        "outputs": dict(meta.outputs),
    }
    method = METHODS[meta.method]
    if method.scientific:
        common["distributions"] = {
            name: {
                "family": distribution.family,
                "transform": distribution.transform,
                "provenance": distribution.provenance,
            }
            for name, distribution in meta.distributions.items()
        }
        common["scientific_contract"] = serialize_scientific_contract(
            # The loader refuses a scientific method without this charter.
            cast(ScientificCharter, meta.charter),
            {**meta.factors, "seed": list(meta.seeds)}
            if method.seed_role == "factor"
            else meta.factors,
            meta.distributions,
            meta.eqasim_sa_version,
            meta.eqasim_sa_sha256,
        )
    return METHOD_CONFIGS[meta.method].design(common, meta.method_config)
