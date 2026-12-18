import { type ProteinTranscriptRow } from "@brc/views/GeneDetailView/components/ProteinsAndTranscripts/types";

export interface ProteinPiecesProps {
  // The gene's proteins that are cut into pieces.
  proteins: ProteinTranscriptRow[];
}

export interface PiecesOfProteinProps {
  protein: ProteinTranscriptRow;
}
