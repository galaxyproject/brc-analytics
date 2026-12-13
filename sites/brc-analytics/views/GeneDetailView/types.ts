import {
  type BionymClaims,
  type Gene,
  type GeneVariation,
} from "@repo/shared/services/genes/types";
import { type GENE_TAB } from "./constants";

export interface GeneDetailViewProps {
  // The claims in the gene's BioNym graph; null when it has none.
  bionym: BionymClaims | null;
  gene: Gene;
  // Where its protein differs between strains; null when there is no
  // alignment of the gene.
  variation: GeneVariation | null;
}

export interface GeneStatusViewProps {
  message: string;
}

export type GeneTab = (typeof GENE_TAB)[keyof typeof GENE_TAB];

// The tab the page shows, and how to choose another.
export interface GeneTabState {
  selectTab: (tab: GeneTab) => void;
  tab: GeneTab;
}
