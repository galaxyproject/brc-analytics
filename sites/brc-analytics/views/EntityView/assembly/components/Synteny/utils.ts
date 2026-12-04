import { type Download } from "@brc/views/EntityView/assembly/components/assets/types";
import {
  latestBundle,
  toDownload,
} from "@brc/views/EntityView/assembly/components/assets/utils";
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
 * @throws {PafError} For a line it can't read.
 */
export function summarizePaf(
  text: string,
  side: Comparison["side"]
): PafSummary {
  const summarizer = pafSummarizer(side);
  summarizer.add(text);
  return summarizer.finish();
}

/**
 * Read a PAF as it arrives, summarizing it a piece at a time rather than
 * holding all of its text, and keep its bytes so JBrowse can read this copy
 * instead of fetching the file again.
 * @param body - The PAF's response body.
 * @param side - Which of the comparison's assemblies this page's is.
 * @returns The PAF's bytes and its summary.
 * @throws {PafError} For a line it can't read.
 */
export async function readPaf(
  body: ReadableStream<Uint8Array>,
  side: Comparison["side"]
): Promise<{ blob: Blob; summary: PafSummary }> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  const summarizer = pafSummarizer(side);
  const chunks: BlobPart[] = [];
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value as Uint8Array<ArrayBuffer>);
    summarizer.add(decoder.decode(value, { stream: true }));
  }
  summarizer.add(decoder.decode());
  return { blob: new Blob(chunks), summary: summarizer.finish() };
}

/**
 * A PAF line the summary can't read. The PAF is file content, so a bad line
 * is refused rather than skipped or read as NaN, which would draw part of
 * the comparison as if it were all of it.
 */
export class PafError extends Error {
  /**
   * The error for one line.
   * @param line - The line's number, from 1.
   * @param problem - What's wrong with it.
   */
  constructor(line: number, problem: string) {
    super(`line ${line} ${problem}`);
    this.name = "PafError";
  }
}

/**
 * A PAF summary built from its text in pieces, which may end mid-line.
 * @param side - Which of the comparison's assemblies this page's is.
 * @returns A summarizer to add text to, then finish.
 */
function pafSummarizer(side: Comparison["side"]): {
  add: (text: string) => void;
  finish: () => PafSummary;
} {
  const self = new Map<string, number>();
  const other = new Map<string, number>();
  const matches = new Map<string, Map<string, number>>();
  // The start of a line whose end hasn't arrived yet.
  let partial = "";
  // The number of the last line read, counting blank ones.
  let lineNumber = 0;
  const addLine = (line: string): void => {
    lineNumber += 1;
    if (line === "") return;
    const columns = line.split("\t");
    if (columns.length < 12)
      throw new PafError(
        lineNumber,
        `has ${columns.length} columns, not the 12 a PAF line has`
      );
    const count = (index: number, label: string): number => {
      if (!/^\d+$/.test(columns[index]))
        throw new PafError(
          lineNumber,
          `has a ${label} that isn't a whole number`
        );
      return Number(columns[index]);
    };
    const query = { length: count(1, "query length"), name: columns[0] };
    const target = { length: count(6, "target length"), name: columns[5] };
    // minimap2 also writes secondary alignments (tp:A:S), one for each other
    // place a repeat fits; their bases are already counted where it fits
    // best, so adding them again could match more bases than a sequence has.
    // Their column is still checked, as a malformed line is malformed either
    // way.
    const counted = count(9, "matching bases");
    const matching = columns.slice(12).includes("tp:A:S") ? 0 : counted;
    const [mine, theirs] =
      side === "assembly" ? [target, query] : [query, target];
    self.set(mine.name, mine.length);
    other.set(theirs.name, theirs.length);
    const byOther = matches.get(mine.name) ?? new Map<string, number>();
    byOther.set(theirs.name, (byOther.get(theirs.name) ?? 0) + matching);
    matches.set(mine.name, byOther);
  };
  return {
    add: (text): void => {
      const lines = (partial + text).split("\n");
      partial = lines.pop() ?? "";
      lines.forEach(addLine);
    },
    finish: (): PafSummary => {
      addLine(partial);
      partial = "";
      return { matches, other: longestFirst(other), self: longestFirst(self) };
    },
  };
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
  // A partner joined only by secondary alignments has no matching bases but
  // still aligns, so it goes before one that doesn't.
  const aligned = (name: string): number => (matches?.has(name) ? 1 : 0);
  return [...summary.other].sort(
    (a, b) =>
      matching(b.name) - matching(a.name) ||
      aligned(b.name) - aligned(a.name) ||
      b.length - a.length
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
  return [paf, bundle.ro_crate].map((file) => toDownload(bundle, file));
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
