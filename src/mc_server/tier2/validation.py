"""Load the bundled full DSP Tier 2 contract offline."""

from functools import cache

from httk.serve.http.openapi import OpenAPIContract

from mc_server.tier1.validation import load_dsp_contract


@cache
def mcdsp_contract() -> OpenAPIContract:
    """Return the cached full DSP contract with the catalogue and connector operations.

    :return: Contract parsed exclusively from package data.
    """
    return load_dsp_contract("mc_server.tier2", "mc_server.tier0", "mc_server.tier1", "mc_server.tier2")


__all__ = ["mcdsp_contract"]
