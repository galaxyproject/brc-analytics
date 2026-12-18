import { type GeneSearchState } from "@repo/shared/hooks/useGeneSearch";
import { type GeneSearchLimit } from "@repo/shared/services/genes/types";

export interface GeneSearchResultsProps {
  limit: GeneSearchLimit | null;
  query: string;
  search: Exclude<GeneSearchState, { status: "idle" }>;
}
