import type { GENE_SEARCH_LIMIT_RANK, SOURCE_KIND } from "./constants";

/**
 * The gene snapshot an answer was read from.
 */
export interface GeneSnapshotInfo {
  buildId: string;
  // The provenance database update it was built from; null for the temporary
  // snapshot, which is built straight from a GFF3.
  update: number | null;
}

export interface GeneLocation {
  end: number;
  seqName: string;
  start: number;
  strand: string;
}

export interface GeneOrganism {
  name: string;
  // The species' taxonomy ID, which addresses the organism's page; taxonomyId
  // is the assembly's own taxon, which may be a strain, an isolate or the
  // species itself.
  speciesTaxonomyId: string;
  taxonomyId: string;
}

/**
 * A protein cut from a longer one, as some viruses make them.
 */
export interface GeneProteinPiece {
  // Its GFF3 row ID, unique among the pieces of one protein.
  gff3RowId: string;
  location: GeneLocation;
  // NCBI's note on the piece, as written.
  note: string | null;
  // At least one of product and proteinAccession is set.
  product: string | null;
  proteinAccession: string | null;
}

export interface GeneTranscript {
  // The transcript's GFF3 row ID: unique within the gene, and set even when
  // transcriptId isn't.
  gff3RowId: string;
  location: GeneLocation;
  proteinAccession: string | null;
  // The proteins cut from its protein, by start.
  proteinPieces: GeneProteinPiece[];
  // The CDS's product: the protein's name.
  proteinProduct: string | null;
  // Null when the annotation gives none, as for tRNAs and pseudogene
  // transcripts in NCBI's files.
  transcriptId: string | null;
  // The transcript row's product.
  transcriptProduct: string | null;
}

/**
 * A CDS the annotation puts straight under a gene, with no transcript.
 */
export interface GeneCodingSequence {
  // The CDS's GFF3 row ID: unique within the gene.
  gff3RowId: string;
  // Null when the annotation names none, as for some pseudogenes.
  proteinAccession: string | null;
  // The proteins cut from its protein, by start.
  proteinPieces: GeneProteinPiece[];
  proteinProduct: string | null;
}

export interface GeneAlias {
  current: boolean;
  publisher: string;
  type: string;
  value: string;
  via: string | null;
}

export interface GeneProvenance {
  annotationSetVersionId: string;
  genesAsOf: string | null;
  provider: string | null;
  publisher: string;
  releaseDate: string | null;
  releaseLabel: string | null;
  retrievedAt: string;
}

export interface Gene {
  aliases: GeneAlias[];
  assemblyAccession: string;
  biotype: string | null;
  // The length of the gene's longest coding sequence; null when it has none.
  codingDnaBases: number | null;
  // A gene has transcripts, coding sequences or neither, never both.
  codingSequences: GeneCodingSequence[];
  // NCBI's note, "nonfunctional due to frameshift" or "frameshift", when it is
  // the only one on a gene with no transcripts or coding sequences; else null.
  frameshiftNote: string | null;
  geneUid: string;
  location: GeneLocation;
  // The GFF3's `locus_tag` and `Name`, as written; at least one is set. Two
  // genes can share either, so neither identifies a gene: geneUid does.
  locusTag: string | null;
  name: string | null;
  organism: GeneOrganism;
  pageUrl: string;
  provenance: GeneProvenance;
  status: "current" | "not_in_latest";
  symbol: string | null;
  transcripts: GeneTranscript[];
  // The assembly's UCSC Genome Browser address; null when UCSC has no browser
  // for it.
  ucscBrowserUrl: string | null;
}

export interface GeneResponse {
  gene: Gene;
  snapshot: GeneSnapshotInfo;
}

/**
 * What a search matched a gene on.
 */
export interface GeneSearchMatch {
  // A search term type, snake_case as the gene API writes it: an alias type
  // (e.g. protein_accession), or transcript_product or protein_product for a
  // word of a product of one of the gene's transcripts or coding sequences.
  type: string;
  // The alias as written, or the whole product the word is in.
  value: string;
}

// The protein names a gene page shows, and how many more the gene has.
export interface ShownProteinNames {
  more: number;
  shown: string[];
}

export interface GeneSearchResult {
  assemblyAccession: string;
  geneUid: string;
  locusTag: string | null;
  matchedOn: GeneSearchMatch;
  name: string | null;
  organism: GeneOrganism;
  pageUrl: string;
  // The gene's protein names, most common first.
  proteinNames: string[];
  symbol: string | null;
}

export interface GeneSearchResponse {
  // The assemblies every gene matched is in, not just those returned.
  assemblyCount: number;
  // The words searched: the query lowercased, trimmed of punctuation, and
  // without the stop words and 1 or 2 character words of a query of several.
  query: string;
  // Best first; each gene once, at its best match.
  results: GeneSearchResult[];
  snapshot: GeneSnapshotInfo;
  // Every gene matched, not just those returned.
  total: number;
  // Whether more genes matched than were returned.
  truncated: boolean;
}

export type GeneSearchLimitRank =
  (typeof GENE_SEARCH_LIMIT_RANK)[keyof typeof GENE_SEARCH_LIMIT_RANK];

/**
 * A genus or species, by name, that a gene search is limited to.
 */
export interface GeneSearchLimit {
  name: string;
  rank: GeneSearchLimitRank;
}

export interface GeneCoverageGenus {
  assemblyCount: number;
  geneCount: number;
  name: string;
  speciesCount: number;
}

export interface GeneCoverageSpecies {
  assemblyCount: number;
  geneCount: number;
  // Null for a species NCBI places in no genus.
  genus: string | null;
  name: string;
}

/**
 * What the gene data covers: totals, and each genus and species by name.
 */
export interface GeneCoverage {
  assemblyCount: number;
  geneCount: number;
  genera: GeneCoverageGenus[];
  genusCount: number;
  snapshot: GeneSnapshotInfo;
  species: GeneCoverageSpecies[];
  speciesCount: number;
}

/**
 * One claim BioNym drew from a source: a language model's statement, the quote
 * it rests on, and BioNym's confidence in it, from 0 to 1.
 */
export interface BionymClaim {
  confidence: number;
  quote: string;
  text: string;
}

export type BionymSourceKind = (typeof SOURCE_KIND)[keyof typeof SOURCE_KIND];

/**
 * A paper or dataset BioNym drew claims from.
 */
export interface BionymSource {
  claims: BionymClaim[];
  id: string;
  kind: BionymSourceKind;
  title: string;
  // Null unless the graph gives an https: link.
  url: string | null;
}

/**
 * One statement of BioNym's summary of a gene: a language model's sentence
 * about the gene, and BioNym's confidence in it, from 0 to 1.
 */
export interface BionymSummaryStatement {
  confidence: number;
  text: string;
}

/**
 * The claims in a gene's BioNym graph, grouped by source, and BioNym's
 * summary of the gene.
 */
export interface BionymClaims {
  geneUid: string;
  // BioNym's input for the graph: the gene's locus tag.
  input: string;
  // The latest date BioNym retrieved evidence on, as YYYY-MM-DD.
  runDate: string;
  sources: BionymSource[];
  // In BioNym's order; empty when the graph has no summary.
  summary: BionymSummaryStatement[];
}

/**
 * A node in a gene's BioNym graph: a gene, protein, paper, dataset, claim or
 * another kind of thing BioNym found.
 */
export interface BionymGraphNode {
  id: string;
  label: string;
  type: string;
  // Null unless the graph gives an https: link.
  url: string | null;
}

/**
 * An edge in a gene's BioNym graph, with BioNym's confidence in it, from 0
 * to 1.
 */
export interface BionymGraphEdge {
  confidence: number;
  object: string;
  predicate: string;
  subject: string;
}

/**
 * A gene's BioNym graph: every node and edge, with only the fields the graph
 * explorer draws.
 */
export interface BionymGraph {
  edges: BionymGraphEdge[];
  geneUid: string;
  nodes: BionymGraphNode[];
  // The id of the gene's own node, the graph's root.
  query: string;
}
