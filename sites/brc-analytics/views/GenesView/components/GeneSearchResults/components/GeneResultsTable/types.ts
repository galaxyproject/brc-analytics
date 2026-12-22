import { type GeneSearchResult } from "@repo/shared/services/genes/types";

export interface GeneResultsTableProps {
  results: GeneSearchResult[];
  searched: string;
}
