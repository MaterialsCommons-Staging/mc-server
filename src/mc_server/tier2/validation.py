"""Load and validate the bundled DSP and local profile schemas offline."""

from functools import cache
from typing import Any

from httk.serve.http.openapi import (
    OpenAPIContract,
    OpenAPISchemaError,
    OpenAPISchemaRegistry,
    load_packaged_contract,
    packaged_schema_documents,
    parse_openapi_operations,
)

_CONTRACT_PACKAGE = "mc_server.tier2"
_UPSTREAM_SCHEMAS_PACKAGE = "mc_server.dsp_schemas"


class DspSchemaError(ValueError):
    """Report a DSP schema-validation failure."""


def _normalized_references(value: Any) -> Any:
    """Correct the three pinned upstream JSON-Pointer fragment typos in memory."""
    if isinstance(value, dict):
        return {key: _normalized_references(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_normalized_references(child) for child in value]
    if isinstance(value, str) and ".json#definitions/" in value:
        return value.replace(".json#definitions/", ".json#/definitions/")
    return value


@cache
def mcdsp_contract() -> OpenAPIContract:
    """Return the cached bundled DSP OpenAPI contract and offline schema registry.

    :return: Contract parsed exclusively from package data.
    :raises DspSchemaError: If any bundled schema document is invalid.
    """
    try:
        document = load_packaged_contract(_CONTRACT_PACKAGE, "openapi.yaml")
        documents = (
            *packaged_schema_documents(_UPSTREAM_SCHEMAS_PACKAGE),
            *packaged_schema_documents(_CONTRACT_PACKAGE, "profile"),
        )
        registry = OpenAPISchemaRegistry(_normalized_references(item) for item in documents)
        return OpenAPIContract(parse_openapi_operations(document), registry, document)
    except OpenAPISchemaError as error:
        raise DspSchemaError(str(error)) from error


__all__ = [
    "DspSchemaError",
    "mcdsp_contract",
]
