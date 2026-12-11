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
  without running it) serves the dataset and service publications of any httk
  store configured with the DSP publication family, at the tiers you select.
  It holds no data of its own.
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

The prototype's datasets are configured in `prototype_store` in
`startup_prototype.py`. The four examples show each kind of publication:

- `dataset1` and `dataset2`: public files with a download URL under `/files`.
  These appear in all catalogues: Tier 2 at `/dsp/2025-1`, Tier 1 at
  `/dsp/tier1/2025-1` and the Tier 0 companion at `/mc-dcat-ap/prototype/`.
- `dataset3`: a dataset held at a partner's DSP connector, published together
  with a service record for that connector. It appears only in the Tier 2
  catalogue.
- `dataset4`: a dataset served only to a started transfer by this provider's
  data plane under `/data` (see [Negotiated-access dataset](data-plane.md)). It
  appears only in the Tier 2 catalogue.

To publish a file of your own for download:

1. Put the file in `datasets/`, and add a path constant for it next to
   `DATASET1`.
2. Add a publication to the `publications` tuple in `prototype_store`:

    ```python
    MCDSPDatasetPublication(
        _dataset(
            base,
            "mydataset",
            "My dataset",
            "What the dataset holds.",
            "/files/mydataset.csv",
            MYDATASET,
        ),
        license=LICENSE,
    ),
    ```

    The identifier becomes `<base>/datasets/mydataset`, and `_dataset` records
    the file's size and SHA-256 digest. CSV and JSON files get their format and
    media type automatically; for any other format, build the `Dataset` and its
    `DatasetDistribution` yourself with `format_iri` and `media_type_iri`, as
    `dataset3` does. `LICENSE` is CC BY 4.0; pass another licence IRI if yours
    differs.
3. Add the file to the `files` map in `_deployment`, so that
   `/files/mydataset.csv` serves it. Only files listed there are served.
4. Update the `catalog_description` texts of the two catalogue descriptions in
   `_deployment`, which describe the catalogues' content.

To publish a dataset obtained only through this provider's connector, give its
publication `access_service_id=f"{base}/services/dsp"` and an access URL under
`/data`, and map that path to the dataset and its file in `data_plane_files`,
as for `dataset4`.

The tests and the TCK fixture expect the four examples, so keep them when you
run `make test` or `make validate`.

## Serving another store

To serve other data, write a startup file of your own: build an httk store
configured with the DSP publication family, save a
[`MCDSPPublicationRecord`][mc_server.publications.MCDSPPublicationRecord] for
every dataset and service to publish, and call `serve`:

```python
from httk.store import Backend, SqlStore

from mc_server import CatalogueDescription, serve
from mc_server.publications import MCDSP_PUBLICATION_DECLARATION

base = "https://data.example.org"
store = SqlStore(Backend.sqlite(), entry_families=(MCDSP_PUBLICATION_DECLARATION,))
# ... save an MCDSPPublicationRecord for each dataset and service ...

serve(
    store,
    base,
    participant_id=f"{base}/participants/me",
    tier1=CatalogueDescription(
        catalog_id=f"{base}/catalogues/main",
        catalog_title="My catalogue",
        catalog_description="What the catalogue holds.",
        service_id=f"{base}/services/dsp",
        service_title="My DSP catalogue service",
    ),
    tiers={1},
    files={"/mydataset.csv": "data/mydataset.csv"},
    port=8000,
)
```

`tiers` selects what is served; every tier builds on Tier 1:

| `tiers` | Serves |
| --- | --- |
| `{1}` | The Tier 1 catalogue at `/dsp`, its endpoints at `/dsp/2025-1` |
| `{0, 1}` | As `{1}`, plus the Tier 0 DCAT-AP catalogue and its well-known discovery at the origin root |
| `{1, 2}` | The Tier 2 provider at `/dsp/2025-1`, with its catalogue of every dataset, contract negotiation, transfer, the anonymous-session endpoint `/dsp/session` and, given `data_plane_files`, the data plane under `/data`; and the Tier 1 catalogue of the Tier 1-conforming datasets at `/dsp/tier1/2025-1` |
| `{0, 1, 2}` | All of the above, as the prototype serves |

With Tier 2, `tier2` describes the provider's own catalogue, and `tier1` the
separate Tier 1 catalogue. Tier 0 needs exactly one DCAT-AP companion service
record in the store (a `Service` conforming to both the Materials Commons Tier
0 profile and DCAT-AP 3.0.1, as the prototype's): the Tier 0 catalogue is
served at the path of its endpoint URL, which must lie on the public origin.
Without Tier 0, the store must declare no such service, since the catalogues
would otherwise advertise a service that is not served.

Every deployment also answers DSP version discovery at the origin root, and
serves the files of `files` under `/files`. `serve` and `create_app` also
take the request and resource limits described in
[Untrusted input](untrusted-input.md), and
`allow_private_callback_addresses=True` for tests and closed networks whose
consumers call back to private addresses.
