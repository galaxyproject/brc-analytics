import { formatCount } from "@brc/views/GenesView/utils";
import { type FilterMenuSearchMatchRange } from "@databiosphere/findable-ui/lib/components/Filter/common/entities";
import { GENE_SEARCH_LIMIT_RANK } from "@repo/shared/services/genes/constants";
import { type GeneCoverage } from "@repo/shared/services/genes/types";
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
