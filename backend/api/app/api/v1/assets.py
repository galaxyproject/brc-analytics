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
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import TypeAdapter, ValidationError

from app.core.dependencies import get_asset_catalog
from app.models.assets import (
    Accession,
    AssemblyAssetsResponse,
    BundleManifest,
    BundleResponse,
    Filename,
    GeneAssetsResponse,
    GeneProducerBundles,
    ProducerBundles,
    ResolvedFile,
    ResolvedIndexFile,
    Slug,
)
from app.services.asset_catalog import AssetCatalog

ASSETS_PREFIX = "/api/v1/assets"

# A bundle's content never changes, but where its files are served from can:
# a day, not a year, so moving them off Galaxy later doesn't strand cached
# redirects. Long enough that a viewer's range reads skip the resolver.
BUNDLE_CACHE = "public, max-age=86400"
VERSION_CACHE = "public, max-age=3600"
LATEST_CACHE = "public, max-age=300"

# Bounded so a version can't be an arbitrarily long number.
_VERSION = re.compile(r"[1-9][0-9]{0,8}")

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


def _resolved(manifest: BundleManifest) -> BundleResponse:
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

    return BundleResponse(
        **manifest.model_dump(exclude={"files", "ro_crate"}),
        files=[resolve(f) for f in manifest.files],
        ro_crate=resolve(manifest.ro_crate),
    )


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


def _gene_uid(value: str) -> Optional[UUID]:
    """A gene UID in its canonical form (lowercase, hyphenated), else None:
    one spelling per gene, so cached URLs can't multiply."""
    try:
        uid = UUID(value)
    except ValueError:
        return None
    return uid if str(uid) == value else None


@router.get("/genes/{gene_uid}", response_model=GeneAssetsResponse)
def get_gene_assets(
    gene_uid: str,
    catalog: AssetCatalog = Depends(get_asset_catalog),
) -> GeneAssetsResponse:
    """The bundles published about a gene, by producer: each producer's
    latest bundle id and all its bundles, latest first. A gene with none
    has an empty list."""
    uid = _gene_uid(gene_uid)
    if uid is None:
        raise _not_found("Not a gene UID")
    producers = []
    for group in catalog.gene_groups(uid):
        assert group.gene is not None
        producers.append(
            GeneProducerBundles(
                producer=group.producer,
                assembly=group.assembly,
                gene=group.gene,
                latest=group.bundles[0].bundle_id,
                bundles=[_resolved(m) for m in group.bundles],
            )
        )
    return GeneAssetsResponse(gene_uid=uid, producers=producers)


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


def _gene_bundle(
    catalog: AssetCatalog, gene_uid: str, producer: str, version: Optional[str]
) -> Optional[BundleManifest]:
    uid = _gene_uid(gene_uid)
    if uid is None or not _valid(_slug, producer):
        return None
    if version is None:
        return catalog.gene_latest(uid, producer)
    if not _VERSION.fullmatch(version):
        return None
    bundles = catalog.gene_version_bundles(uid, producer, int(version))
    return bundles[0] if bundles else None


@router.head(
    "/files/genes/{gene_uid}/{producer}/latest/{filename}", include_in_schema=False
)
@router.get("/files/genes/{gene_uid}/{producer}/latest/{filename}", status_code=302)
def resolve_gene_latest_file(
    gene_uid: str,
    producer: str,
    filename: str,
    catalog: AssetCatalog = Depends(get_asset_catalog),
) -> RedirectResponse:
    """Redirect to a file of the producer's latest bundle about a gene:
    the highest version's newest."""
    manifest = _gene_bundle(catalog, gene_uid, producer, None)
    return _redirect(catalog, manifest, filename, LATEST_CACHE)


@router.head(
    "/files/genes/{gene_uid}/{producer}/v{version}/{filename}",
    include_in_schema=False,
)
@router.get("/files/genes/{gene_uid}/{producer}/v{version}/{filename}", status_code=302)
def resolve_gene_version_file(
    gene_uid: str,
    producer: str,
    version: str,
    filename: str,
    catalog: AssetCatalog = Depends(get_asset_catalog),
) -> RedirectResponse:
    """Redirect to a file of the newest bundle of one producer version about
    a gene."""
    manifest = _gene_bundle(catalog, gene_uid, producer, version)
    return _redirect(catalog, manifest, filename, VERSION_CACHE)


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
    if version is None:
        return catalog.latest(accession, producer, other)
    if not _VERSION.fullmatch(version):
        return None
    bundles = catalog.version_bundles(accession, producer, int(version), other)
    return bundles[0] if bundles else None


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
