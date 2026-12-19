import { type Download } from "@brc/views/EntityView/assembly/components/assets/types";
import { toDownload } from "@brc/views/EntityView/assembly/components/assets/utils";
import { buildAssembly } from "@brc/views/EntityView/assembly/components/jbrowse/utils";
import { type AssemblyAssetsResponse } from "@repo/shared/services/assets/types";
import {
  type JBrowseConfig,
  type JBrowseTrack,
} from "./components/JBrowseView/types";
import { buildTrack, latestBundles } from "./components/JBrowseView/utils";
import { type GenArkTracks } from "./genarkTracks";

/**
 * Each producer's latest bundle, split into JBrowse tracks and non-track
 * downloads (including each bundle's RO-Crate at its stable resolver URL).
 * @param assets - The assembly's published bundles.
 * @returns The displayable tracks and the downloads.
 */
export function partitionLatest(assets: AssemblyAssetsResponse): {
  downloads: Download[];
  tracks: JBrowseTrack[];
} {
  const tracks: JBrowseTrack[] = [];
  const downloads: Download[] = [];
  for (const bundle of latestBundles(assets)) {
    const bundleTracks: JBrowseConfig["tracks"] = [];
    const bundleDownloads: Download[] = [];
    for (const file of [...bundle.files, bundle.ro_crate]) {
      const track = buildTrack(bundle, file);
      if (track) {
        bundleTracks.push(track);
        continue;
      }
      bundleDownloads.push(toDownload(bundle, file));
    }
    // Two-assembly comparisons with no linear track (e.g. genome-alignment PAF)
    // belong to the Synteny section, not the linear genome browser.
    if (bundle.subject.compared_to && bundleTracks.length === 0) continue;
    tracks.push(...bundleTracks);
    downloads.push(...bundleDownloads);
  }
  return { downloads, tracks };
}

/**
 * Merge published Galaxy asset tracks with UCSC GenArk hub tracks into a
 * single JBrowse config. Published asset tracks always open by default; at
 * most one GenArk gene track opens alongside them, with the remaining GenArk
 * tracks available in JBrowse's track selector.
 * @param accession - The assembly's accession.
 * @param assetTracks - Tracks built from published Galaxy assets.
 * @param genark - Curated UCSC GenArk tracks for the assembly.
 * @returns The combined JBrowse config, or undefined when there are no tracks.
 */
export function mergeBrowserConfig(
  accession: string,
  assetTracks: JBrowseTrack[],
  genark: GenArkTracks
): JBrowseConfig | undefined {
  const tracks = [...assetTracks, ...genark.tracks];
  if (tracks.length === 0) return undefined;
  const defaultTrackIds = [
    ...assetTracks.map(({ trackId }) => trackId),
    ...(genark.defaultTrack ? [genark.defaultTrack.trackId] : []),
  ];
  return {
    assembly: buildAssembly(accession),
    defaultTrackIds,
    tracks,
  };
}

/**
 * Stable React key for a JBrowseView instance so JBrowse remounts when the
 * assembly, registered tracks, or default visible tracks change.
 * @param config - The JBrowse config.
 * @returns A key encoding assembly, track list, and default track ids.
 */
export function configKey(config: JBrowseConfig): string {
  const trackIds = config.tracks.map(({ trackId }) => trackId).join(",");
  return `${config.assembly.name}::${trackIds}::${config.defaultTrackIds.join(",")}`;
}
