import { type Download } from "@brc/views/EntityView/assembly/components/assets/types";
import { toDownload } from "@brc/views/EntityView/assembly/components/assets/utils";
import { buildAssembly } from "@brc/views/EntityView/assembly/components/jbrowse/utils";
import { type AssemblyAssetsResponse } from "@repo/shared/services/assets/types";
import { type JBrowseConfig } from "./components/JBrowseView/types";
import { buildTrack, latestBundles } from "./components/JBrowseView/utils";
import { type GenArkTracks } from "./genarkTracks";

/**
 * Each producer's latest bundle, split into what the genome browser shows
 * and what it offers as downloads: a JBrowse config with every file JBrowse
 * can show as a track over the assembly's UCSC GenArk reference, and every
 * other file plus each bundle's RO-Crate at their stable resolver URLs.
 * @param assets - The assembly's published bundles.
 * @returns The config, undefined when no latest bundle has a file JBrowse can
 * show, and the downloads.
 */
export function partitionLatest(assets: AssemblyAssetsResponse): {
  config?: JBrowseConfig;
  downloads: Download[];
} {
  const tracks: JBrowseConfig["tracks"] = [];
  const downloads: Download[] = [];
  for (const bundle of latestBundles(assets)) {
    for (const file of [...bundle.files, bundle.ro_crate]) {
      const track = buildTrack(bundle, file);
      if (track) {
        tracks.push(track);
        continue;
      }
      downloads.push(toDownload(bundle, file));
    }
  }
  const config =
    tracks.length > 0
      ? { assembly: buildAssembly(assets.accession), tracks }
      : undefined;
  return { config, downloads };
}

/**
 * Merge published Galaxy asset tracks with UCSC GenArk hub tracks into a
 * single JBrowse config. Published asset tracks always open by default; at
 * most one GenArk gene track opens alongside them, with the remaining GenArk
 * tracks available in JBrowse's track selector.
 * @param accession - The assembly's accession.
 * @param assetConfig - Config built from published Galaxy assets, if any.
 * @param genark - Curated UCSC GenArk tracks for the assembly.
 * @returns The combined JBrowse config, or undefined when there are no tracks.
 */
export function mergeBrowserConfig(
  accession: string,
  assetConfig: JBrowseConfig | undefined,
  genark: GenArkTracks
): JBrowseConfig | undefined {
  const assetTracks = assetConfig?.tracks ?? [];
  const tracks = [...assetTracks, ...genark.tracks];
  if (tracks.length === 0) return undefined;
  const defaultTrackIds = [
    ...assetTracks.map(({ trackId }) => trackId),
    ...genark.defaultTrackIds,
  ];
  return {
    assembly: assetConfig?.assembly ?? buildAssembly(accession),
    defaultTrackIds,
    tracks,
  };
}
