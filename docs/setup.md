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

- The `mc_server` package is generic. Each tier is a package of its own, whose
  functions build that tier's applications over the dataset and service
  publications of any httk store configured with the DSP publication family.
  It holds no data of its own, and decides nothing about which tiers are
  served or where.
- [`startup_prototype.py`](https://github.com/MaterialsCommons-Staging/mc-server/blob/main/startup_prototype.py),
  at the top of the repository, is the prototype deployment. It builds an
  in-memory store with the four example datasets in `datasets/` and the
  services they refer to, builds the applications of every tier with
  separate calls into `mc_server`, mounts each at a path it chooses, and runs
  the result with uvicorn.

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
`prototype_app` builds and mounts the applications of each tier, and `main`
runs the result. The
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
3. Add the file to the `public_files` map in `prototype_app`, so that
   `/files/mydataset.csv` serves it. Only files listed there are served.
4. Update the `catalog_description` texts of the two catalogue configurations
   in `prototype_app`, which describe the catalogues' content.

To publish a dataset obtained only through this provider's connector, publish
it with `access_service_id=f"{base_url}/services/dsp"` and an access URL under
`/data`, and map that path to the dataset and its file in `data_plane_files`
in `prototype_app`, as for `dataset4`.

The tests and the TCK fixture expect the four examples, so keep them when you
run `make test` or `make validate`.

## Serving another store

To serve other data, write a startup file of your own: create a publication
store, publish every dataset and service in it, build the applications of the
tiers you want, mount each at a path of your choice, and run the result. A
tier you build no applications for is not served. This one serves Tier 1
alone:

```python
import uvicorn
from httk.core import Dataset, DatasetDistribution
from httk.serve import ASGIAppMount, compose_asgi_apps
from httk.serve.http import create_file_map_app

from mc_server.origin import create_origin_app
from mc_server.publications import create_publication_store, publish_dataset
from mc_server.tier1 import CatalogService, Tier1Config, create_tier1_app, create_tier1_discovery_app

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

catalogue = CatalogService(
    Tier1Config(
        public_base_url=base_url,
        participant_id=f"{base_url}/participants/me",
        catalog_id=f"{base_url}/catalogues/main",
        catalog_title="My catalogue",
        catalog_description="What the catalogue holds.",
        service_id=f"{base_url}/services/catalogue",
        service_title="My catalogue service",
        dsp_mount="/mc-tier1",
        dcat_ap_content_negotiation=True,
    ),
    store=store,
)

mounts = [
    ASGIAppMount("/mc-tier1", create_tier1_app(catalogue)),
    ASGIAppMount("/files", create_file_map_app({"/mydataset.csv": "data/mydataset.csv"})),
]
origin = create_origin_app([create_tier1_discovery_app(catalogue)])
app = compose_asgi_apps(mounts, root=ASGIAppMount("/", origin))
uvicorn.run(app, port=8000)
```

Any httk store configured with
[`MCDSP_PUBLICATION_DECLARATION`][mc_server.publications.MCDSP_PUBLICATION_DECLARATION]
can be served, such as a persistent one. `app` is an ordinary ASGI
application, for tests or another ASGI server.

Each tier's applications:

| Tier | Build | Mount |
| --- | --- | --- |
| 1 | A [`CatalogService`][mc_server.tier1.catalogue.CatalogService] of the Tier 1-conforming datasets; [`create_tier1_app`][mc_server.tier1.api.create_tier1_app] | At its configuration's `dsp_mount`, such as `/mc-tier1` |
| | [`create_tier1_discovery_app`][mc_server.tier1.api.create_tier1_discovery_app] | `/.well-known/mc-tier1`, in the origin application |
| 0 | [`create_dcat_ap_get_app`][mc_server.tier0.app.create_dcat_ap_get_app] of the Tier 1 catalogue's `dcat_catalogue` | At the path of the endpoint URL of the store's DCAT-AP companion service |
| | [`create_discovery_app`][mc_server.tier0.app.create_discovery_app] of the Tier 1 catalogue's `dcat_ap_discovery` | `/.well-known/mc-dcat-ap`, in the origin application |
| 2 | An [`MCDSPProvider`][mc_server.tier2.provider.MCDSPProvider], whose catalogue lists every dataset; [`create_dsp_app`][mc_server.tier2.api.create_dsp_app] | At its configuration's `dsp_mount`, such as `/dsp` |
| | [`create_dsp_discovery_app`][mc_server.tier2.api.create_dsp_discovery_app] | `/.well-known/dspace-version`, in the origin application |
| | [`create_data_plane_app`][mc_server.tier2.data_plane.create_data_plane_app], if a dataset is obtained only through the provider | The path its distributions' access URLs name, such as `/data` |

A configuration's `dsp_mount` must be the path its application is mounted at,
since the catalogue builds its published URLs from it. Tier 0 needs exactly
one DCAT-AP companion service record in the store (a `Service` conforming to
both the Materials Commons Tier 0 profile and DCAT-AP 3.0.1, as the
prototype's), and its catalogue must be mounted at the path of that service's
endpoint URL. Without Tier 0, publish no such service, since the catalogues
would otherwise advertise a service that is not served. Tier 1 makes no DSP
conformance claim, and Tier 1 Section 6 forbids `auth` on its discovery entry,
so with Tier 2 as well the Tier 1 catalogue stays a separate
`CatalogService`, with its own service and catalogue identifiers and its own
mount, outside the provider's.

The provider takes a required `authenticator`, which turns each negotiation or
transfer request's `Authorization` header into a consumer party (see
[`ConsumerAuthenticator`][mc_server.tier2.authentication.ConsumerAuthenticator]).
The provider serves no way to obtain credentials itself; whatever issues them
is served beside it. `startup_prototype.py` uses anonymous sessions, and gives
the provider the sessions' clock for agreement timestamps and session expiry:

```python
sessions = AnonymousSessions()
provider = MCDSPProvider(tier2_config, authenticator=sessions, store=store, utc_clock=sessions.clock)
origin = create_origin_app([..., create_anonymous_session_app(sessions)])
```

[`create_origin_app`][mc_server.origin.create_origin_app] combines the
applications that answer fixed paths of the origin, such as well-known
documents, which cannot be mounts of their own: *httk-serve*'s
`compose_asgi_apps` answers a bare mount path with a redirect to its
trailing-slash form. The factories, and `MCDSPProvider`, take the request and
resource limits described in [Untrusted input](untrusted-input.md);
`MCDSPProvider` also takes `allow_private_callback_addresses=True` for tests
and closed networks whose consumers call back to private addresses.
