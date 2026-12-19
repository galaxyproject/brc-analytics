"""Gene API: genes read from the gene snapshot, and BioNym's claims about them."""

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.dependencies import (
    get_bionym_graphs,
    get_catalog_data,
    get_gene_catalog_service,
)
from app.models.genes import (
    BionymClaims,
    BionymGraph,
    GeneCoverage,
    GeneResponse,
    GeneSearchResponse,
)
from app.services.bionym_graphs import BionymGraphStore
from app.services.catalog_data import CatalogData
from app.services.gene_catalog import GeneCatalogService, GeneSearchPage
from app.services.gene_coverage import coverage, limit_accessions, snapshot_taxa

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
    genus: Optional[str] = Query(None, description="A genus, by name"),
    species: Optional[str] = Query(None, description="A species, by name"),
    limit: int = Query(DEFAULT_SEARCH_LIMIT, ge=1, le=MAX_SEARCH_LIMIT),
    service: GeneCatalogService = Depends(get_gene_catalog_service),
    catalog: CatalogData = Depends(get_catalog_data),
) -> GeneSearchResponse:
    """Genes found by prefix of their IDs, symbols, or their products' words.

    Case-insensitive, and surrounding punctuation is ignored. Each word must
    match a term of the gene: the last may be the start of one, the others
    must be whole. In a query of several words, stop words and words of 1 or
    2 characters are left out. Each gene is listed once, at its best match,
    best first; equal matches take turns between assemblies. At most one of
    assembly, genus and species limits the search.

    Raises:
        HTTPException: 422 for an empty query, a query of more than
            MAX_SEARCH_WORDS words, or more than one of assembly, genus and
            species; 503 when the gene data is unavailable.
        MissingTaxa: for a genus or species limit, when the catalog gives no
            species for an assembly of the gene data.
        SpeciesInTwoGenera: for a genus or species limit, when the catalog
            gives a species of the gene data two genera.
    """
    if not q.strip():
        raise HTTPException(status_code=422, detail="The query is empty")
    if len(q.split()) > MAX_SEARCH_WORDS:
        raise HTTPException(
            status_code=422,
            detail=f"The query has more than {MAX_SEARCH_WORDS} words",
        )
    if sum(x is not None for x in (assembly, genus, species)) > 1:
        raise HTTPException(
            status_code=422,
            detail="Give at most one of assembly, genus and species",
        )
    if service.snapshot is None:
        raise HTTPException(status_code=503, detail="Gene data is unavailable")
    assemblies = [assembly] if assembly is not None else None
    if genus is not None or species is not None:
        taxa = snapshot_taxa(service.genes_by_assembly(), catalog)
        assemblies = limit_accessions(taxa, genus, species)
    words = service.search_words(q)
    # Punctuation alone, such as "-": no words, so nothing matches.
    page = (
        service.search_genes(words, assemblies, limit)
        if words
        else GeneSearchPage([], False, 0, 0)
    )
    return GeneSearchResponse(
        snapshot=service.snapshot,
        query=" ".join(words),
        results=page.results,
        truncated=page.truncated,
        total=page.total,
        assembly_count=page.assembly_count,
    )


@router.get("/coverage", response_model=GeneCoverage)
def gene_coverage(
    service: GeneCatalogService = Depends(get_gene_catalog_service),
    catalog: CatalogData = Depends(get_catalog_data),
) -> GeneCoverage:
    """The assemblies, species, genera and genes the gene data covers, with
    each genus and species by name.

    Raises:
        HTTPException: 503 when the gene data is unavailable.
        MissingTaxa: when the catalog gives no species for an assembly of the
            gene data.
        SpeciesInTwoGenera: when the catalog gives a species of the gene
            data two genera.
    """
    if service.snapshot is None:
        raise HTTPException(status_code=503, detail="Gene data is unavailable")
    genes_by_assembly = service.genes_by_assembly()
    taxa = snapshot_taxa(genes_by_assembly, catalog)
    return coverage(service.snapshot, genes_by_assembly, taxa)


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
