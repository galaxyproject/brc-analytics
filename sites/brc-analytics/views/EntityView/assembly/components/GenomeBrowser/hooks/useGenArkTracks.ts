import {
  EMPTY_GENARK_TRACKS,
  fetchGenArkTracks,
  type GenArkTracks,
} from "@brc/views/EntityView/assembly/components/GenomeBrowser/genarkTracks";
import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";

export interface UseGenArkTracksResult {
  genark: GenArkTracks;
  isError: boolean;
  isSettled: boolean;
}

/**
 * Fetch curated UCSC GenArk tracks for an assembly's genome browser.
 * A failed fetch settles with an empty track list and `isError` set, so the
 * section can say so while still showing published tracks.
 * @param accession - The assembly's accession, or undefined to fetch nothing.
 * @returns The tracks (empty while loading or on error), whether the fetch
 * failed, and whether it has settled.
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
    isError: Boolean(accession) && Boolean(error),
    isSettled: !accession || !isPending,
  };
}
