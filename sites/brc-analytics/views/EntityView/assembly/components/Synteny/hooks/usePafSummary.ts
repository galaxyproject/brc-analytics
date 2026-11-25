import {
  type Comparison,
  type PafSummary,
} from "@brc/views/EntityView/assembly/components/Synteny/types";
import { summarizePaf } from "@brc/views/EntityView/assembly/components/Synteny/utils";
import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";

/**
 * Fetch a comparison's PAF from its direct Galaxy URL and summarize it from
 * this page's side.
 * @param comparison - The comparison.
 * @returns The summary; or null while it loads, or when the PAF can't be
 * read.
 */
export function usePafSummary(comparison: Comparison): PafSummary | null {
  const { paf, side } = comparison;
  const { data, error } = useQuery({
    queryFn: async ({ signal }) => {
      const response = await fetch(paf.url, { signal });
      if (!response.ok)
        throw new Error(`${paf.url} answered ${response.status}`);
      return summarizePaf(await response.text(), side);
    },
    queryKey: ["paf-summary", paf.url, side],
    // A published file never changes.
    staleTime: Infinity,
  });
  useEffect(() => {
    // A warning, as for the assets themselves: the dotplot still shows.
    if (error) console.warn(`Couldn't read the alignment ${paf.url}`, error);
  }, [error, paf.url]);
  return data ?? null;
}
