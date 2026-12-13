import { type GeneTab } from "@brc/views/GeneDetailView/types";
import { type BionymClaims } from "@repo/shared/services/genes/types";

export interface BionymSectionProps {
  bionym: BionymClaims;
  // The page's tab: the section shows on Claims and Graph, hidden otherwise.
  tab: GeneTab;
}

// The confidence threshold the section's tabs share, and how to change it.
export interface MinConfidenceProps {
  minConfidence: number;
  onMinConfidenceChange: (minConfidence: number) => void;
}
