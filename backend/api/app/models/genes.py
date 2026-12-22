"""Response models for the gene API (/api/v1/genes). JSON fields are camelCase."""

from datetime import date, datetime
from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class _CamelModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class GeneSnapshotInfo(_CamelModel):
    """The gene snapshot an answer was read from."""

    build_id: str
    # The provenance database update it was built from; null for the
    # temporary snapshot, which is built straight from a GFF3.
    update: Optional[int]


class GeneLocation(_CamelModel):
    seq_name: str
    start: int
    end: int
    strand: str


class GeneOrganism(_CamelModel):
    name: str
    # The species' taxonomy ID; taxonomy_id is the assembly's own taxon, which
    # may be a strain, an isolate or the species itself.
    species_taxonomy_id: str
    taxonomy_id: str


class GeneProteinPiece(_CamelModel):
    """A protein cut from a longer one, as some viruses make them."""

    gff3_row_id: str
    protein_accession: Optional[str]
    product: Optional[str]
    note: Optional[str]
    location: GeneLocation


class GeneTranscript(_CamelModel):
    # The transcript's GFF3 row ID: unique within the gene, and set even when
    # transcript_id isn't.
    gff3_row_id: str
    # Null when the annotation gives none, as for tRNAs and pseudogene
    # transcripts in NCBI's files.
    transcript_id: Optional[str]
    # The transcript row's product, and its CDS's (naming the protein), each
    # as the annotation writes them.
    transcript_product: Optional[str]
    protein_accession: Optional[str]
    protein_product: Optional[str]
    location: GeneLocation
    protein_pieces: List[GeneProteinPiece]


class GeneCodingSequence(_CamelModel):
    """A CDS the annotation puts straight under a gene, with no transcript."""

    # The CDS's GFF3 row ID: unique within the gene.
    gff3_row_id: str
    # Null when the annotation names none, as for some pseudogenes.
    protein_accession: Optional[str]
    protein_product: Optional[str]
    # The proteins cut from its protein, by start; a transcript's are too.
    protein_pieces: List[GeneProteinPiece]


class GeneAlias(_CamelModel):
    value: str
    type: str
    current: bool
    publisher: str
    via: Optional[str]


class GeneProvenance(_CamelModel):
    annotation_set_version_id: str
    publisher: str
    provider: Optional[str]
    release_label: Optional[str]
    release_date: Optional[date]
    genes_as_of: Optional[date]
    retrieved_at: datetime


class Gene(_CamelModel):
    gene_uid: UUID
    # The GFF3's `locus_tag` and `Name`, as written; at least one is set. Two
    # genes can share either, so neither identifies a gene: gene_uid does.
    locus_tag: Optional[str]
    name: Optional[str]
    symbol: Optional[str]
    biotype: Optional[str]
    # NCBI's note, "nonfunctional due to frameshift" or "frameshift", when it is
    # the only one on a gene with no transcripts or coding sequences; else null.
    frameshift_note: Optional[str]
    assembly_accession: str
    # The assembly's UCSC Genome Browser address; null when UCSC has no browser
    # for it.
    ucsc_browser_url: Optional[str]
    organism: GeneOrganism
    location: GeneLocation
    # A gene has transcripts, coding sequences or neither, never both.
    transcripts: List[GeneTranscript]
    coding_sequences: List[GeneCodingSequence]
    # Null when the gene has no coding DNA.
    coding_dna_bases: Optional[int]
    aliases: List[GeneAlias]
    status: Literal["current", "not_in_latest"]
    provenance: GeneProvenance
    page_url: str


class GeneResponse(_CamelModel):
    snapshot: GeneSnapshotInfo
    gene: Gene


class GeneSearchMatch(_CamelModel):
    """What a search matched a gene on."""

    # A search_term type: an alias type, or transcript_product or
    # protein_product for a word of a product of one of the gene's transcripts
    # or coding sequences.
    type: str
    # The alias as written, or the whole product the word is in.
    value: str


class GeneSearchResult(_CamelModel):
    matched_on: GeneSearchMatch
    gene_uid: UUID
    locus_tag: Optional[str]
    name: Optional[str]
    symbol: Optional[str]
    assembly_accession: str
    organism: GeneOrganism
    page_url: str
    protein_names: List[str]


class GeneSearchResponse(_CamelModel):
    snapshot: GeneSnapshotInfo
    # The words searched: the query lowercased, trimmed of punctuation, and
    # without the words left out (see GeneCatalogService.search_words).
    query: str
    results: List[GeneSearchResult]
    # Whether more genes matched than were returned.
    truncated: bool
    # Every gene matched, and the assemblies they are in, not just these.
    total: int
    assembly_count: int


class GeneCoverageGenus(_CamelModel):
    name: str
    species_count: int
    assembly_count: int
    gene_count: int


class GeneCoverageSpecies(_CamelModel):
    name: str
    # Null for a species NCBI places in no genus.
    genus: Optional[str]
    assembly_count: int
    gene_count: int


class GeneCoverage(_CamelModel):
    """What the gene snapshot covers: totals, and each genus and species,
    by name."""

    snapshot: GeneSnapshotInfo
    assembly_count: int
    species_count: int
    genus_count: int
    gene_count: int
    genera: List[GeneCoverageGenus]
    species: List[GeneCoverageSpecies]


class BionymClaim(_CamelModel):
    """One claim BioNym drew from a source: a language model's statement,
    the quote it rests on, and BioNym's confidence in it, from 0 to 1."""

    text: str
    quote: str
    confidence: float


class BionymSource(_CamelModel):
    """A paper or dataset BioNym drew claims from."""

    id: str
    kind: Literal["paper", "dataset"]
    title: str
    # Null unless the graph gives an https: link.
    url: Optional[str]
    claims: List[BionymClaim]


class BionymGraphNode(_CamelModel):
    """A node in a gene's BioNym graph: a gene, protein, paper, dataset,
    claim or another kind of thing BioNym found."""

    id: str
    type: str
    label: str
    # Null unless the graph gives an https: link.
    url: Optional[str]


class BionymGraphEdge(_CamelModel):
    """An edge in a gene's BioNym graph, with BioNym's confidence in it,
    from 0 to 1."""

    subject: str
    predicate: str
    object: str
    confidence: float


class BionymGraph(_CamelModel):
    """A gene's BioNym graph: every node and edge, with only the fields the
    gene page's graph explorer draws."""

    gene_uid: UUID
    # The id of the gene's own node, the graph's root.
    query: str
    nodes: List[BionymGraphNode]
    edges: List[BionymGraphEdge]


class BionymSummaryStatement(_CamelModel):
    """One statement of BioNym's summary of a gene: a language model's
    sentence about the gene, and BioNym's confidence in it, from 0 to 1."""

    text: str
    confidence: float


class BionymClaims(_CamelModel):
    """The claims in a gene's BioNym graph, grouped by source, and BioNym's
    summary of the gene."""

    gene_uid: UUID
    # BioNym's input for the graph: the gene's locus tag.
    input: str
    # The latest retrieved_at among the graph's evidence; the graph's
    # metadata carries no run date.
    run_date: date
    sources: List[BionymSource]
    # In BioNym's order; empty when the graph has no summary.
    summary: List[BionymSummaryStatement]
