import { OTHER_MATCH_LABEL } from "@brc/views/GenesView/constants";
import { geneLabel } from "@repo/shared/services/genes/label";
import { type GeneSearchResult } from "@repo/shared/services/genes/types";
import { type OtherMatch } from "./types";

/**
 * What a result matched on, when no column shows it.
 * @param result - The result.
 * @returns The match's label and value; or null when the value is the gene's
 * ID, symbol or one of its protein names.
 */
export function getOtherMatch(result: GeneSearchResult): OtherMatch | null {
  const { type, value } = result.matchedOn;
  if (
    [geneLabel(result), result.symbol, ...result.proteinNames].includes(value)
  )
    return null;
  return { label: OTHER_MATCH_LABEL[type] ?? type.replaceAll("_", " "), value };
}
