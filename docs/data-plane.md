# Negotiated-access dataset

`dataset4` is held by this provider but has no `dcat:downloadURL`: the Tier 2
catalogue lists it with `dcat:accessURL` `<base>/dsp/data/dataset4.csv` and this
provider's DSP service as its `accessService`, and the Tier 1 and Tier 0
catalogues do not list it. Its bytes are served only to a started transfer:

1. Negotiate an agreement for it, and request a transfer under that agreement,
   with a session token as for any dataset.
2. The provider's `TransferStartMessage` carries the data address
   `{"endpoint": "<base>/dsp/data/dataset4.csv", "endpointProperties":
   [{"name": "authorization", "value": "<credential>"}, {"name": "authType",
   "value": "bearer"}]}` (DSP 2025-1).
3. Pull it: `curl -H "Authorization: Bearer <credential>" <base>/dsp/data/dataset4.csv`.
   A client that, like the Eclipse Dataspace Components data plane, sends the
   bare credential must prefix it with `Bearer `.

The credential is 256 random bits, of which the provider keeps only a SHA-256
digest. Every provider start mints a new one, including a provider resume after
a suspension, which ends the previous one. Nothing is revoked explicitly. Each
request checks live state, and the credential is accepted only while all of
these hold:

- the transfer is `STARTED`, or the start carrying the credential is still being
  delivered, so a consumer that pulls at once is not refused;
- the session has not expired;
- the dataset is still offered here, in the transfer's format and without a
  download URL.

Suspension, completion, termination (including the expiry sweep's), session
expiry and withdrawal therefore end access as they happen. A provider
suspension, completion or termination ends it from the moment the provider
starts sending its callback, and access stays ended when the callback cannot be
delivered, since a transfer out of sync with its consumer grants nothing. The credential of a failed start is refused
for the same reason. A consumer resume after a suspension restores the
credential the consumer already holds, since DSP sends no new data address
then. A provider that wants to refuse further pulls must therefore terminate:
a consumer can undo a provider suspension.

The data plane is part of the provider's application
([`create_tier2_app`][mc_server.tier2.api.create_tier2_app]), at `/data` below
its mount, but it is not a DSP endpoint. Failures answer as an RFC 6750
protected resource, with realm
`tag:materialscommons.eu,2026:dsp/prototype-data-plane`:

| Request | Response |
|---|---|
| No credential, or another scheme | `401`, `WWW-Authenticate: Bearer realm="..."` |
| More than one `Authorization` field, or `Bearer` without a credential | `400`, `error="invalid_request"` |
| A credential that grants nothing here, for any reason, or an unknown path | `401`, `error="invalid_token"`, always the same answer |
| Any method but `GET` and `HEAD`, on any path below `/dsp/data/` | `405`, `Allow: GET, HEAD` |
| An accepted credential, but the file cannot be read | `500`, `error="server_error"`, logged server-side |

Every response carries `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.

Known limits:
- The file is served whole, without `Range` or `ETag`.
- A consumer that loses its credential cannot have it re-sent: a repeated
  transfer request does not re-send a start (DSP 2025-1 says a provider SHOULD).
- As with all state here, credentials do not survive a restart.
