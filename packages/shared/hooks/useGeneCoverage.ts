import { apiClient } from "@repo/shared/services/api-client/api-client";
import { type GeneCoverage } from "@repo/shared/services/genes/types";
import { useQuery } from "@tanstack/react-query";

/**
 * Fetch what the gene data covers: its assemblies, species, genera and genes.
 * @param enabled - Whether to fetch; false while the page isn't shown.
 * @returns The coverage; or null until it has loaded.
 * @throws The failed request's error, to the page's error boundary, since the
 * genes page has nothing that works without the API.
 */
export function useGeneCoverage(enabled: boolean): GeneCoverage | null {
  const { data, error } = useQuery({
    enabled,
    queryFn: ({ signal }) => apiClient.getGeneCoverage(signal),
    queryKey: ["gene-coverage"],
    // The gene data only changes at a deploy, so coverage isn't refetched.
    staleTime: Infinity,
  });
  // Thrown here, not with throwOnError, which stops React Query requesting the
  // failed query again when the page next opens until React Query's
  // QueryErrorResetBoundary is reset, which findable-ui's error boundary
  // never does.
  if (error) throw error;
  return data ?? null;
}
