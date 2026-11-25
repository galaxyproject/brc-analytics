import { BACKEND_URL } from "@repo/shared/config/api";
import { type AssemblyAssetsResponse } from "@repo/shared/services/assets/types";
import { buildTrack, latestBundles } from "./components/JBrowseView/utils";
import { type Download } from "./types";

/**
 * The files in each producer's latest bundle that the genome browser can't
 * show, and each bundle's RO-Crate, at their stable resolver URLs.
 * @param assets - The assembly's published bundles.
 * @returns The downloads.
 */
export function buildDownloads(assets: AssemblyAssetsResponse): Download[] {
  return latestBundles(assets).flatMap((bundle) =>
    [...bundle.files, bundle.ro_crate]
      .filter((file) => !buildTrack(bundle, file))
      .map((file) => ({
        filename: file.filename,
        producer: bundle.producer.id,
        publishedAt: bundle.published_at,
        // stable_url is relative to the backend's host.
        url: `${BACKEND_URL}${file.stable_url}`,
      }))
  );
}
