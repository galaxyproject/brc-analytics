import { type Gene } from "@repo/shared/services/genes/types";
import { type ProteinTranscriptRow } from "./types";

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
}: Pick<Gene, "codingSequences" | "transcripts">): ProteinTranscriptRow[] {
  if (transcripts.length > 0) return transcripts;
  return codingSequences.filter(hasProtein).map((codingSequence) => ({
    ...codingSequence,
    transcriptId: null,
    transcriptProduct: null,
  }));
}

/**
 * What the section says of a gene with no transcript or protein.
 * @param frameshiftNote - NCBI's note that the gene has a frameshift, if any.
 * @returns The sentence, and the note after it.
 */
export function getNothingListed(frameshiftNote: string | null): string {
  const sentence =
    "NCBI's file doesn't list a transcript or a protein for this gene.";
  if (!frameshiftNote) return sentence;
  return `${sentence} NCBI's note on the gene: “${frameshiftNote}”.`;
}

/**
 * Whether a row's protein is cut into pieces, as some viruses' are.
 * @param row - A table row.
 * @param row.proteinPieces - Its protein's pieces.
 * @returns True if it has any.
 */
export function hasPieces({
  proteinPieces,
}: Pick<ProteinTranscriptRow, "proteinPieces">): boolean {
  return proteinPieces.length > 0;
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
}: Pick<ProteinTranscriptRow, "proteinAccession" | "proteinProduct">): boolean {
  return proteinAccession !== null || proteinProduct !== null;
}
