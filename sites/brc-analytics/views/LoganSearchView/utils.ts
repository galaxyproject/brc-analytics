import {
  MAX_QUERY_BASES,
  SENT_SEARCH_PARAMS,
} from "@repo/shared/components/LoganSearch/constants";
import { type LoganSearchFormInitial } from "@repo/shared/components/LoganSearch/LoganSearchForm/loganSearchForm";
import { geneLabel } from "@repo/shared/services/genes/label";
import {
  type Gene,
  type GeneCodingDna,
} from "@repo/shared/services/genes/types";
import { type ParsedUrlQuery } from "querystring";
import { GENE_INDEXES } from "./constants";

/**
 * The search form's starting values for a gene's coding DNA.
 * @param gene - The gene.
 * @param codingDna - Its coding DNA.
 * @returns The first bases of the DNA, up to the most a search takes, as FASTA, e.g. ">PVP01_0415800 coding DNA, bases 1-5000 of
 * 8178", and the indexes to search.
 */
export function getGeneSearch(
  gene: Pick<Gene, "locusTag" | "name">,
  codingDna: GeneCodingDna
): LoganSearchFormInitial {
  const dna = codingDna.dna.slice(0, MAX_QUERY_BASES);
  return {
    indexes: GENE_INDEXES,
    sequence: `>${geneLabel(gene)} coding DNA, bases 1-${dna.length} of ${codingDna.dna.length}\n${dna}`,
  };
}

/**
 * The gene whose DNA a Logan Search link fills in. A link that also names a
 * search already sent shows that search instead: the page adds it to the gene's
 * link, and the reader may have edited the DNA before sending it.
 * @param query - The page's URL parameters.
 * @returns The gene's UID, or undefined.
 */
export function getGeneUid(query: ParsedUrlQuery): string | undefined {
  if (Object.values(SENT_SEARCH_PARAMS).some((param) => query[param]))
    return undefined;
  return typeof query.gene === "string" ? query.gene : undefined;
}
