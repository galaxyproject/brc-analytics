import { type GeneSearchState } from "@repo/shared/hooks/useGeneSearch";
import { type GeneSearchLimit } from "@repo/shared/services/genes/types";

export interface GeneSearchResultsProps {
  limit: GeneSearchLimit | null;
  query: string;
  search: Exclude<GeneSearchState, { status: "idle" }>;
}

// What a result matched on, when no column shows it.
export interface OtherMatch {
  label: string;
  value: string;
}
