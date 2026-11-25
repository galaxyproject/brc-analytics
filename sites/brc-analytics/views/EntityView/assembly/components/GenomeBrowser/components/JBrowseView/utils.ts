import {
  type AssemblyAssetsResponse,
  type AssetBundle,
  type AssetFile,
} from "@repo/shared/services/assets/types";
import { buildHubFileUrl } from "@repo/shared/utils/galaxy-api/url-utils";
import {
  type JBrowseAssembly,
  type JBrowseTrack,
  type UriLocation,
} from "./types";

/**
 * Each producer's latest bundle.
 * @param assets - The assembly's published bundles.
 * @returns The bundle each producer names as its latest.
 */
export function latestBundles(assets: AssemblyAssetsResponse): AssetBundle[] {
  return assets.producers.flatMap(({ bundles, latest }) => {
    const bundle =
      bundles.find(({ bundle_id }) => bundle_id === latest) ?? bundles[0];
    return bundle ? [bundle] : [];
  });
}

/**
 * The JBrowse track for a published file, read from its direct Galaxy URL so
 * range requests skip the resolver's redirect.
 * @param bundle - The bundle that published the file.
 * @param file - The file.
 * @returns The track, or undefined for a file JBrowse can't show: any
 * datatype but BigWig or an indexed BAM.
 */
export function buildTrack(
  bundle: AssetBundle,
  file: AssetFile
): JBrowseTrack | undefined {
  const common = {
    assemblyNames: [bundle.subject.assembly],
    name: `${file.role} (${bundle.producer.id})`,
    trackId: `${bundle.bundle_id}-${file.role}`,
  };
  if (file.datatype === "bigwig")
    return {
      ...common,
      adapter: { bigWigLocation: uri(file.url), type: "BigWigAdapter" },
      type: "QuantitativeTrack",
    };
  if (file.datatype === "bam" && file.index)
    return {
      ...common,
      adapter: {
        bamLocation: uri(file.url),
        index: { indexType: "BAI", location: uri(file.index.url) },
        type: "BamAdapter",
      },
      type: "AlignmentsTrack",
    };
  return undefined;
}

/**
 * The JBrowse assembly for an accession: UCSC's 2bit, with its chromAlias
 * file so GenBank, RefSeq and UCSC sequence names all resolve.
 * @param accession - The assembly's accession.
 * @returns The assembly config.
 */
export function buildAssembly(accession: string): JBrowseAssembly {
  return {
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
function uri(url: string): UriLocation {
  return { locationType: "UriLocation", uri: url };
}
