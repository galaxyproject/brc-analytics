import { type GeneSearchState } from "@repo/shared/hooks/useGeneSearch";
import {
  type GeneCoverage,
  type GeneSearchLimit,
} from "@repo/shared/services/genes/types";

export interface StarterGene {
  // Whether BioNym has summarized the gene.
  bionym: boolean;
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
