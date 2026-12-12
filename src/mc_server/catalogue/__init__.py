"""The catalogues of a publication store, shared by every tier.

A store holds dataset, service and catalogue publications
([``mc_server.publications``][mc_server.publications]). Each catalogue
publication names the service it is served through, and that service's
``conforms_to`` says which catalogue it is: the Tier 1 catalogue of the
directly downloadable datasets, or a Tier 2 provider's catalogue of every
dataset. [``CatalogService``][mc_server.catalogue.service.CatalogService] reads
one of them live from the store, and renders it as a DSP catalogue or in its
DCAT-AP form. Tier 0 serves the Tier 1 catalogue in that DCAT-AP form, Tier 1
serves it through DSP catalogue requests, and Tier 2 serves the provider's.
"""

from .config import CatalogueConfig
from .models import (
    CatalogueProfile,
    DataServiceProfile,
    DatasetProfile,
    DcatDataServiceProfile,
    DistributionProfile,
)
from .service import CatalogService, CatalogueRepresentation, build_catalogue

__all__ = [
    "CatalogService",
    "CatalogueConfig",
    "CatalogueProfile",
    "CatalogueRepresentation",
    "DataServiceProfile",
    "DatasetProfile",
    "DcatDataServiceProfile",
    "DistributionProfile",
    "build_catalogue",
]
