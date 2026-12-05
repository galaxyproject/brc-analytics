import {
  type JBrowseAssembly,
  type UriLocation,
} from "@brc/views/EntityView/assembly/components/jbrowse/types";

/**
 * The slice of JBrowse 2's config the genome browser's tracks use, beside
 * the assembly shared with the synteny views.
 */

export type JBrowseAdapter =
  | {
      bamLocation: UriLocation;
      index: { indexType: "BAI"; location: UriLocation };
      type: "BamAdapter";
    }
  | {
      bigBedLocation: UriLocation;
      disableGeneHeuristic?: boolean;
      type: "BigBedAdapter";
    }
  | { bigWigLocation: UriLocation; type: "BigWigAdapter" };

export interface JBrowseTrack {
  adapter: JBrowseAdapter;
  assemblyNames: string[];
  category?: string[];
  name: string;
  trackId: string;
  type: "AlignmentsTrack" | "FeatureTrack" | "QuantitativeTrack";
}

export interface JBrowseConfig {
  assembly: JBrowseAssembly;
  defaultTrackIds?: string[];
  tracks: JBrowseTrack[];
}

export interface Props {
  config: JBrowseConfig;
}
