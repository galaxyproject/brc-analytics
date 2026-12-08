import { MAX_QUERY_BASES } from "@repo/shared/components/LoganSearch/constants";
import { formatNumber } from "@repo/shared/viewModelBuilders/viewModelBuilders";

/**
 * How much of a gene's coding DNA a Logan search uses.
 * @param bases - The length of the gene's coding DNA.
 * @returns E.g. "Uses the gene's longest coding sequence, 1,869 bases."
 */
export function describeBasesUsed(bases: number): string {
  if (bases <= MAX_QUERY_BASES)
    return `Uses the gene's longest coding sequence, ${formatNumber(bases)} bases.`;
  const limit = formatNumber(MAX_QUERY_BASES);
  return `This gene's longest coding sequence is ${formatNumber(bases)} bases. Logan Search takes up to ${limit}, so it uses the first ${limit}.`;
}
