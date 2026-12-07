# *mc-dsp-server*

This site documents the *mc-dsp-server* package. For the full documentation of
*httk₂* as a whole, see [docs.httk.org](https://docs.httk.org).

*mc-dsp-server* is the Materials Commons prototype DSP server: a runnable
implementation of the Materials Commons DSP Tier 2 and DCAT-AP GET Tier 0
protocols, built on top of *httk-serve* and *httk-store*.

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
