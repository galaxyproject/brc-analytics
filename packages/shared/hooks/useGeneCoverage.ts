import { apiClient } from "@repo/shared/services/api-client/api-client";
import { type GeneCoverage } from "@repo/shared/services/genes/types";
import { useQuery } from "@tanstack/react-query";

/**
 * Fetch what the gene data covers: its assemblies, species, genera and genes.
 * @param enabled - Whether to fetch; false while the page isn't shown.
 * @returns The coverage; or null while it loads or when the API can't be
 * reached, since the genes page then shows no counts and offers no limits.
 */
export function useGeneCoverage(enabled: boolean): GeneCoverage | null {
  const { data } = useQuery({
    enabled,
    queryFn: ({ signal }) => apiClient.getGeneCoverage(signal),
    queryKey: ["gene-coverage"],
    // The gene data only changes at a deploy, so coverage isn't refetched.
    staleTime: Infinity,
  });
  return data ?? null;
}
