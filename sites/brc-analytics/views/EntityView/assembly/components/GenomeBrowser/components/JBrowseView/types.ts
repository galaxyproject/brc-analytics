import { type AssemblyAssetsResponse } from "@repo/shared/services/assets/types";

/**
 * The slice of JBrowse 2's config the asset tracks use. JBrowse's own types
 * are derived from its state tree and too broad to build against.
 */

export interface UriLocation {
  locationType: "UriLocation";
  uri: string;
}

export interface JBrowseAssembly {
  name: string;
  refNameAliases: {
    adapter: { location: UriLocation; type: "RefNameAliasAdapter" };
  };
  sequence: {
    adapter: { twoBitLocation: UriLocation; type: "TwoBitAdapter" };
    trackId: string;
    type: "ReferenceSequenceTrack";
  };
}

export type JBrowseAdapter =
  | {
      bamLocation: UriLocation;
      index: { indexType: "BAI"; location: UriLocation };
      type: "BamAdapter";
    }
  | { bigWigLocation: UriLocation; type: "BigWigAdapter" };

export interface JBrowseTrack {
  adapter: JBrowseAdapter;
  assemblyNames: string[];
  name: string;
  trackId: string;
  type: "AlignmentsTrack" | "QuantitativeTrack";
}

export interface JBrowseConfig {
  assembly: JBrowseAssembly;
  tracks: JBrowseTrack[];
}

export interface Props {
  assets: AssemblyAssetsResponse;
}
