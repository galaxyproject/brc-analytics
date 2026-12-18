import {
  type GeneCoverage,
  type GeneSearchLimit,
} from "@repo/shared/services/genes/types";

export interface GeneSearchFormProps {
  coverage: GeneCoverage | null;
  limit: GeneSearchLimit | null;
  onLimit: (limit: GeneSearchLimit | null) => void;
  onSearch: (query: string) => void;
  query: string;
}
