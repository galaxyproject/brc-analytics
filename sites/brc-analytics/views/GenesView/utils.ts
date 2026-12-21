import { GENE_SEARCH_LIMIT_RANK } from "@repo/shared/services/genes/constants";
import {
  type GeneCoverage,
  type GeneSearchLimit,
  type GeneSearchMatch,
} from "@repo/shared/services/genes/types";
import { getLimitOptions } from "./components/GeneSearchLimit/utils";
import { LIMIT_RANK_LABEL, MATCH_TYPE_NAMES, SEARCH_TERMS } from "./constants";

/**
 * What a search result matched on, as the results list says it.
 * @param match - The result's match.
 * @param match.type - The kind of term it matched.
 * @param match.value - The matched alias, or product.
 * @returns E.g. "Matched protein accession XP_001348015.1", or
 * 'Matched protein product "apical membrane antigen 1"'.
 */
export function describeMatch({ type, value }: GeneSearchMatch): string {
  const name = MATCH_TYPE_NAMES[type] ?? type.replaceAll("_", " ");
  // A product (transcript_product, protein_product) is quoted.
  const shown = type.endsWith("_product") ? `"${value}"` : value;
  return `Matched ${name} ${shown}`;
}

/**
 * A count with its noun, e.g. "1 assembly" or "16,364 genes".
 * @param count - The count.
 * @param singular - The noun for one.
 * @param plural - The noun for any other count.
 * @returns The count, with thousands separated, and the noun.
 */
export function formatCount(
  count: number,
  singular: string,
  plural: string
): string {
  return `${count.toLocaleString("en-US")} ${count === 1 ? singular : plural}`;
}

/**
 * A search limit as the page names it.
 * @param limit - The limit.
 * @param limit.name - The genus or species.
 * @param limit.rank - Genus or species.
 * @returns E.g. "Genus: Plasmodium".
 */
export function describeLimit({ name, rank }: GeneSearchLimit): string {
  return `${LIMIT_RANK_LABEL[rank]}: ${name}`;
}

/**
 * The genes page's URL query for a search and its limit.
 * @param q - The search; empty for none.
 * @param limit - The genus or species it is limited to; null for none.
 * @returns E.g. { genus: "Plasmodium", q: "kinase" }.
 */
export function buildGenesQuery(
  q: string,
  limit: GeneSearchLimit | null
): Record<string, string> {
  return {
    ...(q ? { q } : {}),
    ...(limit ? { [limit.rank]: limit.name } : {}),
  };
}

/**
 * The search limit in the genes page's URL query.
 * @param query - The URL query.
 * @returns The genus, else the species, it names; null for neither.
 */
export function parseGenesLimit(
  query: Record<string, string | string[] | undefined>
): GeneSearchLimit | null {
  for (const rank of Object.values(GENE_SEARCH_LIMIT_RANK)) {
    const name = query[rank];
    if (typeof name === "string" && name.trim())
      return { name: name.trim(), rank };
  }
  return null;
}

/**
 * How many genes a search matched, and where.
 * @param total - The genes matched.
 * @param assemblyCount - The assemblies they are in.
 * @param limit - The genus or species the search is limited to; null for none.
 * @returns E.g. "264 genes in 2 assemblies of Plasmodium."
 */
export function describeTotals(
  total: number,
  assemblyCount: number,
  limit: GeneSearchLimit | null
): string {
  const genes = formatCount(total, "gene", "genes");
  const assemblies = formatCount(assemblyCount, "assembly", "assemblies");
  const where = limit ? `${assemblies} of ${limit.name}` : assemblies;
  return `${genes} in ${where}.`;
}

/**
 * What the gene data has in a genus or species picked with nothing typed.
 * @param coverage - The gene data's coverage.
 * @param limit - The genus or species picked.
 * @param limit.name - Its name.
 * @param limit.rank - Genus or species.
 * @returns E.g. "2 species · 2 assemblies · 12,449 genes in Plasmodium. Search
 * by gene ID, symbol, accession or protein name term, such as catalase.", or,
 * for one the gene data doesn't cover, that it has no genes there.
 */
export function describeLimitCoverage(
  coverage: GeneCoverage,
  { name, rank }: GeneSearchLimit
): string {
  const option = getLimitOptions(coverage).find(
    (o) => o.name === name && o.rank === rank
  );
  if (!option) return `The gene data has no genes in ${name}.`;
  return `${option.counts} in ${name}. Search by ${SEARCH_TERMS}, such as catalase.`;
}
