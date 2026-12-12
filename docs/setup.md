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
  functions take an httk store configured with the DSP publication family and
  build that tier's applications from what the store holds. It holds no data
  of its own, and decides nothing about which tiers are served.
- [`startup_prototype.py`](https://github.com/MaterialsCommons-Staging/mc-server/blob/main/startup_prototype.py),
  at the top of the repository, is the prototype deployment. It builds an
  in-memory store with the four example datasets in `datasets/`, the
  catalogues and the services, hands the store to a separate call into
  `mc_server` for each tier, mounts each application where the store says it
  is served, and runs the result with uvicorn.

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
`prototype_store` publishes the datasets, catalogues and services in an
in-memory store, `prototype_app` builds and mounts the applications of each
tier, and `main` runs the result. A dataset published without an access
service is public: it is in the Tier 1 catalogue. The four example datasets
show each kind of publication:

- `dataset1` and `dataset2`: public files with a download URL under `/files`.
  These appear in all catalogues: Tier 2 at `/dsp/2025-1`, Tier 1 at
  `/mc-tier1/2025-1` and the Tier 0 companion at `/mc-dcat-ap/prototype/`.
- `dataset3`: a dataset held at a partner's DSP connector, published together
  with a service record for that connector. It appears only in the Tier 2
  catalogue.
- `dataset4`: a dataset served only to a started transfer by this provider's
  data plane under `/dsp/data` (see [Negotiated-access dataset](data-plane.md)). It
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
    store.save(MCDSPPublicationRecord(dataset=MCDSPDatasetPublication(mydataset, license=LICENSE)))
    ```

    `file_distribution` records the file's size and SHA-256 digest. CSV and
    JSON files get their format and media type automatically; for any other
    format, build the `DatasetDistribution` yourself with `format_iri` and
    `media_type_iri`, as `dataset3` does. `LICENSE` is CC BY 4.0; pass another
    licence IRI if yours differs.
3. Add the file to the `public_files` map in `prototype_app`, so that
   `/files/mydataset.csv` serves it. Only files listed there are served.
4. Update the `description` texts of the two catalogues published in
   `prototype_store`, which describe the catalogues' content.

To publish a dataset obtained only through this provider's connector, publish
it with `access_service_id=f"{base_url}/services/dsp"` and an access URL under
`/dsp/data`, and map that path, relative to `/dsp/data`, to the dataset and its
file in `data_plane_files` in `prototype_app`, as for `dataset4`.

The tests and the TCK fixture expect the four examples, so keep them when you
run `make test` or `make validate`.

## Serving another store

To serve other data, write a startup file of your own: create a publication
store, publish the datasets, a catalogue for each tier you serve and the
services, hand the store to the applications of those tiers, mount each where
the store says it is served, and run the result. A tier you build no
applications for is not served. This one serves Tier 1 alone:

```python
import uvicorn
from httk.core import Dataset, DatasetDistribution, Service
from httk.serve import ASGIAppMount, compose_asgi_apps
from httk.serve.http import create_file_map_app
from httk.store import Backend, SqlStore

from mc_server.publications import (
    MATERIALS_COMMONS_DSP_TIER1_PROFILE,
    MCDSP_PUBLICATION_DECLARATION,
    MCDSPCataloguePublication,
    MCDSPDatasetPublication,
    MCDSPPublicationRecord,
)
from mc_server.tier1 import create_tier1_app, create_tier1_discovery_app
from mc_server.well_known import create_well_known_app

base_url = "https://data.example.org"
participant_id = f"{base_url}/participants/me"

store = SqlStore(Backend.sqlite(), entry_families=(MCDSP_PUBLICATION_DECLARATION,))
mydataset = Dataset(
    id=f"{base_url}/datasets/mydataset",
    title="My dataset",
    description="What the dataset holds.",
    publisher_id=participant_id,
    publisher_name="My organisation",
    distributions=(DatasetDistribution(access_url="/files/mydataset.csv"),),
)
license = "http://creativecommons.org/licenses/by/4.0/"
store.save(MCDSPPublicationRecord(dataset=MCDSPDatasetPublication(mydataset, license=license)))

# The Tier 1 catalogue, served through a service whose endpoint is <mount>/2025-1.
service = Service(
    id=f"{base_url}/services/catalogue",
    title="My catalogue service",
    endpoint_url=f"{base_url}/mc-tier1/2025-1",
    conforms_to=(MATERIALS_COMMONS_DSP_TIER1_PROFILE,),
)
store.save(MCDSPPublicationRecord(service=service))
catalogue = MCDSPCataloguePublication(
    id=f"{base_url}/catalogues/main",
    title="My catalogue",
    description="What the catalogue holds.",
    participant_id=participant_id,
    access_service_id=service.id,
)
store.save(MCDSPPublicationRecord(catalogue=catalogue))

mounts = [
    ASGIAppMount("/mc-tier1", create_tier1_app(store)),
    ASGIAppMount("/files", create_file_map_app({"/mydataset.csv": "data/mydataset.csv"})),
    ASGIAppMount("/.well-known", create_well_known_app([create_tier1_discovery_app(store)])),
]
app = compose_asgi_apps(mounts)
uvicorn.run(app, port=8000)
```

The example store is an in-memory SQLite database. Any httk store configured
with
[`MCDSP_PUBLICATION_DECLARATION`][mc_server.publications.MCDSP_PUBLICATION_DECLARATION]
can be served, such as a persistent one. `app` is an ordinary ASGI
application, for tests or another ASGI server.

Each tier reads what it serves from the store, by what the publications
claim in their `conforms_to` (the IRIs are in
[`mc_server.publications`][mc_server.publications] and, for DSP,
[`mc_server.dsp`][mc_server.dsp]), and refuses to start unless it
finds exactly one of each:

| Tier | Reads from the store | Build | Mount |
| --- | --- | --- | --- |
| 1 | The catalogue whose access service claims the Tier 1 profile, of the datasets with no access service | [`create_tier1_app`][mc_server.tier1.api.create_tier1_app] | The path of the service's endpoint URL without `/2025-1`, such as `/mc-tier1` |
| | | [`create_tier1_discovery_app`][mc_server.tier1.api.create_tier1_discovery_app] | `/.well-known/mc-tier1-version`, in the `/.well-known` application |
| 0 | The same Tier 1 catalogue, and the DCAT-AP companion service, which claims the Tier 0 profile and DCAT-AP 3.0.1 | [`create_tier0_app`][mc_server.tier0.app.create_tier0_app] | The path of the companion's endpoint URL |
| | | [`create_tier0_discovery_app`][mc_server.tier0.app.create_tier0_discovery_app] | `/.well-known/mc-dcat-ap-version`, in the `/.well-known` application |
| 2 | The catalogue whose access service claims DSP, of every dataset | A [`Tier2Provider`][mc_server.tier2.provider.Tier2Provider]; [`create_tier2_app`][mc_server.tier2.api.create_tier2_app], which also serves the provider's data plane at `/data`, for datasets obtained only through the provider | The path of the service's endpoint URL without `/2025-1`, such as `/dsp` |
| | | [`create_tier2_discovery_app`][mc_server.tier2.api.create_tier2_discovery_app] | `/.well-known/dspace-version`, in the `/.well-known` application |

The store holds
[`MCDSPPublicationRecord`][mc_server.publications.MCDSPPublicationRecord]s,
each a dataset, a service or a catalogue. A catalogue
([`MCDSPCataloguePublication`][mc_server.publications.MCDSPCataloguePublication])
names the service it is served through. That service's endpoint URL
is where the catalogue answers, `<origin><mount>/2025-1`, and its `conforms_to`
says which catalogue it is. Each application must be mounted at the path the
store gives for it, since the catalogue builds its published URLs from it. A
catalogue that offers the DCAT-AP representation through `Accept` says so in
its service's `conforms_to`, with
[`MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION`][mc_server.publications.MATERIALS_COMMONS_DCAT_AP_CONTENT_NEGOTIATION]
and DCAT-AP 3.0.1, as both of the prototype's do. Tier 0 is the Tier 1
catalogue in DCAT-AP form, so it needs the Tier 1 catalogue in the store even
when Tier 1 itself is not served. Without Tier 0, publish no companion
service, since the catalogues would otherwise advertise a service that is not
served. Tier 1 makes no DSP conformance claim, and Tier 1 Section 6 forbids
`auth` on its discovery entry, so with Tier 2 as well there are two catalogues
in the store, each with its own service, identifiers and mount.

The provider takes a required `authenticator`, which turns each negotiation or
transfer request's `Authorization` header into a consumer party (see
[`ConsumerAuthenticator`][mc_server.tier2.authentication.ConsumerAuthenticator]).
The provider serves no way to obtain credentials itself; whatever issues them
is served beside it. `startup_prototype.py` uses anonymous sessions, and gives
the provider the sessions' clock for agreement timestamps and session expiry:

```python
sessions = AnonymousSessions()
provider = Tier2Provider(store, authenticator=sessions, utc_clock=sessions.clock)
mounts = [
    ...,
    ASGIAppMount("/mc-anonymous-session", create_anonymous_session_app(sessions)),
    ASGIAppMount(
        "/.well-known",
        create_well_known_app([..., create_anonymous_session_discovery_app("/mc-anonymous-session/")]),
    ),
]
```

The token endpoint is the root of its mount, `/mc-anonymous-session/`, and
its discovery document announces that path.
[`create_well_known_app`][mc_server.well_known.create_well_known_app] combines
the applications that answer well-known documents under one `/.well-known`
mount, since each document is one exact path, which cannot be a mount of its
own: *httk-serve*'s `compose_asgi_apps` answers a bare mount path with a
redirect to its trailing-slash form. `create_tier1_app` and `Tier2Provider` also take the
catalogue's `page_size`, and with the session application the request and
resource limits described in [Untrusted input](untrusted-input.md);
`Tier2Provider` also takes `allow_private_callback_addresses=True` for tests
and closed networks whose consumers call back to private addresses.
