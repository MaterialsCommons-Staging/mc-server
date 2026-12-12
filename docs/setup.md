# Setting up a server

## Install

*mc-server* needs Python 3.12 or later. Preferably work in a Python
virtual environment, then do:

```bash
git clone https://github.com/MaterialsCommons-Staging/mc-server
cd mc-server
python -m pip install -e .
```

## Two parts: the server and the prototype

The code is split in two:

- The `mc_server` package is generic. [`serve`][mc_server.server.serve] (and
  [`create_app`][mc_server.server.create_app], which composes the application
  without running it) serves what a [`Deployment`][mc_server.server.Deployment]
  describes: the dataset and service publications of any httk store
  configured with the DSP publication family, at the tiers you select. It
  holds no data of its own.
- [`startup_prototype.py`](https://github.com/MaterialsCommons-Staging/mc-server/blob/main/startup_prototype.py),
  at the top of the repository, is the prototype deployment. It builds an
  in-memory store with the four example datasets in `datasets/` and the
  services they refer to, and hands it to `serve`.

## Running the prototype

```bash
MC_SERVER_BASE_URL=https://data.example.org python startup_prototype.py
```

`startup_prototype.py` reads three environment variables:

| Variable | Default | Meaning |
| --- | --- | --- |
| `MC_SERVER_BASE_URL` | `https://localhost:8000` | The public HTTPS origin, used in every published identifier and URL |
| `MC_DSP_HOST` | `127.0.0.1` | The interface to listen on |
| `MC_DSP_PORT` | `8000` | The port to listen on |

The server speaks plain HTTP and is meant to run behind an HTTPS-terminating
proxy that serves `MC_SERVER_BASE_URL`. All negotiation, agreement, transfer
and session state is held in memory, so a restart loses it.

## Adding your own datasets to the prototype

`startup_prototype.py` sets the prototype up in three steps:
`prototype_store` publishes the datasets and services in an in-memory store,
`prototype_deployment` describes what to serve (the store, the catalogues,
the tiers and the files), and `main` hands that description to `serve`. The
four example datasets show each kind of publication:

- `dataset1` and `dataset2`: public files with a download URL under `/files`.
  These appear in all catalogues: Tier 2 at `/dsp/2025-1`, Tier 1 at
  `/mc-tier1/2025-1` and the Tier 0 companion at `/mc-dcat-ap/prototype/`.
- `dataset3`: a dataset held at a partner's DSP connector, published together
  with a service record for that connector. It appears only in the Tier 2
  catalogue.
- `dataset4`: a dataset served only to a started transfer by this provider's
  data plane under `/data` (see [Negotiated-access dataset](data-plane.md)). It
  appears only in the Tier 2 catalogue.

To publish a file of your own for download:

1. Put the file in `datasets/`, and add a path constant for it next to
   `DATASET1`.
2. Describe and publish the dataset in `prototype_store`, next to the
   examples:

    ```python
    mydataset = Dataset(
        id=f"{base_url}/datasets/mydataset",
        title="My dataset",
        description="What the dataset holds.",
        publisher_id=participant_id,
        publisher_name=PUBLISHER_NAME,
        distributions=(file_distribution("/files/mydataset.csv", MYDATASET),),
    )
    publish_dataset(store, mydataset, license=LICENSE)
    ```

    `file_distribution` records the file's size and SHA-256 digest. CSV and
    JSON files get their format and media type automatically; for any other
    format, build the `DatasetDistribution` yourself with `format_iri` and
    `media_type_iri`, as `dataset3` does. `LICENSE` is CC BY 4.0; pass another
    licence IRI if yours differs.
3. Add the file to the `files` map in `prototype_deployment`, so that
   `/files/mydataset.csv` serves it. Only files listed there are served.
4. Update the `catalog_description` texts of the two catalogue descriptions in
   `prototype_deployment`, which describe the catalogues' content.

To publish a dataset obtained only through this provider's connector, publish
it with `access_service_id=f"{base_url}/services/dsp"` and an access URL under
`/data`, and map that path to the dataset and its file in the
`data_plane_files` of the Tier 2 description, as for `dataset4`.

The tests and the TCK fixture expect the four examples, so keep them when you
run `make test` or `make validate`.

## Serving another store

To serve other data, write a startup file of your own: create a publication
store, publish every dataset and service in it, describe the server as a
[`Deployment`][mc_server.server.Deployment], and hand it to `serve`:

```python
from httk.core import Dataset, DatasetDistribution

from mc_server import CatalogueDescription, Deployment, serve
from mc_server.publications import create_publication_store, publish_dataset

base_url = "https://data.example.org"

store = create_publication_store()
mydataset = Dataset(
    id=f"{base_url}/datasets/mydataset",
    title="My dataset",
    description="What the dataset holds.",
    publisher_id=f"{base_url}/participants/me",
    publisher_name="My organisation",
    distributions=(DatasetDistribution(access_url="/files/mydataset.csv"),),
)
publish_dataset(store, mydataset, license="http://creativecommons.org/licenses/by/4.0/")

catalogue = CatalogueDescription(
    catalog_id=f"{base_url}/catalogues/main",
    catalog_title="My catalogue",
    catalog_description="What the catalogue holds.",
    service_id=f"{base_url}/services/dsp",
    service_title="My DSP catalogue service",
)

deployment = Deployment(
    store=store,
    public_base_url=base_url,
    participant_id=f"{base_url}/participants/me",
    tiers={1},
    tier1=catalogue,
    files={"/mydataset.csv": "data/mydataset.csv"},
)
serve(deployment, port=8000)
```

Any httk store configured with
[`MCDSP_PUBLICATION_DECLARATION`][mc_server.publications.MCDSP_PUBLICATION_DECLARATION]
can be served, such as a persistent one. `create_app(deployment)` composes the
same application without running it, for tests or another ASGI server.

`tiers` selects what is served; every tier builds on Tier 1:

| `tiers` | Serves |
| --- | --- |
| `{1}` | The Tier 1 catalogue, its endpoints at `/mc-tier1/2025-1` and its discovery at `/.well-known/mc-tier1` |
| `{0, 1}` | As `{1}`, plus the Tier 0 DCAT-AP catalogue and its well-known discovery at the origin root |
| `{1, 2}` | The Tier 2 provider at `/dsp/2025-1`, with its catalogue of every dataset, contract negotiation, transfer and, given `data_plane_files`, the data plane under `/data`; and the Tier 1 catalogue of the Tier 1-conforming datasets at `/mc-tier1/2025-1` |
| `{0, 1, 2}` | All of the above, as the prototype serves |

With Tier 2, `tier2` is a [`Tier2Description`][mc_server.server.Tier2Description]:
the provider's own catalogue (`tier1` describes the separate Tier 1
catalogue), its data plane files, and a required `authenticator`, which turns
each negotiation or transfer request's `Authorization` header into a consumer
party (see [`ConsumerAuthenticator`][mc_server.tier2.authentication.ConsumerAuthenticator]).
The server serves no way to obtain credentials itself. Whatever issues them
goes in `endpoints`, a list of [`Endpoint`][mc_server.server.Endpoint]s, each
an ASGI application at one exact origin-relative path, optionally with its own
error format for the request boundary. `startup_prototype.py` connects the
two with anonymous sessions:

```python
sessions = AnonymousSessions()
session_app = create_anonymous_session_app(sessions)
tier2 = Tier2Description(catalogue=tier2_catalogue, authenticator=sessions)
endpoints = [
    Endpoint(SESSION_DISCOVERY_PATH, session_app, error_response=session_error_response),
    Endpoint(SESSION_ENDPOINT_PATH, session_app, error_response=session_error_response),
]
```

`create_app` and `serve` take `utc_clock`, the provider's clock for agreement
timestamps and authentication expiry; give it the authenticator's clock when
that is not the system clock. Tier 0 needs exactly one DCAT-AP companion service
record in the store (a `Service` conforming to both the Materials Commons Tier
0 profile and DCAT-AP 3.0.1, as the prototype's): the Tier 0 catalogue is
served at the path of its endpoint URL, which must lie on the public origin.
Without Tier 0, the store must declare no such service, since the catalogues
would otherwise advertise a service that is not served.

Every deployment also answers Tier 1 discovery at `/.well-known/mc-tier1`,
with Tier 2 DSP version discovery at `/.well-known/dspace-version`, and
serves the files of `files` under `/files`. `serve` and `create_app` also
take the request and resource limits described in
[Untrusted input](untrusted-input.md), and
`allow_private_callback_addresses=True` for tests and closed networks whose
consumers call back to private addresses.
