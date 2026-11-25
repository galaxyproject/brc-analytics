import {
  buildAssembly,
  uri,
} from "@brc/views/EntityView/assembly/components/GenomeBrowser/components/JBrowseView/utils";
import {
  type Comparison,
  type SequencePair,
} from "@brc/views/EntityView/assembly/components/Synteny/types";
import { assemblyLabel } from "@brc/views/EntityView/assembly/components/Synteny/utils";
import {
  type DotplotViewSnapshot,
  type JBrowseSyntenyConfig,
  type JBrowseSyntenyTrack,
  type LinearSyntenyViewSnapshot,
} from "./types";

/**
 * The JBrowse app config for one comparison: both assemblies over their UCSC
 * GenArk references, the comparison's PAF as a synteny track, and a session
 * with either a whole-genome dotplot or, given a sequence pair, a linear
 * synteny view of it. This page's assembly is on the dotplot's x axis and on
 * top of the linear view, whichever side of the comparison it is.
 * @param comparison - The comparison.
 * @param pair - The sequences to show in a linear synteny view, if any.
 * @returns The config.
 */
export function buildSyntenyConfig(
  comparison: Comparison,
  pair?: SequencePair
): JBrowseSyntenyConfig {
  const { other, self } = comparison;
  const track = buildSyntenyTrack(comparison);
  const view: DotplotViewSnapshot | LinearSyntenyViewSnapshot = pair
    ? {
        init: {
          tracks: [[track.trackId]],
          views: [
            { assembly: self.accession, loc: pair.self },
            { assembly: other.accession, loc: pair.other },
          ],
        },
        type: "LinearSyntenyView",
      }
    : {
        init: {
          tracks: [track.trackId],
          views: [{ assembly: self.accession }, { assembly: other.accession }],
        },
        type: "DotplotView",
      };
  return {
    assemblies: [self, other].map((assembly) =>
      buildAssembly(assembly.accession, assemblyLabel(assembly))
    ),
    defaultSession: {
      name: `${assemblyLabel(self)} vs ${assemblyLabel(other)}`,
      views: [view],
    },
    tracks: [track],
  };
}

/**
 * The comparison's PAF as a synteny track, read from its direct Galaxy URL.
 * The producer aligns the compared assembly (the PAF's query) to the
 * bundle's assembly (its target), whichever page shows it.
 * @param comparison - The comparison.
 * @returns The track.
 */
export function buildSyntenyTrack(comparison: Comparison): JBrowseSyntenyTrack {
  const { bundle, other, paf, self, side } = comparison;
  const [target, query] =
    side === "assembly"
      ? [self.accession, other.accession]
      : [other.accession, self.accession];
  return {
    adapter: {
      pafLocation: uri(paf.url),
      queryAssembly: query,
      targetAssembly: target,
      type: "PAFAdapter",
    },
    assemblyNames: [query, target],
    name: `${paf.role} (${bundle.producer.id})`,
    trackId: bundle.bundle_id,
    type: "SyntenyTrack",
  };
}
