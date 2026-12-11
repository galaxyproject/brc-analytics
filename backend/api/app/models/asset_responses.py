"""FastAPI response schemas for the Galaxy asset catalog endpoints."""

from typing import List, Literal, Optional

from app.models.asset_manifests import BundleFile, BundleIndexFile, BundleManifest
from app.models.asset_panels import PanelMember
from app.models.asset_primitives import (
    Accession,
    PanelRank,
    Sha256,
    Slug,
    TaxonId,
    Url,
    _Record,
)


class ResolvedIndexFile(BundleIndexFile):
    """An index, with the resolver URL that redirects to it."""

    stable_url: str


class ResolvedFile(BundleFile):
    """A published file with its resolver URL. `url` stays the direct Galaxy
    URL, which in-browser viewers fetch without a redirect."""

    stable_url: str
    index: Optional[ResolvedIndexFile] = None


class BundleResponse(BundleManifest):
    """A bundle's manifest, with resolver URLs for its files."""

    files: List[ResolvedFile]  # type: ignore[assignment]
    ro_crate: ResolvedFile


class ProducerBundles(_Record):
    """One producer's bundles for an assembly, latest first: highest producer
    version, then newest published.

    For a producer that compares two assemblies, one entry per comparison:
    every bundle in it has the same subject, `assembly` compared with
    `compared_to`, and `side` says which of the two the requested accession
    is. Otherwise `compared_to` is null and `side` is `assembly`.
    """

    producer: Slug
    assembly: Accession
    compared_to: Optional[Accession] = None
    side: Literal["assembly", "compared_to"] = "assembly"
    latest: str
    bundles: List[BundleResponse]


class AssemblyAssetsResponse(_Record):
    """The bundles published for an assembly, by producer."""

    accession: Accession
    producers: List[ProducerBundles]


class PanelBundleResponse(BundleResponse):
    """A published panel bundle with resolver URLs and composition status."""

    is_current_composition: bool


class PanelProducerBundles(_Record):
    """One producer's published bundles for a comparative panel, latest first."""

    producer: Slug
    latest: str
    is_current_composition: bool
    bundles: List[PanelBundleResponse]


class _PanelResponseBase(_Record):
    panel_id: Slug
    title: str
    description: Optional[str] = None
    rank: Optional[PanelRank] = None
    taxon_id: Optional[TaxonId] = None
    reference_assembly: Optional[Accession] = None
    membership_sha256: Sha256
    ucsc_hub_url: Optional[Url] = None
    producers: List[PanelProducerBundles]


class PanelAssetsResponse(_PanelResponseBase):
    """Full curated panel metadata and published bundles by producer."""

    members: List[PanelMember]


class PanelSummary(_PanelResponseBase):
    """Summary of a published panel for listing and assembly cross-links."""

    member_count: int


class PanelsListResponse(_Record):
    """Published comparative panels in the asset catalog."""

    panels: List[PanelSummary]
