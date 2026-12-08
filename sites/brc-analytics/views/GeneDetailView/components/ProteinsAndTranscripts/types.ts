import {
  type Gene,
  type GeneCodingSequence,
  type GeneTranscript,
} from "@repo/shared/services/genes/types";

export interface ProteinsAndTranscriptsProps {
  gene: Pick<Gene, "codingSequences" | "transcripts">;
}

/**
 * A row of the table: a protein and its transcript, or either alone.
 */
export type ProteinTranscriptRow = GeneCodingSequence &
  Pick<GeneTranscript, "transcriptId" | "transcriptProduct">;
