import { BACKEND_URL } from "@repo/shared/config/api";
import { type AssemblyAssetsResponse } from "@repo/shared/services/assets/types";
import { type JBrowseConfig } from "./components/JBrowseView/types";
import {
  buildAssembly,
  buildTrack,
  latestBundles,
} from "./components/JBrowseView/utils";
import { type Download } from "./types";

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
      downloads.push({
        filename: file.filename,
        producer: bundle.producer.id,
        publishedAt: bundle.published_at,
        // stable_url is relative to the backend's host.
        url: `${BACKEND_URL}${file.stable_url}`,
      });
    }
  }
  const config =
    tracks.length > 0
      ? { assembly: buildAssembly(assets.accession), tracks }
      : undefined;
  return { config, downloads };
}
