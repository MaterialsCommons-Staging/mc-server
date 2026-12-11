# Setting up a server

## Install

*mc-server* needs Python 3.12 or later. Preferably work in a Python
virtual environment, then do:

```bash
git clone https://github.com/MaterialsCommons-Staging/mc-server
cd mc-server
python -m pip install -e .
```

The editable install (`-e`) lets you edit the server's configuration in place,
as described below.

## Running

```bash
MC_SERVER_BASE_URL=https://data.example.org mc-server
```

`mc-server` serves the composed application with uvicorn. It reads three
environment variables:

| Variable | Default | Meaning |
| --- | --- | --- |
| `MC_SERVER_BASE_URL` | `https://localhost:8000` | The public HTTPS origin, used in every published identifier and URL |
| `MC_DSP_HOST` | `127.0.0.1` | The interface to listen on |
| `MC_DSP_PORT` | `8000` | The port to listen on |

The server speaks plain HTTP and is meant to run behind an HTTPS-terminating
proxy that serves `MC_SERVER_BASE_URL`. All negotiation, agreement, transfer
and session state is held in memory, so a restart loses it.

To set other options, compose the application yourself and serve it with any
ASGI server:

```python
import uvicorn

from mc_server import create_app

app = create_app("https://data.example.org", limits={"request_body_bytes": 256 * 1024})
uvicorn.run(app, host="127.0.0.1", port=8000)
```

[`create_app`][mc_server.server.create_app] takes the request and resource
limits described in [Untrusted input](untrusted-input.md), and
`allow_private_callback_addresses=True` for tests and closed networks whose
consumers call back to private addresses.

## Adding your own datasets

The published datasets are configured in code, in `create_app` in
`src/mc_server/server.py`. The four examples show each kind of publication:

- `dataset1` and `dataset2`: public files with a download URL under `/files`.
  These appear in all catalogues: Tier 2 at `/dsp/2025-1`, Tier 1 at `/dsp/tier1/2025-1` and
  the Tier 0 companion at `/mc-dcat-ap/prototype/`.
- `dataset3`: a dataset held at a partner's DSP connector, published together
  with a service record for that connector. It appears only in the Tier 2
  catalogue.
- `dataset4`: a dataset served only to a started transfer by this provider's
  data plane under `/data` (see [Negotiated-access dataset](data-plane.md)). It
  appears only in the Tier 2 catalogue.

To publish a file of your own for download:

1. Put the file in `src/mc_server/`, next to `dataset1.csv`, and add a path
   constant for it next to `DATASET1`. For a non-editable install, also list
   the file under `[tool.setuptools.package-data]` in `pyproject.toml`.
2. Add a publication to the `publications` tuple in `create_app`:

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
3. Add the file to the `create_file_map_app({...})` map, so that
   `/files/mydataset.csv` serves it. Only files listed there are served.
4. Update the `catalog_description` texts of the two `Tier1Config`s, which
   describe the catalogue's content.

To publish a dataset obtained only through this provider's connector, give its
publication `access_service_id=dsp_service` and an access URL under `/data`,
and map that path to the dataset and its file in `create_data_plane_app`, as
for `dataset4`.

The tests and the TCK fixture expect the four examples, so keep them when you
run `make test` or `make validate`.
