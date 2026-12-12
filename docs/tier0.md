# The Tier 0 contract

Tier 0, the Materials Commons DCAT-AP GET Protocol, is served from this
OpenAPI contract, which ships with the `mc_server.tier0` package
(`tier0_contract()` loads it). It declares both Tier 0 operations:

- `discovery`, the well-known document `/.well-known/mc-dcat-ap-version`. Its
  path, `/mc-dcat-ap-version`, is relative to `/.well-known`, where its
  application is mounted; and
- `catalogue`, the DCAT-AP catalogue. Its path `/` is relative to the
  catalogue endpoint that the discovery document announces, since Tier 0
  prescribes no catalogue path. The prototype serves it at
  `/mc-dcat-ap/prototype/`.

Both answer `GET` and `HEAD` like static files: an `ETag` that is the SHA-256
of the body, `Cache-Control: public, max-age=60`, `Vary: Accept` and
`Access-Control-Allow-Origin: *`, with `304` for a matching `If-None-Match`
and a bodyless `406` for an `Accept` that excludes the media type. The
catalogue also carries the Tier 0 profile `Link`. Every response body is
checked against its schema before it is sent.

```yaml title="src/mc_server/tier0/openapi.yaml"
--8<-- "src/mc_server/tier0/openapi.yaml"
```

The discovery document:

```json title="src/mc_server/tier0/profile/discovery-schema.json"
--8<-- "src/mc_server/tier0/profile/discovery-schema.json"
```

The catalogue schema, `dcat-ap-catalogue-schema.json`, extends
`dcat-ap-catalogue-base-schema.json`. Both live in `src/mc_server/tier0/profile/`,
and the Tier 1 and Tier 2 contracts use them for their DCAT-AP
representations too. Their `$id`s are under
`tag:materialscommons.eu,2026:mc-dcat-ap/prototype-tier-0/schema/`.
