import { fetchAssemblyAssets } from "@repo/shared/services/assets/api";
import { type AssemblyAssetsResponse } from "@repo/shared/services/assets/types";
import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";

/**
 * Fetch the asset bundles published for an assembly.
 * @param accession - The assembly's accession, or undefined to fetch nothing.
 * @returns The assembly's bundles; or null while they load, or when the API
 * can't be reached, since the assembly page shows nothing of them then.
 */
export function useAssemblyAssets(
  accession: string | undefined
): AssemblyAssetsResponse | null {
  const { data, error } = useQuery({
    enabled: Boolean(accession),
    queryFn: ({ signal }) => fetchAssemblyAssets(accession as string, signal),
    queryKey: ["assembly-assets", accession],
    // Bundles are published rarely; a page view needn't refetch them.
    staleTime: Infinity,
  });
  useEffect(() => {
    // A warning, not an error: Next's dev overlay pops up over the page on a
    // console.error, and the page carries on fine without the assets.
    if (error)
      console.warn(`Couldn't load published assets for ${accession}`, error);
  }, [accession, error]);
  return data ?? null;
}
