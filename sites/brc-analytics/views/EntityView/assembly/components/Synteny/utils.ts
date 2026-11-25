import { latestBundle } from "@brc/views/EntityView/assembly/components/GenomeBrowser/components/JBrowseView/utils";
import { type Download } from "@brc/views/EntityView/assembly/components/GenomeBrowser/types";
import { BACKEND_URL } from "@repo/shared/config/api";
import { type AssemblyAssetsResponse } from "@repo/shared/services/assets/types";
import {
  type ComparedAssembly,
  type Comparison,
  type PafSummary,
  type Sequence,
  type SequencePair,
} from "./types";

/**
 * The comparisons published for an assembly: each comparison entry's latest
 * bundle that has a PAF, from the assembly's side, whichever side of the
 * comparison it is.
 * @param assets - The assembly's published bundles.
 * @param assemblyNames - Display names by accession.
 * @returns The comparisons, in the API's order.
 */
export function listComparisons(
  assets: AssemblyAssetsResponse,
  assemblyNames: Record<string, string>
): Comparison[] {
  return assets.producers.flatMap((entry) => {
    const { assembly, compared_to, side } = entry;
    if (!compared_to) return [];
    const bundle = latestBundle(entry);
    const paf = bundle?.files.find(({ datatype }) => datatype === "paf");
    if (!bundle || !paf) return [];
    const [self, other] =
      side === "assembly" ? [assembly, compared_to] : [compared_to, assembly];
    return [
      {
        bundle,
        other: named(other, assemblyNames),
        paf,
        self: named(self, assemblyNames),
        side,
      },
    ];
  });
}

/**
 * An assembly's label: its name and accession, or just the accession.
 * @param assembly - The assembly.
 * @returns The label.
 */
export function assemblyLabel(assembly: ComparedAssembly): string {
  return assembly.name
    ? `${assembly.name} (${assembly.accession})`
    : assembly.accession;
}

/**
 * A comparison's label in the picker: the other assembly's, plus which way
 * the alignment runs when both directions of the pair are published, since
 * those are separate bundles.
 * @param comparison - The comparison.
 * @param comparisons - Every comparison the picker lists.
 * @returns The label.
 */
export function comparisonLabel(
  comparison: Comparison,
  comparisons: Comparison[]
): string {
  const label = assemblyLabel(comparison.other);
  const both = comparisons.some(
    (c) => c !== comparison && c.other.accession === comparison.other.accession
  );
  if (!both) return label;
  return comparison.side === "assembly"
    ? `${label}, aligned to this assembly`
    : `${label}, with this assembly aligned to it`;
}

/**
 * An assembly's short name, for JBrowse's own labels, which have little
 * room: its name, or its accession when it has none. The section's pickers
 * give the accession alongside.
 * @param assembly - The assembly.
 * @returns The short name.
 */
export function assemblyShortName(assembly: ComparedAssembly): string {
  return assembly.name ?? assembly.accession;
}

/**
 * Summarize a PAF from this page's side: each assembly's aligned sequences,
 * and how many bases match between each pair.
 * @param text - The PAF.
 * @param side - Which of the comparison's assemblies this page's is: the
 * bundle's `assembly`, the PAF's target, or its `compared_to`, the query.
 * @returns The summary.
 */
export function summarizePaf(
  text: string,
  side: Comparison["side"]
): PafSummary {
  const self = new Map<string, number>();
  const other = new Map<string, number>();
  const matches = new Map<string, Map<string, number>>();
  for (const line of text.split("\n")) {
    const columns = line.split("\t");
    if (columns.length < 12) continue;
    const query = { length: Number(columns[1]), name: columns[0] };
    const target = { length: Number(columns[6]), name: columns[5] };
    const [mine, theirs] =
      side === "assembly" ? [target, query] : [query, target];
    self.set(mine.name, mine.length);
    other.set(theirs.name, theirs.length);
    const byOther = matches.get(mine.name) ?? new Map<string, number>();
    byOther.set(
      theirs.name,
      (byOther.get(theirs.name) ?? 0) + Number(columns[9])
    );
    matches.set(mine.name, byOther);
  }
  return { matches, other: longestFirst(other), self: longestFirst(self) };
}

/**
 * The other assembly's sequences, ordered by how many bases match the given
 * one of this assembly's, then by length.
 * @param summary - The PAF summary.
 * @param self - The name of one of this assembly's sequences.
 * @returns The other assembly's sequences, best match first.
 */
export function rankPartners(summary: PafSummary, self: string): Sequence[] {
  const matches = summary.matches.get(self);
  const matching = (name: string): number => matches?.get(name) ?? 0;
  return [...summary.other].sort(
    (a, b) => matching(b.name) - matching(a.name) || b.length - a.length
  );
}

/**
 * The pair a linear synteny view opens on: this assembly's longest aligned
 * sequence, and the other's sequence with the most bases matching it.
 * @param summary - The PAF summary.
 * @returns The pair, or undefined for a PAF that aligns nothing.
 */
export function defaultPair(summary: PafSummary): SequencePair | undefined {
  const self = summary.self[0]?.name;
  if (self === undefined) return undefined;
  const other = rankPartners(summary, self)[0]?.name;
  return other === undefined ? undefined : { other, self };
}

/**
 * A comparison's PAF and RO-Crate, at their stable resolver URLs.
 * @param comparison - The comparison.
 * @returns The downloads.
 */
export function buildComparisonDownloads(comparison: Comparison): Download[] {
  const { bundle, paf } = comparison;
  return [paf, bundle.ro_crate].map((file) => ({
    filename: file.filename,
    producer: bundle.producer.id,
    publishedAt: bundle.published_at,
    // stable_url is relative to the backend's host.
    url: `${BACKEND_URL}${file.stable_url}`,
  }));
}

/**
 * An assembly with its display name, if it has one.
 * @param accession - The assembly's accession.
 * @param assemblyNames - Display names by accession.
 * @returns The assembly.
 */
function named(
  accession: string,
  assemblyNames: Record<string, string>
): ComparedAssembly {
  const name = assemblyNames[accession];
  return name ? { accession, name } : { accession };
}

/**
 * Sequences, longest first.
 * @param lengths - Sequence lengths by name.
 * @returns The sequences.
 */
function longestFirst(lengths: Map<string, number>): Sequence[] {
  return [...lengths]
    .map(([name, length]) => ({ length, name }))
    .sort((a, b) => b.length - a.length);
}

/**
 * A sequence length, in the largest unit that keeps it at one or more.
 * @param length - The length in bases.
 * @returns The length, e.g. "2.03 Mb".
 */
export function formatLength(length: number): string {
  if (length >= 1e6) return `${(length / 1e6).toFixed(2)} Mb`;
  if (length >= 1e3) return `${(length / 1e3).toFixed(1)} kb`;
  return `${length} bp`;
}
