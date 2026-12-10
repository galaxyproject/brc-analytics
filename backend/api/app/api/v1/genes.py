"""Gene API: genes read from the gene snapshot, and BioNym's claims about them."""

import re
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import TypeAdapter, ValidationError

from app.core.dependencies import (
    get_bionym_graphs,
    get_comparative_bundles,
    get_gene_catalog_service,
)
from app.models.asset_primitives import Slug
from app.models.genes import BionymClaims, BionymGraph, GeneResponse, GeneSearchResponse
from app.models.selection import HyphaeonSelectionReport
from app.services.bionym_graphs import BionymGraphStore
from app.services.comparative_bundles import ComparativeBundleStore
from app.services.comparative_tables import ComparativeBundleUnavailable
from app.services.gene_catalog import GeneCatalogService

router = APIRouter()
_slug = TypeAdapter(Slug)
_OG_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

DEFAULT_SEARCH_LIMIT = 10
MAX_SEARCH_LIMIT = 50
MAX_SEARCH_LENGTH = 200
MAX_SEARCH_WORDS = 10


# Declared before /{gene_uid}, which would otherwise take "search" as a UID.
@router.get("/search", response_model=GeneSearchResponse)
def search_genes(
    q: str = Query(
        ...,
        max_length=MAX_SEARCH_LENGTH,
        description="Words that start a gene's IDs or its products' words",
    ),
    assembly: Optional[str] = Query(None, description="An assembly accession"),
    limit: int = Query(DEFAULT_SEARCH_LIMIT, ge=1, le=MAX_SEARCH_LIMIT),
    service: GeneCatalogService = Depends(get_gene_catalog_service),
) -> GeneSearchResponse:
    """Genes found by prefix of their IDs, symbols, or their products' words.

    Case-insensitive, and surrounding punctuation is ignored. Each word must
    match a term of the gene: the last may be the start of one, the others
    must be whole. In a query of several words, stop words and words of 1 or
    2 characters are left out. Each gene is listed once, at its best match,
    best first.
    """
    if not q.strip():
        raise HTTPException(status_code=422, detail="The query is empty")
    if len(q.split()) > MAX_SEARCH_WORDS:
        raise HTTPException(
            status_code=422,
            detail=f"The query has more than {MAX_SEARCH_WORDS} words",
        )
    if service.snapshot is None:
        raise HTTPException(status_code=503, detail="Gene data is unavailable")
    words = service.search_words(q)
    # Punctuation alone, such as "-": no words, so nothing matches.
    results, truncated = (
        service.search_genes(words, assembly, limit) if words else ([], False)
    )
    return GeneSearchResponse(
        snapshot=service.snapshot,
        query=" ".join(words),
        results=results,
        truncated=truncated,
    )


@router.get("/{gene_uid}", response_model=GeneResponse)
def get_gene(
    gene_uid: UUID,
    service: GeneCatalogService = Depends(get_gene_catalog_service),
) -> GeneResponse:
    """One gene, by its gene UID."""
    if service.snapshot is None:
        raise HTTPException(status_code=503, detail="Gene data is unavailable")
    gene = service.get_gene(gene_uid)
    if gene is None:
        raise HTTPException(status_code=404, detail=f"Gene {gene_uid} not found")
    return GeneResponse(snapshot=service.snapshot, gene=gene)


@router.get("/{gene_uid}/bionym", response_model=BionymClaims)
def get_gene_bionym(
    gene_uid: UUID,
    graphs: BionymGraphStore = Depends(get_bionym_graphs),
) -> BionymClaims:
    """The claims in the gene's BioNym graph, grouped by source, and
    BioNym's summary of the gene.

    Read from the graph alone, not the gene snapshot, so it answers while the
    snapshot is loading.
    """
    claims = graphs.get_claims(gene_uid)
    if claims is None:
        raise HTTPException(
            status_code=404, detail=f"Gene {gene_uid} has no BioNym graph"
        )
    return claims


@router.get("/{gene_uid}/bionym/graph", response_model=BionymGraph)
def get_gene_bionym_graph(
    gene_uid: UUID,
    graphs: BionymGraphStore = Depends(get_bionym_graphs),
) -> BionymGraph:
    """Every node and edge in the gene's BioNym graph, for the gene page's
    graph explorer. Like the claims, read from the graph alone."""
    graph = graphs.get_graph(gene_uid)
    if graph is None:
        raise HTTPException(
            status_code=404, detail=f"Gene {gene_uid} has no BioNym graph"
        )
    return graph


@router.get("/{gene_uid}/selection", response_model=HyphaeonSelectionReport)
def get_gene_selection(
    gene_uid: UUID,
    panel: Optional[str] = Query(
        default=None,
        description=(
            "Optional comparative panel id to select when a gene belongs to "
            "multiple panels"
        ),
    ),
    bundle_id: Optional[str] = Query(
        default=None,
        max_length=256,
        description="Optional comparative selection bundle id to pin",
    ),
    orthogroup: Optional[str] = Query(
        default=None,
        description=(
            "Optional orthogroup id when a gene belongs to multiple "
            "orthogroups in one panel"
        ),
    ),
    bundles: ComparativeBundleStore = Depends(get_comparative_bundles),
    gene_catalog: GeneCatalogService = Depends(get_gene_catalog_service),
) -> HyphaeonSelectionReport:
    """Site-level HyphAeon selection report for one gene across published
    comparative panels.

    Read from the asset catalog alone, not the gene snapshot, so it answers
    even while the snapshot is loading or when a member strain isn't in the
    gene snapshot yet.
    """
    if panel is not None:
        try:
            _slug.validate_python(panel)
        except ValidationError:
            raise HTTPException(status_code=404, detail="Not a panel id") from None
    if orthogroup is not None and not _OG_ID.fullmatch(orthogroup):
        raise HTTPException(status_code=404, detail="Not an orthogroup id")
    try:
        report = bundles.get_gene_selection(
            gene_uid,
            panel_id=panel,
            bundle_id=bundle_id,
            orthogroup_id=orthogroup,
            gene_catalog=gene_catalog,
        )
    except ComparativeBundleUnavailable:
        raise HTTPException(
            status_code=503,
            detail="Selection report is unavailable right now",
        ) from None
    if report is None:
        raise HTTPException(
            status_code=404, detail=f"Gene {gene_uid} has no selection report"
        )
    return report
