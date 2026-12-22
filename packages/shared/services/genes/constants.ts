// The kinds of source BioNym draws claims from.
export const SOURCE_KIND = {
  DATASET: "dataset",
  PAPER: "paper",
} as const;

// What the gene pages show for an empty value.
export const EMPTY_VALUE = "—";

// How many of a gene's protein names the gene pages show before "and N more".
export const PROTEIN_NAMES_SHOWN = 3;

// The most genes a search returns, and the gene API's limit.
export const GENE_SEARCH_LIMIT = 50;

// The gene API's limits on a search query.
export const GENE_SEARCH_MAX_LENGTH = 200;
export const GENE_SEARCH_MAX_WORDS = 10;

// The ranks a gene search can be limited to, as the gene API's parameters.
export const GENE_SEARCH_LIMIT_RANK = {
  GENUS: "genus",
  SPECIES: "species",
} as const;
