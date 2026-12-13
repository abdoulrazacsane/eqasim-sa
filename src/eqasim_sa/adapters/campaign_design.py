"""Translate a validated meta-configuration into a campaign design."""

from eqasim_sa.adapters.method_config import METHOD_CONFIGS
from eqasim_sa.core.charter import serialize_scientific_contract
from eqasim_sa.core.methods.registry import METHODS


def _validate_scientific_method(meta) -> None:  # type: ignore[no-untyped-def]
    status = getattr(getattr(meta, "charter", None), "status", "demonstration")
    if status == "scientific" and not METHODS[meta.method].scientific:
        raise ValueError(
            "no current method satisfies the scientific contract; "
            f"{meta.method} is demonstration-only"
        )


def _design(meta):  # type: ignore[no-untyped-def]
    """Build the design whose base config carries the eqasim ``run:`` list as is.

    A meta-config loaded against its sealed plan (analysis) uses the sealed
    eqasim model document and context instead of the current ones.
    """

    _validate_scientific_method(meta)
    sealed = getattr(meta, "sealed", None)
    inputs = meta if sealed is None else sealed
    common = {
        "base_config": inputs.model_document,
        "factors": meta.factors,
        "seeds": meta.seeds,
        "context_hash": inputs.context_hash,
        "context_descriptor": inputs.context_descriptor,
        "campaign_root": meta.campaign_root,
        "structured_factors": getattr(meta, "structured_factors", {}),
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
            meta.charter,
            {**meta.factors, "seed": list(meta.seeds)}
            if method.seed_role == "factor"
            else meta.factors,
            meta.distributions,
            meta.eqasim_sa_version,
            meta.eqasim_sa_sha256,
        )
    return METHOD_CONFIGS[meta.method].design(common, meta.method_config)
