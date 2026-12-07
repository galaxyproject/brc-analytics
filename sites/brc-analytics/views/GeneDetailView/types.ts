import { type HyphaeonSelectionReport } from "@repo/shared/services/genes/selectionTypes";
import {
  type BionymClaims,
  type Gene,
} from "@repo/shared/services/genes/types";

export interface GeneDetailViewProps {
  // The claims in the gene's BioNym graph; null when it has none.
  bionym: BionymClaims | null;
  gene: Gene;
  // Published HyphAeon MEME selection report; null/undefined when absent.
  selection?: HyphaeonSelectionReport | null;
}

export interface GeneStatusViewProps {
  message: string;
}
