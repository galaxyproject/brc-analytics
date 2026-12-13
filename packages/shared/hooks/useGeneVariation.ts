import { fetchGeneVariation } from "@repo/shared/services/genes/api";
import { type GeneVariation } from "@repo/shared/services/genes/types";
import { useQuery } from "@tanstack/react-query";

/**
 * Fetch where a gene's protein differs between strains.
 * @param geneUid - The gene's UID, or undefined while it isn't known yet.
 * @returns The differences; or null when there is no alignment of the gene,
 * it is still loading, or the API can't answer, since the gene page shows no
 * Variation tab in any of those cases.
 */
export function useGeneVariation(
  geneUid: string | undefined
): GeneVariation | null {
  const { data } = useQuery({
    enabled: Boolean(geneUid),
    queryFn: ({ signal }) => fetchGeneVariation(geneUid as string, signal),
    queryKey: ["gene-variation", geneUid],
    // The alignments only change at a deploy, so loaded differences aren't
    // refetched.
    staleTime: Infinity,
  });
  return data ?? null;
}
