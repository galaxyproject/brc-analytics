import {
  type AssetBundle,
  type AssetFile,
} from "@repo/shared/services/assets/types";

export interface Props {
  accession: string;
  // Display names of assemblies the page may compare with, by accession.
  assemblyNames: Record<string, string>;
}

/**
 * One of the two assemblies in a comparison.
 */
export interface ComparedAssembly {
  accession: string;
  name?: string;
}

/**
 * A published comparison of this page's assembly with another: the latest
 * bundle of one comparison entry, and its PAF.
 */
export interface Comparison {
  bundle: AssetBundle;
  other: ComparedAssembly;
  paf: AssetFile;
  self: ComparedAssembly;
  // Which of the bundle's two assemblies this page's is: its `assembly`,
  // which the PAF has as the target, or its `compared_to`, the query.
  side: "assembly" | "compared_to";
}

/**
 * A sequence as the PAF names it.
 */
export interface Sequence {
  length: number;
  name: string;
}

/**
 * One sequence of each assembly, to show side by side.
 */
export interface SequencePair {
  other: string;
  self: string;
}

/**
 * What a comparison's PAF aligns, from this page's side.
 */
export interface PafSummary {
  // Matching bases between each pair, by this assembly's sequence, then the
  // other's.
  matches: Map<string, Map<string, number>>;
  // Each assembly's aligned sequences, longest first.
  other: Sequence[];
  self: Sequence[];
}
