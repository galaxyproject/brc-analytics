import {
  type Gene,
  type GeneCodingSequence,
} from "@repo/shared/services/genes/types";
import { type ProteinRow } from "./types";

/**
 * The table's rows: one per transcript, with its protein if it has one. A gene
 * with no transcripts has one per coding sequence that names a protein.
 * @param gene - The gene.
 * @param gene.codingSequences - Its coding sequences.
 * @param gene.transcripts - Its transcripts.
 * @returns The rows; none when the gene has no transcripts and names no protein.
 */
export function getRows({
  codingSequences,
  transcripts,
}: Pick<Gene, "codingSequences" | "transcripts">): ProteinRow[] {
  if (transcripts.length > 0) return transcripts;
  return codingSequences.filter(hasProtein).map((codingSequence) => ({
    ...codingSequence,
    transcriptId: null,
    transcriptProduct: null,
  }));
}

/**
 * Whether the annotation names a protein: a pseudogene's coding sequence often
 * names none, and an RNA gene's transcript has none.
 * @param codingSequence - A coding sequence, or a table row.
 * @param codingSequence.proteinAccession - Its protein accession.
 * @param codingSequence.proteinProduct - Its protein product.
 * @returns True if it has a protein accession or a protein product.
 */
export function hasProtein({
  proteinAccession,
  proteinProduct,
}: Pick<GeneCodingSequence, "proteinAccession" | "proteinProduct">): boolean {
  return proteinAccession !== null || proteinProduct !== null;
}
