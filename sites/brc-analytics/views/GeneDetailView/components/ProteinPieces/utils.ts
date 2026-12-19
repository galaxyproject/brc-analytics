import { type ProteinTranscriptRow } from "@brc/views/GeneDetailView/components/ProteinsAndTranscripts/types";

/**
 * The heading of a protein's list of pieces.
 * @param protein - The protein.
 * @param protein.proteinAccession - Its accession.
 * @param protein.proteinProduct - Its product.
 * @returns E.g. "Pieces of YP_009724389.1 (ORF1ab polyprotein)", or without
 * the brackets when the protein has no product.
 */
export function getPiecesHeading({
  proteinAccession,
  proteinProduct,
}: Pick<ProteinTranscriptRow, "proteinAccession" | "proteinProduct">): string {
  const heading = `Pieces of ${proteinAccession}`;
  return proteinProduct ? `${heading} (${proteinProduct})` : heading;
}
