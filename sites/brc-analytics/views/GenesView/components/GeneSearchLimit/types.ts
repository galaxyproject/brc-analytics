import {
  type GeneCoverage,
  type GeneSearchLimit,
} from "@repo/shared/services/genes/types";

/**
 * A genus or species the limit box offers, with what it covers.
 */
export interface LimitOption extends GeneSearchLimit {
  // E.g. "2 species · 2 assemblies · 12,449 genes".
  counts: string;
}

export interface GeneSearchLimitProps {
  coverage: GeneCoverage | null;
  onLimit: (limit: GeneSearchLimit) => void;
}
