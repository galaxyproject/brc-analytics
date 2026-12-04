/**
 * The asset API's records, as `GET /api/v1/assets/assemblies/{accession}`
 * returns them (backend/api/app/models/assets.py). Only the fields the site
 * reads are typed.
 */

/**
 * A published file's index, e.g. a BAM's BAI.
 */
export interface AssetIndexFile {
  filename: string;
  // Host-relative resolver URL, which redirects to `url`.
  stable_url: string;
  // The file's direct Galaxy URL.
  url: string;
}

/**
 * A file a bundle published, at its direct Galaxy URL and its resolver URL.
 */
export interface AssetFile {
  datatype: string;
  filename: string;
  index: AssetIndexFile | null;
  role: string;
  size: number;
  stable_url: string;
  url: string;
}

/**
 * One run of a producer for one assembly.
 */
export interface AssetBundle {
  bundle_id: string;
  files: AssetFile[];
  producer: { id: string; version: number };
  published_at: string;
  ro_crate: AssetFile;
  subject: { assembly: string };
}

/**
 * One producer's bundles for an assembly, latest first.
 */
export interface ProducerBundles {
  bundles: AssetBundle[];
  latest: string;
  producer: string;
}

/**
 * The bundles published for an assembly, by producer.
 */
export interface AssemblyAssetsResponse {
  accession: string;
  producers: ProducerBundles[];
}
