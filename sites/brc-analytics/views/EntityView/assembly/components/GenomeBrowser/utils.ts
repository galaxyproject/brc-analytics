import { type Download } from "@brc/views/EntityView/assembly/components/assets/types";
import { toDownload } from "@brc/views/EntityView/assembly/components/assets/utils";
import { buildAssembly } from "@brc/views/EntityView/assembly/components/jbrowse/utils";
import { type AssemblyAssetsResponse } from "@repo/shared/services/assets/types";
import { type JBrowseConfig } from "./components/JBrowseView/types";
import { buildTrack, latestBundles } from "./components/JBrowseView/utils";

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
  const config =
    tracks.length > 0
      ? { assembly: buildAssembly(assets.accession), tracks }
      : undefined;
  return { config, downloads };
}
