# *mc-dsp-server*

This site documents the *mc-dsp-server* package. For the full documentation of
*httk₂* as a whole, see [docs.httk.org](https://docs.httk.org).

*mc-dsp-server* is a prototype server for the Materials Commons tiers, built on
*httk-serve* and *httk-store*. Each tier is a package:

- `mc_server.tier0`: the static-capable DCAT-AP `GET` catalogue and well-known
  discovery.
- `mc_server.tier1`: the catalogue endpoint (paginated DSP catalogue, DCAT-AP by
  `Accept` profile, no negotiation or transfer, so no DSP conformance claim).
- `mc_server.tier2`: the DSP provider, which serves a catalogue and adds
  contract negotiation and transfer, without yet claiming DSP conformance (no
  consumer identity binds agreements and transfers). A catalogue holding a dataset beyond Tier 1
  is split: the Tier 1-conforming subset is served as a separate Tier 1
  catalogue under a second version entry. Both catalogues offer DCAT-AP by
  `Accept` profile.

Dependencies run `tier2` → `tier1` → `tier0`. The composed server mounts one
Tier 2 provider at `/dsp`, whose catalogue holds three datasets, one of them
obtained only through a partner's DSP connector; the Tier 1 catalogue of the
other two at `/dsp/tier1`, listed as the second version entry at `/dsp`; the
Tier 0 companion of the Tier 1 catalogue at `/mc-dcat-ap/prototype/`; and Tier 0
discovery at the root. The specifications
are in the `mc-dsp-tiers` repository, branch `docs/tier-model-after-2026-11-06`.

```{admonition} Quick links
:class: tip

- **API reference**: {doc}`reference/index`
```

## Install

Preferably work in a Python virtual environment, then do:
```bash
git clone https://github.com/rartino/mc-dsp-server
cd mc-dsp-server
python -m pip install -e .
```

```{toctree}
:maxdepth: 2
:caption: Documentation

reference/index
```
