# mc-server

> [!WARNING]
> This is prototype software and not yet fit for production use.

Prototype server, in Python, for the Materials Commons tiers of the Dataspace
Protocol (DSP), DCAT-3 and DCAT-AP.

## Install

*mc-server* needs Python 3.12 or later. Preferably work in a Python
virtual environment, then do:

```bash
git clone https://github.com/MaterialsCommons-Staging/mc-server
cd mc-server
python -m pip install -e .
```

## Design

The Materials Commons tiers are publication levels of the Materials Commons
data space, specified in the
[`mc-dsp-tiers`](https://github.com/MaterialsCommons-Staging/mc-dsp-tiers/)
repository (this server follows its branch `docs/tier-model-after-2026-11-06`):

- **Tier 0** is a static DCAT-AP catalogue with well-known discovery
  (`mc_server.tier0`).
- **Tier 1** is a catalogue endpoint: the DSP catalogue schema and catalogue
  interaction, with pagination and DCAT-AP on request by profile, but no
  negotiation or transfer (`mc_server.tier1`).
- **Tier 2** is the required DSP feature set: a DSP provider adding contract
  negotiation and the transfer process (`mc_server.tier2`).

Consumers authenticate negotiations and transfers with anonymous session
tokens (`mc_server.anonymous_session`), which they obtain from the server
itself.

The server serves the datasets of an httk store at the tiers you select. The
code is split in two:

- the `mc_server` package is generic: each tier's package has functions that
  take an httk store and build that tier's applications from what it holds:
  the datasets (public ones have no access service), the catalogues, and the
  services that say where each catalogue is served;
- [`startup_prototype.py`](startup_prototype.py) is the prototype deployment:
  it builds a store with the example datasets in [`datasets/`](datasets/) and
  the catalogues and services, hands it to a separate call into `mc_server`
  for each tier, and mounts each application where the store says it is
  served. Which tiers are served is decided there.

The prototype serves all three tiers:

| Path | Serves |
| --- | --- |
| `/.well-known` | Tier 0 discovery (`/.well-known/mc-dcat-ap-version`), Tier 1 discovery (`/.well-known/mc-tier1-version`), DSP version discovery (`/.well-known/dspace-version`) listing the Tier 2 DSP service, and anonymous-session discovery (`/.well-known/mc-anonymous-session-version`) |
| `/mc-dcat-ap/prototype/` | The Tier 0 DCAT-AP catalogue |
| `/mc-tier1` | The Tier 1 catalogue service, of the publicly downloadable datasets, at `/mc-tier1/2025-1` |
| `/dsp` | The DSP connector root: version discovery (`/dsp/.well-known/dspace-version`), the Tier 2 DSP service at `/dsp/2025-1`, whose catalogue holds every dataset, with contract negotiation and transfer, and the provider's data plane at `/dsp/data`, for datasets obtained only by transfer |
| `/mc-anonymous-session` | The anonymous-session token endpoint, `/mc-anonymous-session/` |
| `/files` | The public data files |

DSP fixes only the paths relative to a root of the deployment's choosing: the
version discovery `<root>/.well-known/dspace-version`, and each listed
service's endpoints below `<root>` plus that service's version `path`. `/dsp`
is this server's DSP connector, which a future Tier 3 would extend in place.
Tier 1 uses the DSP catalogue schema but makes no DSP conformance claim, so
its catalogue lies outside `/dsp` and is discovered only at
`/.well-known/mc-tier1-version`, never in a DSP `/.well-known/dspace-version`. The
anonymous-session protocol is a prototype of this server, outside DSP: the
Tier 2 provider only checks its tokens, and `startup_prototype.py` connects
the two.

See [the documentation](docs/index.md) for the packages, the anonymous
sessions, the data plane, and how untrusted input is handled.

## Setup

Run the server behind an HTTPS-terminating proxy, giving it the public HTTPS
origin the proxy serves:

```bash
MC_SERVER_BASE_URL=https://data.example.org MC_DSP_HOST=127.0.0.1 MC_DSP_PORT=8000 python startup_prototype.py
```

All negotiation, transfer and session state is held in memory, so a restart
loses it.

The prototype publishes four example datasets. You can add your own, or
replace the examples, by editing [`startup_prototype.py`](startup_prototype.py):
put the file in `datasets/`, describe it as a `Dataset` and save it to the
store in `prototype_store` as the examples are, and add it to the `public_files` map in
`prototype_app`, which is served under `/files`. To serve another store, or
other tiers, write a startup file of your own that publishes a catalogue for
each tier you want, hands the store to `mc_server`'s per-tier functions and
mounts their applications with *httk-serve*'s `compose_asgi_apps`. See [Setting up a server](docs/setup.md) for
the steps, the other kinds of publication, and the configurable limits.

## Validating with the Eclipse DSP TCK

`make validate` runs a reviewed selection of 18 provider scenarios of the
[Eclipse DSP TCK](https://github.com/eclipse-dataspacetck/dsp-tck) against the
Tier 2 provider. It needs Linux with Docker, JDK 21, OpenSSL, curl and GNU
timeout, and the package installed with its development extras:

```bash
python -m pip install -e .[dev]
make validate PYTHON=python
```

A pass is not a claim of full DSP certification. See
[Eclipse DSP TCK](docs/tck.md) for what is validated and how, and
[Development](docs/development.md) for the tests, linting and documentation
build.

## License

*mc-server* is released under the MIT License; see [LICENSE](LICENSE).
The example datasets are published under CC BY 4.0, and the vendored schemas
in [`src/mc_server/dsp_schemas/`](src/mc_server/dsp_schemas/README.md) keep
their own licences.
