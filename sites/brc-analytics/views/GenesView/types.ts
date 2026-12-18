import { type GeneSearchState } from "@repo/shared/hooks/useGeneSearch";
import {
  type GeneCoverage,
  type GeneSearchLimit,
} from "@repo/shared/services/genes/types";

export interface StarterGene {
  // The place in BioNym's summary of the statement shown; null for a gene
  // with no BioNym graph.
  bionymStatement: number | null;
  geneUid: string;
  locusTag: string;
  note: string;
  organism: string;
  symbol: string | null;
}

export interface GenesViewProps {
  coverage: GeneCoverage | null;
  limit: GeneSearchLimit | null;
  onLimit: (limit: GeneSearchLimit | null) => void;
  onSearch: (query: string) => void;
  query: string;
  search: GeneSearchState;
}
