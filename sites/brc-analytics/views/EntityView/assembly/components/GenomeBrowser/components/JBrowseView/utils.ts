import { latestBundle } from "@brc/views/EntityView/assembly/components/assets/utils";
import { uri } from "@brc/views/EntityView/assembly/components/jbrowse/utils";
import { type createViewState } from "@jbrowse/react-linear-genome-view2";
import {
  type AssemblyAssetsResponse,
  type AssetBundle,
  type AssetFile,
} from "@repo/shared/services/assets/types";
import { type JBrowseTrack } from "./types";

/**
 * Each producer's latest bundle that belongs on this assembly's linear genome
 * view: any single-assembly producer, plus any two-assembly producer on its
 * target (`side === "assembly"`) page whose latest bundle carries a track
 * JBrowse's linear view can display (e.g. projected GFF3 annotations, not
 * PAF synteny comparisons).
 * @param assets - The assembly's published bundles.
 * @returns The bundle each such producer names as its latest.
 */
export function latestBundles(assets: AssemblyAssetsResponse): AssetBundle[] {
  return assets.producers.flatMap((entry) => {
    const bundle = latestBundle(entry);
    if (!bundle) return [];
    if (!entry.compared_to) return [bundle];
    if (entry.side !== "assembly") return [];
    return bundle.files.some((file) => buildTrack(bundle, file) !== undefined)
      ? [bundle]
      : [];
  });
}

/**
 * The JBrowse track for a published file, read from its direct Galaxy URL so
 * range requests skip the resolver's redirect.
 * @param bundle - The bundle that published the file.
 * @param file - The file.
 * @returns The track, or undefined for a file JBrowse can't show: any
 * datatype but BigBed, BigWig, indexed BAM, or tabix-indexed GFF3.
 */
export function buildTrack(
  bundle: AssetBundle,
  file: AssetFile
): JBrowseTrack | undefined {
  const donor = bundle.subject.compared_to;
  const label = donor
    ? `${file.role} from ${donor} (${bundle.producer.id})`
    : `${file.role} (${bundle.producer.id})`;
  const common = {
    assemblyNames: [bundle.subject.assembly],
    name: label,
    trackId: `${bundle.bundle_id}-${file.role}`,
  };
  if (file.datatype === "bigbed")
    return {
      ...common,
      adapter: { bigBedLocation: uri(file.url), type: "BigBedAdapter" },
      type: "FeatureTrack",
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
  if (file.datatype === "gff_tabix.gz" && file.index)
    return {
      ...common,
      adapter: {
        gffGzLocation: uri(file.url),
        index: { indexType: "TBI", location: uri(file.index.url) },
        type: "Gff3TabixAdapter",
      },
      type: "FeatureTrack",
    };
  return undefined;
}

// Cap the opening view so gene and feature tracks render immediately on
// multi-megabase chromosomes instead of hitting JBrowse's density cutoff.
const MAX_INITIAL_WINDOW_BP = 250_000;

/**
 * Show the assembly's first sequence rather than leaving the reader at
 * JBrowse's location form: the site doesn't know a sequence's name until
 * JBrowse has read the 2bit. Longer sequences open on their first 250 kb so
 * feature tracks render right away without asking the user to zoom in.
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
    if (!first) return;
    const start = first.start ?? 0;
    const length = typeof first.end === "number" ? first.end - start : null;
    const loc =
      length !== null && length > MAX_INITIAL_WINDOW_BP
        ? `${first.refName}:${start + 1}..${start + MAX_INITIAL_WINDOW_BP}`
        : first.refName;
    await state.session.view.navToLocString(loc, assemblyName);
  } catch (error) {
    console.warn(`Couldn't open ${assemblyName} in the genome browser`, error);
  }
}
