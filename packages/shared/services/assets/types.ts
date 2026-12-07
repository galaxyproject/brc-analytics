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

export type AssetPropertyValue = boolean | number | string | string[];

/**
 * One run of a producer for one assembly.
 */
export interface AssetBundle {
  bundle_id: string;
  files: AssetFile[];
  producer: { id: string; version: number };
  properties?: Record<string, AssetPropertyValue> | null;
  published_at: string;
  ro_crate: AssetFile;
  // compared_to is set only for a producer that compares two assemblies;
  // the API sends null for the others, while a manifest on disk leaves it out.
  subject: { assembly: string; compared_to?: string | null };
}

/**
 * One producer's bundles for an assembly, latest first. A producer that
 * compares assemblies has one entry per comparison, listed under both
 * accessions: every bundle in it compares `assembly` with `compared_to`, and
 * `side` says which of the two the requested accession is. Otherwise
 * `compared_to` is null and `side` is `assembly`.
 */
export interface ProducerBundles {
  assembly: string;
  bundles: AssetBundle[];
  compared_to: string | null;
  latest: string;
  producer: string;
  side: "assembly" | "compared_to";
}

/**
 * The bundles published for an assembly, by producer, plus display names for
 * the assemblies referenced in those bundles.
 */
export interface AssemblyAssetsResponse {
  accession: string;
  // Optional while an older backend could still be serving during a rollout.
  assembly_names?: Record<string, string>;
  producers: ProducerBundles[];
}
