import { fetchAssemblyAssets } from "@repo/shared/services/assets/api";
import { type AssemblyAssetsResponse } from "@repo/shared/services/assets/types";
import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";

export interface AssemblyAssetsState {
  assets: AssemblyAssetsResponse | null;
  isSettled: boolean;
}

/**
 * Fetch the asset bundles published for an assembly along with whether the
 * initial request has settled (succeeded or failed at least once, so consumers
 * can wait for the first response without stalling behind retry backoff).
 * @param accession - The assembly's accession, or undefined to fetch nothing.
 * @returns The assembly's bundles (or null) and whether the first fetch settled.
 */
export function useAssemblyAssetsState(
  accession: string | undefined
): AssemblyAssetsState {
  const enabled = Boolean(accession);
  const { data, error, failureCount, status } = useQuery({
    enabled,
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
  const isSettled = !enabled || status !== "pending" || failureCount > 0;
  return { assets: data ?? null, isSettled };
}

/**
 * Fetch the asset bundles published for an assembly.
 * @param accession - The assembly's accession, or undefined to fetch nothing.
 * @returns The assembly's bundles; or null while they load, or when the API
 * can't be reached, since the assembly page shows nothing of them then.
 */
export function useAssemblyAssets(
  accession: string | undefined
): AssemblyAssetsResponse | null {
  return useAssemblyAssetsState(accession).assets;
}
