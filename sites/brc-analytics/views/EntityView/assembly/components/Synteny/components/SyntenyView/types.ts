import {
  type JBrowseAssembly,
  type UriLocation,
} from "@brc/views/EntityView/assembly/components/GenomeBrowser/components/JBrowseView/types";
import {
  type Comparison,
  type SequencePair,
} from "@brc/views/EntityView/assembly/components/Synteny/types";

/**
 * The slice of JBrowse 2's app config the synteny views use, as with the
 * genome browser's.
 */

// A type, not an interface, so it fits JBrowse's indexed track config.
export type JBrowseSyntenyTrack = {
  adapter: {
    pafLocation: UriLocation;
    queryAssembly: string;
    targetAssembly: string;
    type: "PAFAdapter";
  };
  assemblyNames: string[];
  name: string;
  trackId: string;
  type: "SyntenyTrack";
};

export interface DotplotViewSnapshot {
  init: { tracks: string[]; views: { assembly: string }[] };
  type: "DotplotView";
}

export interface LinearSyntenyViewSnapshot {
  // One list of tracks per pair of neighbouring views.
  init: { tracks: string[][]; views: { assembly: string; loc: string }[] };
  type: "LinearSyntenyView";
}

export interface JBrowseSyntenyConfig {
  assemblies: JBrowseAssembly[];
  defaultSession: {
    name: string;
    views: (DotplotViewSnapshot | LinearSyntenyViewSnapshot)[];
  };
  tracks: JBrowseSyntenyTrack[];
}

export interface Props {
  comparison: Comparison;
  // Show this pair in a linear synteny view; without one, a whole-genome
  // dotplot.
  pair?: SequencePair;
}
