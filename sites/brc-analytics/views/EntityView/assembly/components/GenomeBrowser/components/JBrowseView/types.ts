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
  | { bigWigLocation: UriLocation; type: "BigWigAdapter" }
  | {
      gffGzLocation: UriLocation;
      index: { indexType: "TBI"; location: UriLocation };
      type: "Gff3TabixAdapter";
    };

// A type, not an interface: JBrowse types its tracks as
// Record<string, unknown>, which an interface isn't assignable to.
export type JBrowseTrack = {
  adapter: JBrowseAdapter;
  assemblyNames: string[];
  category?: string[];
  name: string;
  trackId: string;
  type: "AlignmentsTrack" | "FeatureTrack" | "QuantitativeTrack";
};

export interface JBrowseConfig {
  assembly: JBrowseAssembly;
  defaultTrackIds: string[];
  tracks: JBrowseTrack[];
}

export interface Props {
  config: JBrowseConfig;
}
