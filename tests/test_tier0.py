"""Checks for the Materials Commons DCAT-AP GET Protocol Tier 0 package."""

import hashlib
from importlib.resources import files

import pytest
from httk.serve.jsondata import JsonValue
from prototype_app import create_prototype_app
from starlette.testclient import TestClient

from mc_server.catalogue import CatalogService
from mc_server.profiles import DCAT_AP_MEDIA_TYPE, MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE
from mc_server.tier0 import DcatAPDiscoveryService, create_dcat_ap_get_app, create_discovery_app, tier0_contract


def _catalogue() -> dict[str, JsonValue]:
    """Return a real DCAT-AP catalogue, which the contract's schema admits."""
    return CatalogService(create_prototype_app("https://provider.example").state.store).dcat_catalogue()


SERVICE = DcatAPDiscoveryService(
    endpoint="https://provider.example/catalogue/",
    catalogue_id="https://provider.example/catalogues/public",
    service_id="urn:uuid:catalogue-service",
)


def test_tier0_imports_no_dsp_tier_and_is_served_from_its_contract() -> None:
    implementation = files("mc_server.tier0").joinpath("app.py").read_text(encoding="utf-8")
    # Tier 0 reads the shared catalogue, never the DSP tiers.
    assert "mc_server.tier1" not in implementation
    assert "mc_server.tier2" not in implementation
    assert {
        (operation.method, operation.path, operation.operation_id) for operation in tier0_contract().operations
    } == {
        ("get", "/.well-known/mc-dcat-ap", "discovery"),
        ("get", "/", "catalogue"),
    }


def test_the_catalogue_answers_like_a_static_file() -> None:
    catalogue = _catalogue()
    with TestClient(create_dcat_ap_get_app(lambda: catalogue)) as client:
        response = client.get("/", headers={"Accept": "application/ld+json"})
        head = client.head("/")
        cached = client.get("/", headers={"If-None-Match": f'"other", W/{response.headers["etag"]}'})
        unacceptable = client.get("/", headers={"Accept": "application/json"})
        assert client.post("/").status_code == 405
        assert client.get("/x").status_code == 404
    assert response.status_code == 200
    assert response.json() == catalogue
    assert response.headers["content-type"] == DCAT_AP_MEDIA_TYPE
    assert response.headers["link"] == f'<{MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE}>; rel="profile"'
    assert response.headers["access-control-allow-origin"] == "*"
    assert response.headers["cache-control"] == "public, max-age=60"
    assert response.headers["etag"] == f'"{hashlib.sha256(response.content).hexdigest()}"'
    assert (head.status_code, head.content) == (200, b"")
    assert {name: head.headers[name] for name in ("etag", "link", "content-type", "content-length")} == {
        name: response.headers[name] for name in ("etag", "link", "content-type", "content-length")
    }
    assert (cached.status_code, cached.content, cached.headers["etag"]) == (304, b"", response.headers["etag"])
    assert (unacceptable.status_code, unacceptable.content) == (406, b"")
    assert unacceptable.headers["vary"] == "Accept"


def test_a_catalogue_breaking_the_dcat_ap_schema_is_never_sent() -> None:
    with TestClient(create_dcat_ap_get_app({"@context": {}, "@id": "x"}), raise_server_exceptions=False) as client:
        assert client.get("/").status_code == 500


def test_the_discovery_document_answers_like_a_static_file() -> None:
    with TestClient(create_discovery_app(SERVICE)) as client:
        response = client.get("/.well-known/mc-dcat-ap")
        head = client.head("/.well-known/mc-dcat-ap")
        cached = client.get("/.well-known/mc-dcat-ap", headers={"If-None-Match": response.headers["etag"]})
        unacceptable = client.get("/.well-known/mc-dcat-ap", headers={"Accept": "text/html"})
        assert client.get("/.well-known/mc-dcat-ap/").status_code == 404
    assert response.json() == {
        "services": [
            {
                "version": "3.0.1",
                "profile": MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
                "endpoint": "https://provider.example/catalogue/",
                "catalogueId": "https://provider.example/catalogues/public",
                "serviceId": "urn:uuid:catalogue-service",
            }
        ]
    }
    tier0_contract().validate(
        "tag:materialscommons.eu,2026:mc-dcat-ap/prototype-tier-0/schema/discovery", response.json()
    )
    assert response.headers["content-type"] == "application/json"
    assert response.headers["access-control-allow-origin"] == "*"
    assert "link" not in response.headers
    assert (head.status_code, head.content) == (200, b"")
    assert cached.status_code == 304
    assert unacceptable.status_code == 406


def test_a_discovery_entry_with_dsp_version_discovery_validates() -> None:
    entry = DcatAPDiscoveryService(
        endpoint="https://provider.example/catalogue/",
        catalogue_id="https://provider.example/catalogues/public",
        service_id="urn:uuid:catalogue-service",
        dsp_version_discovery="https://provider.example/dsp/.well-known/dspace-version",
    ).as_entry()
    tier0_contract().validate(
        "tag:materialscommons.eu,2026:mc-dcat-ap/prototype-tier-0/schema/discovery", {"services": [entry]}
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("endpoint", "http://provider.example/catalogue"),
        ("catalogue_id", "relative"),
        ("service_id", "bad%escape"),
        ("dsp_version_discovery", "https://provider.example/dsp/versions"),
    ],
)
def test_dcat_discovery_declaration_rejects_invalid_identifiers(field: str, value: str) -> None:
    values = {
        "endpoint": "https://provider.example/catalogue/",
        "catalogue_id": "https://provider.example/catalogues/public",
        "service_id": "urn:uuid:catalogue-service",
        "dsp_version_discovery": ("https://provider.example/dsp/.well-known/dspace-version"),
    }
    values[field] = value
    with pytest.raises(ValueError, match=field):
        DcatAPDiscoveryService(**values)
