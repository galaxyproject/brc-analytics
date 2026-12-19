import { buildHubFileUrl } from "@repo/shared/utils/galaxy-api/url-utils";
import { type JBrowseAssembly, type UriLocation } from "./types";

/**
 * The JBrowse assembly for an accession: UCSC's 2bit, with its chromAlias
 * file so GenBank, RefSeq and UCSC sequence names all resolve.
 * @param accession - The assembly's accession, which is also its JBrowse name.
 * @param displayName - What JBrowse labels it with, if not the accession.
 * @returns The assembly config.
 */
export function buildAssembly(
  accession: string,
  displayName?: string
): JBrowseAssembly {
  return {
    ...(displayName ? { displayName } : {}),
    name: accession,
    refNameAliases: {
      adapter: {
        location: uri(buildHubFileUrl(accession, "chromAlias.txt")),
        type: "RefNameAliasAdapter",
      },
    },
    sequence: {
      adapter: {
        twoBitLocation: uri(buildHubFileUrl(accession, "2bit")),
        type: "TwoBitAdapter",
      },
      trackId: `${accession}-reference`,
      type: "ReferenceSequenceTrack",
    },
  };
}

/**
 * A JBrowse location for a URL.
 * @param url - The URL.
 * @returns The location.
 */
export function uri(url: string): UriLocation {
  return { locationType: "UriLocation", uri: url };
}
