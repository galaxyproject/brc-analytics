import { BACKEND_URL } from "@repo/shared/config/api";
import {
  type AssetBundle,
  type AssetFile,
  type ProducerBundles,
} from "@repo/shared/services/assets/types";
import { type Download } from "./types";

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
 * A published file as a download at its stable resolver URL.
 * @param bundle - The bundle that published it.
 * @param file - The file.
 * @returns The download.
 */
export function toDownload(bundle: AssetBundle, file: AssetFile): Download {
  return {
    filename: file.filename,
    producer: bundle.producer.id,
    publishedAt: bundle.published_at,
    // stable_url is relative to the backend's host.
    url: `${BACKEND_URL}${file.stable_url}`,
  };
}
