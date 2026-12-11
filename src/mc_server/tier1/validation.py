"""Load the bundled DSP contracts and offline schema registries."""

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


def load_dsp_contract(contract_package: str, *profile_packages: str) -> OpenAPIContract:
    """Parse one packaged DSP OpenAPI contract over an offline schema registry.

    The registry holds the vendored upstream schemas plus the local profile
    schemas shipped under ``profile/`` in each of ``profile_packages``.

    :param contract_package: Package shipping the ``openapi.yaml`` contract.
    :param *profile_packages: Packages whose ``profile/`` schemas the contract references.
    :return: Contract parsed exclusively from package data.
    :raises DspSchemaError: If any bundled schema document is invalid.
    """
    try:
        document = load_packaged_contract(contract_package, "openapi.yaml")
        documents = packaged_schema_documents(_UPSTREAM_SCHEMAS_PACKAGE) + tuple(
            item for package in profile_packages for item in packaged_schema_documents(package, "profile")
        )
        registry = OpenAPISchemaRegistry(_normalized_references(item) for item in documents)
        return OpenAPIContract(parse_openapi_operations(document), registry, document)
    except OpenAPISchemaError as error:
        raise DspSchemaError(str(error)) from error


@cache
def tier1_contract() -> OpenAPIContract:
    """Return the cached Tier 1 catalogue contract with its three operations.

    :return: Contract parsed exclusively from package data.
    """
    return load_dsp_contract("mc_server.tier1", "mc_server.tier0", "mc_server.tier1")


__all__ = [
    "DspSchemaError",
    "load_dsp_contract",
    "tier1_contract",
]
