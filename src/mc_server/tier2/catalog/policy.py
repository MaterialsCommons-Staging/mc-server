"""Public catalogue-policy seam shared by the built-in DSP catalogue profiles."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from httk.serve.http.fields import validated_headers
from httk.serve.jsondata import JsonValue

from mc_server.publications import MCDSPPublicationRecord

from .config import MCDSPProviderConfig
from .models import CatalogueProfile, DatasetProfile, OfferProfile


@dataclass(frozen=True, slots=True)
class DspCatalogueRepresentation:
    """Describe one selected HTTP representation of a catalogue response.

    :param media_type: Exact response media type declared by the DSP OpenAPI contract.
    :param alternate: Whether the policy should render its alternate catalogue projection.
    :param headers: Additional response headers as immutable name-value pairs.
    """

    media_type: str
    alternate: bool = False
    headers: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.media_type, str)
            or "/" not in self.media_type
            or not self.media_type.strip()
            or "\r" in self.media_type
            or "\n" in self.media_type
        ):
            raise ValueError("catalogue representation media_type must be a non-empty media type")
        validated_headers(self.headers)


@runtime_checkable
class DspCataloguePolicy(Protocol):
    """Define the replaceable publication-profile part of a DSP provider.

    Implementations own catalogue snapshot requirements, catalogue and dataset
    serialization, offer serialization, filter policy, and selection of an
    optional alternate catalogue representation. The provider continues to own
    live publication retrieval and all DSP negotiation and transfer mechanics.
    """

    def build_profile(
        self,
        config: MCDSPProviderConfig,
        publications: tuple[MCDSPPublicationRecord, ...],
    ) -> CatalogueProfile:
        """Build and validate one immutable live catalogue snapshot."""
        ...

    def validate_catalogue_request(
        self,
        config: MCDSPProviderConfig,
        message: Mapping[str, object],
    ) -> None:
        """Validate profile-specific catalogue request constraints."""
        ...

    def select_catalogue_representation(
        self,
        config: MCDSPProviderConfig,
        accept: str | None,
    ) -> DspCatalogueRepresentation:
        """Select the catalogue HTTP representation for an Accept field."""
        ...

    def serialize_catalogue(
        self,
        profile: CatalogueProfile,
        *,
        alternate: bool,
    ) -> dict[str, JsonValue]:
        """Serialize one catalogue snapshot in the selected projection."""
        ...

    def serialize_dataset(self, profile: DatasetProfile) -> dict[str, JsonValue]:
        """Serialize one dataset root response."""
        ...

    def serialize_offer(self, offer: OfferProfile, *, include_target: bool) -> dict[str, JsonValue]:
        """Serialize an offer consistently for catalogues and negotiations."""
        ...


__all__ = [
    "DspCataloguePolicy",
    "DspCatalogueRepresentation",
]
