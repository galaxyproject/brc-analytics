import { SEARCH_TERMS } from "@brc/views/GenesView/constants";
import { formatCount } from "@brc/views/GenesView/utils";
import { type FilterMenuSearchMatchRange } from "@databiosphere/findable-ui/lib/components/Filter/common/entities";
import { GENE_SEARCH_LIMIT_RANK } from "@repo/shared/services/genes/constants";
import {
  type GeneCoverage,
  type GeneSearchLimit,
} from "@repo/shared/services/genes/types";
import { type LimitOption } from "./types";

/**
 * The genera, then the species, the gene data covers, as limit box options.
 * @param coverage - The gene data's coverage.
 * @returns The options, each with what it covers.
 */
export function getLimitOptions(coverage: GeneCoverage): LimitOption[] {
  const genera = coverage.genera.map(
    ({ assemblyCount, geneCount, name, speciesCount }) => ({
      counts: [
        formatCount(speciesCount, "species", "species"),
        formatCount(assemblyCount, "assembly", "assemblies"),
        formatCount(geneCount, "gene", "genes"),
      ].join(" · "),
      name,
      rank: GENE_SEARCH_LIMIT_RANK.GENUS,
    })
  );
  const species = coverage.species.map(
    ({ assemblyCount, geneCount, name }) => ({
      counts: [
        formatCount(assemblyCount, "assembly", "assemblies"),
        formatCount(geneCount, "gene", "genes"),
      ].join(" · "),
      name,
      rank: GENE_SEARCH_LIMIT_RANK.SPECIES,
    })
  );
  return [...genera, ...species];
}

/**
 * Where the typed text appears in an option's name, for HighlightedLabel.
 * @param name - The option's name.
 * @param input - The typed text.
 * @returns The first match, case-insensitive; none for no text or no match.
 */
export function getMatchRanges(
  name: string,
  input: string
): FilterMenuSearchMatchRange[] {
  const text = input.trim().toLowerCase();
  const start = text ? name.toLowerCase().indexOf(text) : -1;
  return start === -1 ? [] : [{ end: start + text.length, start }];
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
