import {
  type JBrowseAssembly,
  type UriLocation,
} from "@brc/views/EntityView/assembly/components/jbrowse/types";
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

// What a linear synteny view shows, which it reads again whenever it's set.
export interface LinearSyntenyInit {
  // One list of tracks per pair of neighbouring views.
  tracks: string[][];
  // Each row's own tracks, which its view opens with.
  views: { assembly: string; loc: string; tracks: string[] }[];
}

export interface LinearSyntenyViewSnapshot {
  init: LinearSyntenyInit;
}

export interface JBrowseSyntenyConfig {
  assemblies: JBrowseAssembly[];
  defaultSession: {
    name: string;
    // Pinned off: JBrowse otherwise takes it from a localStorage key that
    // any JBrowse app on the site can set, and its tiled layout needs a
    // fixed height.
    useWorkspaces: false;
    views: DotplotViewSnapshot[];
  };
  tracks: JBrowseSyntenyTrack[];
}

/**
 * The slice of a newly built JBrowse app that loading a view type needs.
 */
export interface SyntenyApp {
  pluginManager: {
    preloadSessionTypes: (sessionSnapshot: unknown) => Promise<void>;
  };
}

/**
 * The slice of a JBrowse app session that showing a pair needs.
 */
export interface SyntenySession {
  addView: (
    type: "LinearSyntenyView",
    snapshot: LinearSyntenyViewSnapshot
  ) => unknown;
  views: SyntenySessionView[];
}

export interface SyntenySessionView {
  // Set until a linear synteny view has opened what it was given.
  init?: LinearSyntenyInit;
  setInit?: (init: LinearSyntenyInit) => void;
  type: string;
  // A linear synteny view's rows, top first.
  views?: SyntenyRow[];
}

export interface SyntenyRow {
  navToLocString: (loc: string, assemblyName?: string) => Promise<void>;
}

export interface Props {
  comparison: Comparison;
  // Where JBrowse reads the PAF: a copy already fetched, or its Galaxy URL.
  pafLocation: string;
  // The pair to show in a linear synteny view under the dotplot, once
  // there is one.
  pair?: SequencePair;
}
