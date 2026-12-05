import {
  EMPTY_GENARK_TRACKS,
  fetchGenArkTracks,
  type GenArkTracks,
} from "@brc/views/EntityView/assembly/components/GenomeBrowser/genarkTracks";
import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";

export interface UseGenArkTracksResult {
  genark: GenArkTracks;
  isSettled: boolean;
}

/**
 * Fetch curated UCSC GenArk tracks for an assembly's genome browser.
 * Settles to an empty track list on error so missing hubs never block the page.
 * @param accession - The assembly's accession, or undefined to fetch nothing.
 * @returns The tracks (empty while loading or on error) and whether the fetch
 * has settled.
 */
export function useGenArkTracks(
  accession: string | undefined
): UseGenArkTracksResult {
  const { data, error, isPending } = useQuery({
    enabled: Boolean(accession),
    queryFn: ({ signal }) => fetchGenArkTracks(accession as string, signal),
    queryKey: ["genark-tracks", accession],
    retry: false,
    // GenArk hubs change rarely; a page view needn't refetch trackDb.txt.
    staleTime: Infinity,
  });
  useEffect(() => {
    // Warn rather than error so Next's dev overlay stays out of the way when a
    // hub is missing or unreachable.
    if (error)
      console.warn(`Couldn't load UCSC GenArk tracks for ${accession}`, error);
  }, [accession, error]);
  return {
    genark: data ?? EMPTY_GENARK_TRACKS,
    isSettled: !accession || !isPending,
  };
}
