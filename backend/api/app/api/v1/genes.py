"""Gene API: genes read from the gene snapshot, and BioNym's claims about them."""

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.core.dependencies import (
    get_bionym_graphs,
    get_gene_alignments,
    get_gene_catalog_service,
)
from app.models.genes import (
    BionymClaims,
    BionymGraph,
    GeneResponse,
    GeneSearchResponse,
    GeneVariation,
)
from app.services.bionym_graphs import BionymGraphStore
from app.services.gene_alignments import AlignmentKind, GeneAlignmentService
from app.services.gene_catalog import AlignmentKey, GeneCatalogService

router = APIRouter()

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


def _alignment_key(
    gene_uid: UUID, service: GeneCatalogService, alignments: GeneAlignmentService
) -> AlignmentKey:
    if service.snapshot is None or not alignments.ready:
        raise HTTPException(status_code=503, detail="Gene alignments are unavailable")
    key = service.get_alignment_key(gene_uid)
    if key is None:
        raise HTTPException(status_code=404, detail=f"Gene {gene_uid} not found")
    return key


def _no_alignment(gene_uid: UUID) -> HTTPException:
    return HTTPException(
        status_code=404, detail=f"Gene {gene_uid} has no alignment of its coding DNA"
    )


@router.get("/{gene_uid}/variation", response_model=GeneVariation)
def get_gene_variation(
    gene_uid: UUID,
    service: GeneCatalogService = Depends(get_gene_catalog_service),
    alignments: GeneAlignmentService = Depends(get_gene_alignments),
) -> GeneVariation:
    """Where the gene's protein differs between strains, from an alignment of
    its coding DNA across them."""
    variation = alignments.variation(_alignment_key(gene_uid, service, alignments))
    if variation is None:
        raise _no_alignment(gene_uid)
    return variation


@router.get("/{gene_uid}/variation/alignment")
def get_gene_alignment(
    gene_uid: UUID,
    sequence: AlignmentKind = Query(
        ..., description="protein, or codon for the DNA aligned by codon"
    ),
    service: GeneCatalogService = Depends(get_gene_catalog_service),
    alignments: GeneAlignmentService = Depends(get_gene_alignments),
) -> Response:
    """The gene's aligned FASTA file, as published, as an attachment."""
    found = alignments.alignment_file(
        _alignment_key(gene_uid, service, alignments), sequence
    )
    if found is None:
        raise _no_alignment(gene_uid)
    name, content = found
    return Response(
        content,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
