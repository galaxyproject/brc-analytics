import { GENE_SEARCH_LIMIT_RANK } from "@repo/shared/services/genes/constants";
import { type GeneSearchLimitRank } from "@repo/shared/services/genes/types";
import { type StarterGene } from "./types";

// Genes to start with, shown until a search is made: well-known malaria genes
// first, then examples from other species. bionym marks the genes BioNym has
// summarized. Gene UIDs are UUID5s of the assembly accession
// and the gene's GFF3 row ID, so they don't change when the gene data is
// rebuilt from the same release.
export const STARTER_GENES: StarterGene[] = [
  {
    bionym: true,
    geneUid: "d9049485-ed74-5455-98c2-5dc13eef544a",
    locusTag: "PF3D7_1133400",
    note: "Apical membrane antigen 1",
    organism: "Plasmodium falciparum 3D7",
    symbol: "AMA1",
  },
  {
    bionym: true,
    geneUid: "f0adadd3-973b-5c61-9e11-7c688b4e0895",
    locusTag: "PF3D7_1343700",
    note: "Artemisinin partial resistance",
    organism: "Plasmodium falciparum 3D7",
    symbol: "Kelch13",
  },
  {
    bionym: true,
    geneUid: "01acd065-284a-5e6d-9ffd-92ec072b2b01",
    locusTag: "PF3D7_0709000",
    note: "Chloroquine resistance transporter",
    organism: "Plasmodium falciparum 3D7",
    symbol: "CRT",
  },
  {
    bionym: false,
    geneUid: "f493ed2a-23d9-5f55-90e1-310c3680d495",
    locusTag: "PF3D7_0831800",
    note: "Histidine-rich protein II",
    organism: "Plasmodium falciparum 3D7",
    symbol: "HRP2",
  },
  {
    bionym: false,
    geneUid: "091bb705-4cc0-5416-8f65-6711ad8248db",
    locusTag: "PF3D7_0930300",
    note: "Merozoite surface protein 1",
    organism: "Plasmodium falciparum 3D7",
    symbol: "MSP1",
  },
  {
    bionym: false,
    geneUid: "86dfe185-cc1f-577e-991d-100ff28d1c86",
    locusTag: "PF3D7_0304600",
    note: "Circumsporozoite protein",
    organism: "Plasmodium falciparum 3D7",
    symbol: "CSP",
  },
  {
    bionym: false,
    geneUid: "aa81e668-721e-5480-89ab-ee319c445b75",
    locusTag: "PVP01_0415800",
    note: "Pvs230, a P. vivax gene with a protein and no transcript listed",
    organism: "Plasmodium vivax",
    symbol: null,
  },
  {
    bionym: false,
    geneUid: "b46fcf9b-f9f1-50f1-ab2e-b59f912b098b",
    locusTag: "cand_004980",
    note: "A gene that NCBI notes has a frameshift, with no protein",
    organism: "Cryptosporidium andersoni",
    symbol: null,
  },
];

// How a search result names what it matched on when no column shows it, by
// the gene API's match type.
export const OTHER_MATCH_LABEL: Record<string, string> = {
  ncbi_gene_id: "NCBI Gene ID",
  old_locus_tag: "Previous gene ID",
  protein_accession: "Protein accession",
  // A protein name that isn't the gene's: a protein piece's.
  protein_product: "Protein piece",
  transcript_id: "Transcript ID",
  transcript_product: "Transcript name",
};

// What gene search matches, each with an example, shown under the search box.
export const SEARCH_HELP =
  "Search by gene ID (PF3D7_1133400), previous gene ID (PF3D7_0105400.1), NCBI Gene ID (810891), symbol (AMA1), accession (XP_001348015.1) or protein name term (apical).";

// A search limit's rank, as the limit box's group headers and the limit's tag
// name it.
export const LIMIT_RANK_LABEL: Record<GeneSearchLimitRank, string> = {
  [GENE_SEARCH_LIMIT_RANK.GENUS]: "Genus",
  [GENE_SEARCH_LIMIT_RANK.SPECIES]: "Species",
};

// The starter genes table's columns: gene ID, symbol, organism and about. On a
// phone they keep these minimum widths, and the table scrolls sideways.
export const GENE_TABLE_GRID_TEMPLATE_COLUMNS =
  "minmax(140px, auto) minmax(80px, auto) minmax(180px, auto) minmax(260px, 1fr)";
