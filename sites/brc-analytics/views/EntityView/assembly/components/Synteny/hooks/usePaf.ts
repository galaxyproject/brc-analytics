import {
  type Comparison,
  type PafSummary,
} from "@brc/views/EntityView/assembly/components/Synteny/types";
import {
  PafError,
  readPaf,
} from "@brc/views/EntityView/assembly/components/Synteny/utils";
import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";

/**
 * A comparison's PAF, fetched once from its direct Galaxy URL, summarized
 * from this page's side as it arrives, and kept for JBrowse to read.
 */
export interface Paf {
  // Where JBrowse reads the PAF: the copy fetched here, or the Galaxy URL
  // when that fetch failed. Undefined while the PAF loads, or when it's
  // malformed.
  location?: string;
  // Why the PAF can't be shown, when a line of it can't be read.
  problem?: string;
  // The summary, or null while the PAF loads or when it can't be read.
  summary: PafSummary | null;
}

/**
 * Fetch a comparison's PAF once, for both the section's pair pickers and
 * JBrowse.
 * @param comparison - The comparison.
 * @returns Where JBrowse reads the PAF, and its summary.
 */
export function usePaf(comparison: Comparison): Paf {
  const { paf, side } = comparison;
  const { data, error } = useQuery({
    // Kept, with its object URL, for as long as the page is open: a
    // published file never changes, so a comparison seen again is shown
    // without fetching its PAF again, and JBrowse can read the URL whenever
    // it needs to. That holds the whole PAF in memory, which is sized for
    // pairwise comparisons of these genomes: the pilot's is about 500 KB.
    gcTime: Infinity,
    queryFn: async ({ signal }) => {
      const response = await fetch(paf.url, { signal });
      if (!response.ok || !response.body)
        throw new Error(`${paf.url} answered ${response.status}`);
      const { blob, summary } = await readPaf(response.body, side);
      return { location: URL.createObjectURL(blob), summary };
    },
    queryKey: ["paf", paf.url, side],
    // JBrowse waits for this read, so a failure hands it the Galaxy URL at
    // once rather than after a retry backoff.
    retry: false,
    staleTime: Infinity,
  });
  useEffect(() => {
    // A warning, as for the assets themselves: JBrowse still tries the
    // Galaxy URL for the dotplot, unless the file itself is bad.
    if (error) console.warn(`Couldn't read the alignment ${paf.url}`, error);
  }, [error, paf.url]);
  // JBrowse would draw what it could of a malformed file, as if it were the
  // whole comparison.
  if (error instanceof PafError)
    return { problem: error.message, summary: null };
  if (error) return { location: paf.url, summary: null };
  return { location: data?.location, summary: data?.summary ?? null };
}
