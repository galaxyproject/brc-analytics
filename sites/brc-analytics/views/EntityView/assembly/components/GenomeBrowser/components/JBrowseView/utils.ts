import { type createViewState } from "@jbrowse/react-linear-genome-view2";
import {
  type AssemblyAssetsResponse,
  type AssetBundle,
  type AssetFile,
  type ProducerBundles,
} from "@repo/shared/services/assets/types";
import { buildHubFileUrl } from "@repo/shared/utils/galaxy-api/url-utils";
import {
  type JBrowseAssembly,
  type JBrowseTrack,
  type UriLocation,
} from "./types";

/**
 * Each producer's latest bundle about this assembly alone. A comparison of
 * two assemblies belongs in a synteny view, not on a linear genome view.
 * @param assets - The assembly's published bundles.
 * @returns The bundle each such producer names as its latest.
 */
export function latestBundles(assets: AssemblyAssetsResponse): AssetBundle[] {
  return assets.producers
    .filter(({ compared_to }) => !compared_to)
    .flatMap((entry) => latestBundle(entry) ?? []);
}

/**
 * The bundle a producer entry names as its latest. The API always names one
 * of the bundles it lists, so there's no other to fall back on.
 * @param entry - One producer's bundles, or one comparison's.
 * @returns The latest bundle, or undefined for an entry with no bundles, or
 * none by that id.
 */
export function latestBundle(entry: ProducerBundles): AssetBundle | undefined {
  const { bundles, latest } = entry;
  return bundles.find(({ bundle_id }) => bundle_id === latest);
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
 * Show the assembly's first sequence in full, as the view's own "Open" button
 * would, rather than leaving the reader at JBrowse's location form: the site
 * doesn't know a sequence's name until JBrowse has read the 2bit.
 * @param state - The view state.
 * @param assemblyName - The assembly's name.
 */
export async function openFirstSequence(
  state: ReturnType<typeof createViewState>,
  assemblyName: string
): Promise<void> {
  try {
    const assembly =
      await state.session.assemblyManager.waitForAssembly(assemblyName);
    const first = assembly?.regions?.[0];
    if (first)
      await state.session.view.navToLocString(first.refName, assemblyName);
  } catch (error) {
    console.warn(`Couldn't open ${assemblyName} in the genome browser`, error);
  }
}

/**
 * A JBrowse location for a URL.
 * @param url - The URL.
 * @returns The location.
 */
export function uri(url: string): UriLocation {
  return { locationType: "UriLocation", uri: url };
}
