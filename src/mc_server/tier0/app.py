"""Serve the Materials Commons DCAT-AP GET Protocol Tier 0 from its OpenAPI contract.

The packaged ``openapi.yaml`` declares both Tier 0 operations: ``discovery``, the
well-known document at the origin, and ``catalogue``, the catalogue at the
endpoint the deployment chooses. Each application below serves one of them, so
that each can be mounted where it belongs.
"""

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

from httk.core.validation.iris import is_absolute_iri, is_https_url
from httk.serve.http import (
    ServeApp,
    best_quality_matching_parameters,
    parse_accept,
    parse_media_type,
)
from httk.serve.http.openapi import (
    OpenAPIContract,
    OpenAPIRequest,
    OpenAPIRequestError,
    OpenAPIResponse,
    create_openapi_app,
)
from httk.store import EntryStore

from mc_server.catalogue.service import CatalogService
from mc_server.profiles import DCAT_AP_3_0_1_PROFILE, DCAT_AP_MEDIA_TYPE, MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE


def _absolute_iri(field_name: str, value: object) -> str:
    if not isinstance(value, str) or not is_absolute_iri(value):
        raise ValueError(f"{field_name} must be an absolute IRI")
    return value


def _https_url(field_name: str, value: object) -> str:
    text = _absolute_iri(field_name, value)
    if not is_https_url(text):
        raise ValueError(f"{field_name} must be an absolute HTTPS URL")
    return text


@dataclass(frozen=True, slots=True)
class DcatAPDiscoveryService:
    """Declare one Tier 0 catalogue in the well-known discovery document.

    :param endpoint: Absolute HTTPS catalogue retrieval URL.
    :param catalogue_id: Absolute IRI of the retrieved ``dcat:Catalog``.
    :param service_id: Absolute IRI of its catalogue ``dcat:DataService``.
    :param dsp_version_discovery: Optional companion DSP version-discovery URL.
    """

    endpoint: str
    catalogue_id: str
    service_id: str
    dsp_version_discovery: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "endpoint", _https_url("endpoint", self.endpoint))
        object.__setattr__(self, "catalogue_id", _absolute_iri("catalogue_id", self.catalogue_id))
        object.__setattr__(self, "service_id", _absolute_iri("service_id", self.service_id))
        if self.dsp_version_discovery is not None:
            value = _https_url("dsp_version_discovery", self.dsp_version_discovery)
            if not value.endswith("/.well-known/dspace-version"):
                raise ValueError("dsp_version_discovery must end in /.well-known/dspace-version")
            object.__setattr__(self, "dsp_version_discovery", value)

    def as_entry(self) -> dict[str, str]:
        """Return this declaration's discovery service entry.

        :return: JSON-compatible Tier 0 discovery service entry.
        """
        value = {
            "version": "3.0.1",
            "profile": MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
            "endpoint": self.endpoint,
            "catalogueId": self.catalogue_id,
            "serviceId": self.service_id,
        }
        if self.dsp_version_discovery is not None:
            value["dspVersionDiscovery"] = self.dsp_version_discovery
        return value


type DcatAPDiscoveryServiceFactory = Callable[[], DcatAPDiscoveryService]

_CACHE_CONTROL = "public, max-age=60"
_DISCOVERY_MEDIA_TYPE = "application/json"
_PROFILE_LINK = f'<{MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE}>; rel="profile"'


def tier0_contract() -> OpenAPIContract:
    """Return the Tier 0 OpenAPI contract, with its discovery and catalogue schemas.

    :return: Contract parsed exclusively from package data, cached after the first call.
    """
    return OpenAPIContract.from_package("mc_server.tier0", contract=("openapi.yaml",), schemas=("profile",))


def _only(operation_id: str) -> OpenAPIContract:
    """Return the Tier 0 contract reduced to one operation, for an application serving only that one."""
    contract = tier0_contract()
    return replace(contract, operations=tuple(op for op in contract.operations if op.operation_id == operation_id))


def _no_request_errors(error: OpenAPIRequestError) -> OpenAPIResponse:
    """Re-raise: Tier 0 operations take no parameters or body, so the adapter never reports a request error."""
    raise error


def _accepts(accept: str | None, media_type: str) -> bool:
    """Report whether an ``Accept`` header admits ``media_type``; a missing or empty header admits anything."""
    if accept is None or not accept.strip():
        return True
    major, minor, parameters = parse_media_type(media_type)
    quality = best_quality_matching_parameters(parse_accept(accept), major, minor, parameters)
    return quality is not None and quality > 0


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    """Report whether an ``If-None-Match`` header matches ``etag``, weakly, or is ``*``."""
    if if_none_match is None:
        return False
    return any(candidate.strip().removeprefix("W/") in {"*", etag} for candidate in if_none_match.split(","))


def _get(
    request: OpenAPIRequest, document: Mapping[str, object], media_type: str, headers: Mapping[str, str]
) -> OpenAPIResponse:
    """Answer a static-file style ``GET``: ``406``, ``304`` or the document, with its ETag.

    Every header is fixed or derived from the document, never from the request.

    :param request: The request, read only for ``Accept`` and ``If-None-Match``.
    :param document: The document to serve.
    :param media_type: Its media type.
    :param headers: Further fixed response headers.
    :return: The response.
    """
    common = {"Vary": "Accept", "Access-Control-Allow-Origin": "*", "X-Content-Type-Options": "nosniff", **headers}
    if not _accepts(request.header("accept"), media_type):
        return OpenAPIResponse(406, headers=common)
    # The bytes Starlette's JSONResponse sends, so the ETag identifies the representation exactly.
    content = json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    etag = f'"{hashlib.sha256(content).hexdigest()}"'
    cacheable = {**common, "ETag": etag, "Cache-Control": _CACHE_CONTROL}
    if _etag_matches(request.header("if-none-match"), etag):
        return OpenAPIResponse(304, headers=cacheable)
    return OpenAPIResponse(body=document, media_type=media_type, headers=cacheable)


def create_dcat_ap_get_app(document: Mapping[str, object] | Callable[[], Mapping[str, object]]) -> ServeApp:
    """Serve a live DCAT-AP catalogue as the Tier 0 ``catalogue`` operation, at ``/``.

    ``GET`` and ``HEAD`` answer the catalogue with an ``ETag``, the Tier 0
    profile ``Link`` and ``Access-Control-Allow-Origin: *``; a matching
    ``If-None-Match`` answers ``304``, and an ``Accept`` excluding the DCAT-AP
    media type ``406``. The catalogue is checked against the contract's
    DCAT-AP catalogue schema before it is sent. Unrouted paths, including the
    trailing-slash variant, answer *httk-serve*'s plain ``404``.

    :param document: Fixed catalogue document or live zero-argument factory.
    :return: Mountable application, to be mounted at the catalogue endpoint.
    """

    def catalogue(request: OpenAPIRequest) -> OpenAPIResponse:
        current = document() if callable(document) else document
        return _get(request, current, DCAT_AP_MEDIA_TYPE, {"Link": _PROFILE_LINK})

    return create_openapi_app(_only("catalogue"), {"catalogue": catalogue}, request_error_handler=_no_request_errors)


def _tier0_catalogue(store: EntryStore) -> tuple[CatalogService, DcatAPDiscoveryServiceFactory]:
    """Read a store's Tier 1 catalogue and its one Tier 0 companion, and return the companion's live declaration.

    The companion is the one service publication, other than a catalogue's
    access service, claiming both the Tier 0 profile and DCAT-AP 3.0.1. Each
    declaration also requires the catalogue to list it as serving every
    dataset, as Tier 0 discovery declares the companion of that catalogue.
    """
    catalogue = CatalogService(store)
    publications = catalogue.publications()
    access_services = {item.catalogue.access_service_id for item in publications if item.catalogue is not None}
    companions = [
        item.service
        for item in publications
        if item.service is not None
        and item.service.id not in access_services
        and MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE in item.service.conforms_to
        and DCAT_AP_3_0_1_PROFILE in item.service.conforms_to
    ]
    if len(companions) != 1:
        raise ValueError("the store must hold exactly one Tier 0 DCAT-AP companion service publication")
    [companion] = companions

    def declaration() -> DcatAPDiscoveryService:
        profile = catalogue.profile
        listed = next((item for item in profile.dcat_data_services if item.id == companion.id), None)
        if listed is None or set(listed.serves_dataset_ids) != {item.dataset.id for item in profile.datasets}:
            raise ValueError("the Tier 1 catalogue must list its Tier 0 companion as serving every dataset")
        return DcatAPDiscoveryService(endpoint=listed.endpoint_url, catalogue_id=profile.id, service_id=listed.id)

    return catalogue, declaration


def create_tier0_app(store: EntryStore) -> ServeApp:
    """Create the Tier 0 catalogue application of a store.

    The catalogue is the store's Tier 1 catalogue (see
    [``CatalogService``][mc_server.catalogue.service.CatalogService]) in its
    DCAT-AP form, read live, as Tier 0 requires: the same catalogue, with the
    same identifier and services. The store must hold exactly one Tier 0
    companion: a service publication conforming to both
    [``MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE``][mc_server.profiles.MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE]
    and [``DCAT_AP_3_0_1_PROFILE``][mc_server.profiles.DCAT_AP_3_0_1_PROFILE],
    serving every dataset; mount the application at the path of its endpoint
    URL. The answers are those of
    [``create_dcat_ap_get_app``][mc_server.tier0.app.create_dcat_ap_get_app].

    :param store: Caller-owned store configured with the publication family.
    :return: Mountable application.
    :raises TypeError: If ``store`` is not an entry store.
    :raises ValueError: If the store holds no single Tier 1 catalogue or no
        single Tier 0 companion.
    """
    catalogue, _declaration = _tier0_catalogue(store)
    return create_dcat_ap_get_app(catalogue.dcat_catalogue)


def create_tier0_discovery_app(store: EntryStore) -> ServeApp:
    """Create the application answering Tier 0 discovery of a store at ``/.well-known/mc-dcat-ap``.

    The document declares the catalogue of
    [``create_tier0_app``][mc_server.tier0.app.create_tier0_app] at its
    companion's endpoint URL. It is read live, and is an internal error while
    the catalogue does not list that companion as serving every dataset. It
    carries no ``dspVersionDiscovery``:
    Tier 0 requires that URL to be a DSP ``/.well-known/dspace-version``, and
    a Tier 1 catalogue, which makes no DSP conformance claim, is discovered at
    ``/.well-known/mc-tier1`` instead.

    :param store: Caller-owned store configured with the publication family.
    :return: Application to compose at the origin root.
    :raises TypeError: If ``store`` is not an entry store.
    :raises ValueError: If the store holds no single Tier 1 catalogue or no
        single Tier 0 companion.
    """
    _catalogue, declaration = _tier0_catalogue(store)
    return create_discovery_app(declaration)


def create_discovery_app(
    service: DcatAPDiscoveryService | DcatAPDiscoveryServiceFactory,
) -> ServeApp:
    """Serve the Tier 0 ``discovery`` operation, ``/.well-known/mc-dcat-ap``, for one catalogue.

    The answers follow [``create_dcat_ap_get_app``][mc_server.tier0.app.create_dcat_ap_get_app],
    with ``application/json`` and no profile ``Link``.

    :param service: Fixed discovery declaration or live zero-argument factory.
    :return: Mountable application, to be mounted at the origin root.
    """

    def discovery(request: OpenAPIRequest) -> OpenAPIResponse:
        current = service() if callable(service) else service
        if not isinstance(current, DcatAPDiscoveryService):
            raise TypeError("discovery service factory must return DcatAPDiscoveryService")
        return _get(request, {"services": [current.as_entry()]}, _DISCOVERY_MEDIA_TYPE, {})

    return create_openapi_app(_only("discovery"), {"discovery": discovery}, request_error_handler=_no_request_errors)


__all__ = [
    "DcatAPDiscoveryService",
    "DcatAPDiscoveryServiceFactory",
    "create_dcat_ap_get_app",
    "create_discovery_app",
    "create_tier0_app",
    "create_tier0_discovery_app",
    "tier0_contract",
]
