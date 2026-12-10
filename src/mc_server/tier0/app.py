"""Serve the Materials Commons DCAT-AP GET Protocol Tier 0."""

from collections.abc import Callable
from dataclasses import dataclass

from httk.core.validation.iris import is_absolute_iri, is_https_url
from httk.serve.http import (
    JsonDocument,
    JsonDocumentFactory,
    ServeApp,
    json_get_app,
    jsonld_get_app,
)

DCAT_AP_3_0_1_PROFILE = "https://semiceu.github.io/DCAT-AP/releases/3.0.1/"
# Provisional prototype identifier: RFC 4151 tag URI, pending the DSP/DCAT-AP working-group
# decision; see the mc-dsp-tiers specs (materials-commons-dcat-ap-get-protocol-tier-0.md).
MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE = "tag:materialscommons.eu,2026:mc-dcat-ap/prototype-tier-0"
DCAT_AP_MEDIA_TYPE = f'application/ld+json; profile="{DCAT_AP_3_0_1_PROFILE}"'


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


def _without_slash_redirects(app: ServeApp) -> ServeApp:
    """Disable trailing-slash redirects, whose ``Location`` Starlette builds from the request's ``Host``."""
    app.router.redirect_slashes = False
    return app


def create_dcat_ap_get_app(document: JsonDocument | JsonDocumentFactory) -> ServeApp:
    """Serve a live DCAT-AP catalogue projection.

    A trailing-slash variant of the route is not redirected; it answers ``404``.

    :param document: Fixed catalogue document or live zero-argument factory.
    :return: Mountable profiled JSON-LD retrieval application.
    """
    return _without_slash_redirects(
        jsonld_get_app(
            document,
            media_type=DCAT_AP_MEDIA_TYPE,
            profile=MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
        )
    )


def create_discovery_app(
    service: DcatAPDiscoveryService | DcatAPDiscoveryServiceFactory,
) -> ServeApp:
    """Expose one Tier 0 catalogue through origin-level discovery.

    A trailing-slash variant of the route is not redirected; it answers ``404``.

    :param service: Fixed discovery declaration or live zero-argument factory.
    :return: Mountable well-known JSON discovery application.
    """

    def discovery_document() -> dict[str, object]:
        current = service() if callable(service) else service
        if not isinstance(current, DcatAPDiscoveryService):
            raise TypeError("discovery service factory must return DcatAPDiscoveryService")
        return {"services": [current.as_entry()]}

    return _without_slash_redirects(json_get_app(discovery_document, path="/.well-known/mc-dcat-ap"))


__all__ = [
    "DCAT_AP_3_0_1_PROFILE",
    "DCAT_AP_MEDIA_TYPE",
    "MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE",
    "DcatAPDiscoveryService",
    "DcatAPDiscoveryServiceFactory",
    "create_dcat_ap_get_app",
    "create_discovery_app",
]
