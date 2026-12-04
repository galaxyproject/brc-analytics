/**
 * The slice of JBrowse 2's config that every asset view builds: an assembly
 * over its UCSC GenArk reference, and the locations it reads from. JBrowse's
 * own types are derived from its state tree and too broad to build against.
 */

export interface UriLocation {
  locationType: "UriLocation";
  uri: string;
}

export interface JBrowseAssembly {
  displayName?: string;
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
