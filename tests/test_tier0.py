"""Checks for the Materials Commons DCAT-AP GET Protocol Tier 0 package."""

from importlib.resources import files

import pytest
from starlette.testclient import TestClient

from mc_server.tier0 import (
    DCAT_AP_MEDIA_TYPE,
    MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
    DcatAPDiscoveryService,
    create_dcat_ap_get_app,
    create_discovery_app,
)


def test_dcat_get_package_is_dsp_independent_and_uses_generic_http_apps() -> None:
    implementation = files("mc_server.tier0").joinpath("app.py").read_text(encoding="utf-8")
    # The GET-protocol layer must not reference the DSP layer: keep the
    # tier0 package independent of tier2 (no imports, no names).
    assert "tier2" not in implementation
    assert "httk.serve.http" in implementation
    assert "httk.core.validation.iris" in implementation
    catalogue = {"@context": {}, "@id": "https://provider.example/catalogues/public"}
    service = DcatAPDiscoveryService(
        endpoint="https://provider.example/catalogue/",
        catalogue_id="https://provider.example/catalogues/public",
        service_id="urn:uuid:catalogue-service",
        dsp_version_discovery=("https://provider.example/dsp/.well-known/dspace-version"),
    )
    with TestClient(create_dcat_ap_get_app(catalogue)) as client:
        response = client.get("/", headers={"Accept": "application/ld+json"})
    assert response.status_code == 200
    assert response.headers["content-type"] == DCAT_AP_MEDIA_TYPE
    assert response.headers["link"] == (f'<{MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE}>; rel="profile"')

    with TestClient(create_discovery_app(service)) as client:
        response = client.get("/.well-known/mc-dcat-ap")
        head = client.head("/.well-known/mc-dcat-ap")
        cached = client.get(
            "/.well-known/mc-dcat-ap",
            headers={"If-None-Match": f'W/{response.headers["etag"]}, "other"'},
        )
    assert response.json() == {
        "services": [
            {
                "version": "3.0.1",
                "profile": MATERIALS_COMMONS_DCAT_AP_TIER0_PROFILE,
                "endpoint": "https://provider.example/catalogue/",
                "catalogueId": "https://provider.example/catalogues/public",
                "serviceId": "urn:uuid:catalogue-service",
                "dspVersionDiscovery": ("https://provider.example/dsp/.well-known/dspace-version"),
            }
        ]
    }
    assert head.status_code == 200 and head.content == b""
    assert cached.status_code == 304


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
