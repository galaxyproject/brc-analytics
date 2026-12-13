"""Asset API: the bundles published for each assembly, and a resolver that
redirects stable file URLs to the files' Galaxy URLs.

The resolver has three forms, cached for as long as each can't change:

- /files/bundles/{bundle_id}/{filename} names one bundle, so never changes.
  This is the form RO-Crates and the site cite.
- /files/{accession}/{producer}/v{version}/{filename} is that version's
  newest bundle, which a re-run on other inputs replaces.
- /files/{accession}/{producer}/latest/{filename} is the highest version's
  newest bundle.

A producer that compares two assemblies has the version and latest forms
under /files/{accession}/{producer}/vs/{other}/..., where accession is the
bundles' assembly and other the one it's compared with, so each comparison
has its own. Its bundles have no plain version or latest form.

Path parameters are checked against the manifest models' patterns by hand
rather than by FastAPI, whose 422 would echo the input back; anything that
doesn't match, or isn't published, is a 404.
"""

import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse, Response
from pydantic import TypeAdapter, ValidationError

from app.core.dependencies import (
    get_asset_catalog,
    get_comparative_bundles,
    get_gene_catalog_service,
)
from app.models.asset_manifests import BundleManifest
from app.models.asset_panels import PanelMember
from app.models.asset_primitives import Accession, Filename, PanelRank, Slug
from app.models.asset_responses import (
    AssemblyAssetsResponse,
    BundleResponse,
    PanelAssetsResponse,
    PanelBundleResponse,
    PanelProducerBundles,
    PanelsListResponse,
    PanelSummary,
    ProducerBundles,
    ResolvedFile,
    ResolvedIndexFile,
)
from app.models.selection import HyphaeonSelectionReport, PanelOrthogroupsResponse
from app.services.asset_catalog import AssetCatalog, PanelBundleGroup
from app.services.comparative_bundles import (
    ComparativeBundleStore,
    ComparativeMemberNotFound,
)
from app.services.comparative_tables import ComparativeBundleUnavailable
from app.services.gene_catalog import GeneCatalogService

ASSETS_PREFIX = "/api/v1/assets"

# A bundle's content never changes, but where its files are served from can:
# a day, not a year, so moving them off Galaxy later doesn't strand cached
# redirects. Long enough that a viewer's range reads skip the resolver.
BUNDLE_CACHE = "public, max-age=86400"
VERSION_CACHE = "public, max-age=3600"
LATEST_CACHE = "public, max-age=300"

# Bounded so a version can't be an arbitrarily long number.
_VERSION = re.compile(r"[1-9][0-9]{0,8}")
_OG_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
DEFAULT_ORTHOGROUP_LIMIT = 50
MAX_ORTHOGROUP_LIMIT = 200
MAX_ORTHOGROUP_QUERY_LENGTH = 128

_accession = TypeAdapter(Accession)
_slug = TypeAdapter(Slug)
_filename = TypeAdapter(Filename)

router = APIRouter()


def _valid(adapter: TypeAdapter, value: str) -> bool:
    try:
        adapter.validate_python(value)
    except ValidationError:
        return False
    return True


def _not_found(detail: str) -> HTTPException:
    return HTTPException(status_code=404, detail=detail)


def _check_accession(accession: str) -> None:
    if not _valid(_accession, accession):
        raise _not_found("Not an assembly accession")


def stable_url(bundle_id: str, filename: str) -> str:
    """The stable resolver URL of a file in a bundle, relative to the
    host."""
    return f"{ASSETS_PREFIX}/files/bundles/{bundle_id}/{filename}"


def _resolved_fields(manifest: BundleManifest) -> Dict[str, Any]:
    def resolve(file) -> ResolvedFile:
        index = None
        if file.index is not None:
            index = ResolvedIndexFile(
                **file.index.model_dump(),
                stable_url=stable_url(manifest.bundle_id, file.index.filename),
            )
        return ResolvedFile(
            **file.model_dump(exclude={"index"}),
            index=index,
            stable_url=stable_url(manifest.bundle_id, file.filename),
        )

    return {
        **manifest.model_dump(exclude={"files", "ro_crate"}),
        "files": [resolve(f) for f in manifest.files],
        "ro_crate": resolve(manifest.ro_crate),
    }


def _resolved(manifest: BundleManifest) -> BundleResponse:
    return BundleResponse(**_resolved_fields(manifest))


@router.get("/assemblies/{accession}", response_model=AssemblyAssetsResponse)
def get_assembly_assets(
    accession: str,
    catalog: AssetCatalog = Depends(get_asset_catalog),
) -> AssemblyAssetsResponse:
    """The bundles published for an assembly, by producer: each producer's
    latest bundle id and all its bundles, latest first. A comparison is
    listed under both its assemblies, one entry per comparison, saying which
    side this one is on. An assembly with none has an empty list."""
    _check_accession(accession)
    producers = []
    for group in catalog.groups(accession):
        producers.append(
            ProducerBundles(
                producer=group.producer,
                assembly=group.assembly,
                compared_to=group.compared_to,
                side=group.side(accession),
                latest=group.bundles[0].bundle_id,
                bundles=[_resolved(m) for m in group.bundles],
            )
        )
    return AssemblyAssetsResponse(accession=accession, producers=producers)


@dataclass(frozen=True)
class _PanelMetadata:
    title: str
    description: Optional[str]
    rank: Optional[PanelRank]
    taxon_id: Optional[str]
    reference_assembly: Optional[str]
    members: List[PanelMember]
    membership_sha256: str
    ucsc_hub_url: Optional[str]


def _resolved_panel_bundle(
    catalog: AssetCatalog, manifest: BundleManifest
) -> PanelBundleResponse:
    return PanelBundleResponse(
        **_resolved_fields(manifest),
        is_current_composition=catalog.is_current_composition(manifest),
    )


def _panel_producer_bundles(
    catalog: AssetCatalog, groups: List[PanelBundleGroup]
) -> List[PanelProducerBundles]:
    producers = []
    for group in groups:
        resolved = [_resolved_panel_bundle(catalog, m) for m in group.bundles]
        producers.append(
            PanelProducerBundles(
                producer=group.producer,
                latest=group.bundles[0].bundle_id,
                is_current_composition=resolved[0].is_current_composition,
                bundles=resolved,
            )
        )
    return producers


def _panel_metadata(
    catalog: AssetCatalog,
    panel_id: str,
    groups: Optional[List[PanelBundleGroup]] = None,
) -> _PanelMetadata:
    definition = catalog.panel_definition(panel_id)
    if definition is not None:
        return _PanelMetadata(
            title=definition.title,
            description=definition.description,
            rank=definition.rank,
            taxon_id=definition.taxon_id,
            reference_assembly=definition.reference_assembly,
            members=list(definition.members),
            membership_sha256=definition.membership_sha256,
            ucsc_hub_url=definition.ucsc_hub_url,
        )
    resolved_groups = groups if groups is not None else catalog.panel_groups(panel_id)
    if not resolved_groups:
        raise _not_found("No such panel")
    snapshot = resolved_groups[0].bundles[0].subject.panel
    assert snapshot is not None
    return _PanelMetadata(
        title=panel_id,
        description=None,
        rank=snapshot.rank,
        taxon_id=snapshot.taxon_id,
        reference_assembly=snapshot.reference_assembly,
        members=list(snapshot.members),
        membership_sha256=snapshot.membership_sha256,
        ucsc_hub_url=None,
    )


@router.get("/panels", response_model=PanelsListResponse)
def list_panels(
    assembly: Optional[str] = Query(
        default=None,
        description="Filter panels to those containing this assembly accession",
    ),
    catalog: AssetCatalog = Depends(get_asset_catalog),
) -> PanelsListResponse:
    """Published comparative panels, optionally filtered by member assembly."""
    if assembly is not None:
        _check_accession(assembly)
        panel_ids = catalog.assembly_panels(assembly)
    else:
        panel_ids = catalog.published_panel_ids()
    summaries = []
    for panel_id in panel_ids:
        groups = catalog.panel_groups(panel_id)
        meta = _panel_metadata(catalog, panel_id, groups=groups)
        summaries.append(
            PanelSummary(
                panel_id=panel_id,
                title=meta.title,
                description=meta.description,
                rank=meta.rank,
                taxon_id=meta.taxon_id,
                reference_assembly=meta.reference_assembly,
                member_count=len(meta.members),
                membership_sha256=meta.membership_sha256,
                ucsc_hub_url=meta.ucsc_hub_url,
                producers=_panel_producer_bundles(catalog, groups),
            )
        )
    return PanelsListResponse(panels=summaries)


@router.get("/panels/{panel_id}", response_model=PanelAssetsResponse)
def get_panel_assets(
    panel_id: str,
    catalog: AssetCatalog = Depends(get_asset_catalog),
) -> PanelAssetsResponse:
    """Full curated panel metadata and every producer's published bundles."""
    if not _valid(_slug, panel_id):
        raise _not_found("Not a panel id")
    groups = catalog.panel_groups(panel_id)
    producers = _panel_producer_bundles(catalog, groups)
    if not producers:
        raise _not_found("No such panel")
    meta = _panel_metadata(catalog, panel_id, groups=groups)
    return PanelAssetsResponse(
        panel_id=panel_id,
        title=meta.title,
        description=meta.description,
        rank=meta.rank,
        taxon_id=meta.taxon_id,
        reference_assembly=meta.reference_assembly,
        members=meta.members,
        membership_sha256=meta.membership_sha256,
        ucsc_hub_url=meta.ucsc_hub_url,
        producers=producers,
    )


@router.get("/panels/{panel_id}/orthogroups", response_model=PanelOrthogroupsResponse)
def list_panel_orthogroups(
    panel_id: str,
    og_class: Optional[str] = Query(
        default=None,
        max_length=64,
        description="Filter orthogroups by class label (e.g. CORE-1:1, FAMILY)",
    ),
    q: Optional[str] = Query(
        default=None,
        max_length=MAX_ORTHOGROUP_QUERY_LENGTH,
        description=(
            "Substring match against orthogroup id, ref gene id, or member locus tags"
        ),
    ),
    bundle_id: Optional[str] = Query(
        default=None,
        max_length=256,
        description="Optional comparative selection bundle id to pin",
    ),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=DEFAULT_ORTHOGROUP_LIMIT, ge=1, le=MAX_ORTHOGROUP_LIMIT),
    bundles: ComparativeBundleStore = Depends(get_comparative_bundles),
    gene_catalog: GeneCatalogService = Depends(get_gene_catalog_service),
) -> PanelOrthogroupsResponse:
    """Paginated, filterable orthogroup table for a comparative panel."""
    if not _valid(_slug, panel_id):
        raise _not_found("Not a panel id")
    try:
        response = bundles.list_orthogroups(
            panel_id,
            og_class=og_class,
            q=q,
            bundle_id=bundle_id,
            offset=offset,
            limit=limit,
            gene_catalog=gene_catalog,
        )
    except ComparativeBundleUnavailable:
        raise HTTPException(
            status_code=503,
            detail="Comparative panel orthogroup data is unavailable right now",
        ) from None
    if response is None:
        raise _not_found("No comparative selection bundle for this panel")
    return response


@router.get(
    "/panels/{panel_id}/orthogroups/{og_id}/selection",
    response_model=HyphaeonSelectionReport,
)
def get_panel_orthogroup_selection(
    panel_id: str,
    og_id: str,
    bundle_id: Optional[str] = Query(
        default=None,
        max_length=256,
        description="Optional comparative selection bundle id to pin",
    ),
    bundles: ComparativeBundleStore = Depends(get_comparative_bundles),
    gene_catalog: GeneCatalogService = Depends(get_gene_catalog_service),
) -> HyphaeonSelectionReport:
    """Site-level HyphAeon selection report for one orthogroup of a panel."""
    if not _valid(_slug, panel_id):
        raise _not_found("Not a panel id")
    if not _OG_ID.fullmatch(og_id):
        raise _not_found("Not an orthogroup id")
    try:
        report = bundles.get_orthogroup_selection(
            panel_id,
            og_id,
            bundle_id=bundle_id,
            gene_catalog=gene_catalog,
        )
    except ComparativeBundleUnavailable:
        raise HTTPException(
            status_code=503,
            detail="Selection report is unavailable right now",
        ) from None
    if report is None:
        raise _not_found("No selection report for this orthogroup")
    return report


@router.get("/bundles/{bundle_id}", response_model=BundleResponse)
def get_bundle(
    bundle_id: str,
    catalog: AssetCatalog = Depends(get_asset_catalog),
) -> BundleResponse:
    """One bundle's manifest, with stable URLs for its files."""
    manifest = catalog.bundle(bundle_id)
    if manifest is None:
        raise _not_found("No such bundle")
    return _resolved(manifest)


def _redirect(
    catalog: AssetCatalog,
    manifest: Optional[BundleManifest],
    filename: str,
    cache_control: str,
) -> RedirectResponse:
    url = None
    if manifest is not None and _valid(_filename, filename):
        url = catalog.file_url(manifest.bundle_id, filename)
    if url is None:
        raise _not_found("No such file")
    return RedirectResponse(
        url, status_code=302, headers={"Cache-Control": cache_control}
    )


# Proxied bounded member downloads from comparative ZIP bundles (registered
# before the flat /files/bundles/{bundle_id}/{filename} redirect route).
@router.get("/files/bundles/{bundle_id}/members/{member_path:path}")
def download_bundle_member(
    bundle_id: str,
    member_path: str,
    bundles: ComparativeBundleStore = Depends(get_comparative_bundles),
) -> Response:
    """Stream one bounded, CRC32-verified entry from a comparative ZIP bundle."""
    try:
        download = bundles.get_bundle_member(bundle_id, member_path)
    except ComparativeMemberNotFound:
        raise _not_found("No such archive member") from None
    except ComparativeBundleUnavailable:
        raise HTTPException(
            status_code=503,
            detail="Comparative archive member is unavailable right now",
        ) from None
    if download is None:
        raise _not_found("No such bundle")
    return Response(
        content=download.content,
        media_type=download.media_type,
        headers={
            "Cache-Control": BUNDLE_CACHE,
            "Content-Disposition": f'attachment; filename="{download.filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


# HEAD alongside GET: UCSC and some other clients probe with HEAD first.
@router.head("/files/bundles/{bundle_id}/{filename}", include_in_schema=False)
@router.get("/files/bundles/{bundle_id}/{filename}", status_code=302)
def resolve_bundle_file(
    bundle_id: str,
    filename: str,
    catalog: AssetCatalog = Depends(get_asset_catalog),
) -> RedirectResponse:
    """Redirect to a file, index or RO-Crate of one bundle, by filename."""
    return _redirect(catalog, catalog.bundle(bundle_id), filename, BUNDLE_CACHE)


def _select_version_bundle(
    version: Optional[str],
    get_latest: Callable[[], Optional[BundleManifest]],
    get_version: Callable[[int], List[BundleManifest]],
) -> Optional[BundleManifest]:
    if version is None:
        return get_latest()
    if not _VERSION.fullmatch(version):
        return None
    bundles = get_version(int(version))
    return bundles[0] if bundles else None


def _producer_bundle(
    catalog: AssetCatalog,
    accession: str,
    producer: str,
    version: Optional[str],
    other: Optional[str] = None,
) -> Optional[BundleManifest]:
    if not (_valid(_accession, accession) and _valid(_slug, producer)):
        return None
    if other is not None and not _valid(_accession, other):
        return None
    return _select_version_bundle(
        version,
        lambda: catalog.latest(accession, producer, other),
        lambda v: catalog.version_bundles(accession, producer, v, other),
    )


def _panel_producer_bundle(
    catalog: AssetCatalog,
    panel_id: str,
    producer: str,
    version: Optional[str],
) -> Optional[BundleManifest]:
    if not (_valid(_slug, panel_id) and _valid(_slug, producer)):
        return None
    return _select_version_bundle(
        version,
        lambda: catalog.panel_latest(panel_id, producer),
        lambda v: catalog.panel_version_bundles(panel_id, producer, v),
    )


# Registered before /files/{accession}/... so "panels" is never treated as an
# assembly accession.
@router.head(
    "/files/panels/{panel_id}/{producer}/latest/{filename}", include_in_schema=False
)
@router.get("/files/panels/{panel_id}/{producer}/latest/{filename}", status_code=302)
def resolve_panel_latest_file(
    panel_id: str,
    producer: str,
    filename: str,
    catalog: AssetCatalog = Depends(get_asset_catalog),
) -> RedirectResponse:
    """Redirect to a file of the producer's latest bundle for the panel."""
    manifest = _panel_producer_bundle(catalog, panel_id, producer, None)
    return _redirect(catalog, manifest, filename, LATEST_CACHE)


@router.head(
    "/files/panels/{panel_id}/{producer}/v{version}/{filename}",
    include_in_schema=False,
)
@router.get(
    "/files/panels/{panel_id}/{producer}/v{version}/{filename}", status_code=302
)
def resolve_panel_version_file(
    panel_id: str,
    producer: str,
    version: str,
    filename: str,
    catalog: AssetCatalog = Depends(get_asset_catalog),
) -> RedirectResponse:
    """Redirect to a file of the newest bundle of one producer version for
    the panel."""
    manifest = _panel_producer_bundle(catalog, panel_id, producer, version)
    return _redirect(catalog, manifest, filename, VERSION_CACHE)


@router.head("/files/{accession}/{producer}/latest/{filename}", include_in_schema=False)
@router.get("/files/{accession}/{producer}/latest/{filename}", status_code=302)
def resolve_latest_file(
    accession: str,
    producer: str,
    filename: str,
    catalog: AssetCatalog = Depends(get_asset_catalog),
) -> RedirectResponse:
    """Redirect to a file of the producer's latest bundle for the assembly:
    the highest version's newest."""
    manifest = _producer_bundle(catalog, accession, producer, None)
    return _redirect(catalog, manifest, filename, LATEST_CACHE)


@router.head(
    "/files/{accession}/{producer}/v{version}/{filename}", include_in_schema=False
)
@router.get("/files/{accession}/{producer}/v{version}/{filename}", status_code=302)
def resolve_version_file(
    accession: str,
    producer: str,
    version: str,
    filename: str,
    catalog: AssetCatalog = Depends(get_asset_catalog),
) -> RedirectResponse:
    """Redirect to a file of the newest bundle of one producer version for
    the assembly."""
    manifest = _producer_bundle(catalog, accession, producer, version)
    return _redirect(catalog, manifest, filename, VERSION_CACHE)


@router.head(
    "/files/{accession}/{producer}/vs/{other}/latest/{filename}",
    include_in_schema=False,
)
@router.get(
    "/files/{accession}/{producer}/vs/{other}/latest/{filename}", status_code=302
)
def resolve_comparison_latest_file(
    accession: str,
    producer: str,
    other: str,
    filename: str,
    catalog: AssetCatalog = Depends(get_asset_catalog),
) -> RedirectResponse:
    """Redirect to a file of the latest bundle comparing the assembly with
    other: the highest version's newest."""
    manifest = _producer_bundle(catalog, accession, producer, None, other)
    return _redirect(catalog, manifest, filename, LATEST_CACHE)


@router.head(
    "/files/{accession}/{producer}/vs/{other}/v{version}/{filename}",
    include_in_schema=False,
)
@router.get(
    "/files/{accession}/{producer}/vs/{other}/v{version}/{filename}",
    status_code=302,
)
def resolve_comparison_version_file(
    accession: str,
    producer: str,
    other: str,
    version: str,
    filename: str,
    catalog: AssetCatalog = Depends(get_asset_catalog),
) -> RedirectResponse:
    """Redirect to a file of the newest bundle of one producer version
    comparing the assembly with other."""
    manifest = _producer_bundle(catalog, accession, producer, version, other)
    return _redirect(catalog, manifest, filename, VERSION_CACHE)
