export type SelectionPropertyValue = boolean | number | string | string[];

export interface HyphaeonSite {
  hyphaeonLrt: number;
  isInvariable: boolean;
  pValue: number;
  qValue: number;
  site: number;
}

export interface HyphaeonDrivingSpecies {
  consensusAa: string;
  consensusCodon: string;
  deltaLrt: number;
  meanPatristicDepth: number | null;
  observedAa: string;
  observedCodon: string;
  pctSignalExplained: number;
  taxon: string;
  taxonIndex: number;
}

export interface HyphaeonSelectionTiming {
  evolutionaryEpoch: string;
  modeOfAdaptation: string;
  treeDepthRatio: number | null;
  weightedPatristicDepth: number | null;
}

export interface HyphaeonSiteAttribution {
  consensusAa: string;
  consensusCodon: string;
  drivingSpecies: HyphaeonDrivingSpecies[];
  numMutatedTaxa: number;
  predictedLrt: number;
  site0Indexed: number;
  site1Indexed: number;
  whenSelectionOccurred: HyphaeonSelectionTiming | null;
}

export interface HyphaeonDownloads {
  msaFasta?: string | null;
  reportCsv: string | null;
  reportJson: string;
  roCrate: string;
}

export interface OrthogroupMemberGene {
  assembly: string;
  geneUid?: string | null;
  inGeneCatalog?: boolean;
  locusTag: string;
  taxon?: string | null;
}

export interface HyphaeonSelectionReport {
  artifactsMasked: Record<string, unknown>[];
  assembly: string;
  attributionEnabled: boolean;
  attributions: Record<string, HyphaeonSiteAttribution>;
  bundleId: string;
  codonCount: number;
  downloads: HyphaeonDownloads;
  filterEnabled: boolean;
  geneUid: string;
  locusTag: string;
  memberGenes?: OrthogroupMemberGene[];
  orthogroupClass?: string | null;
  orthogroupId?: string | null;
  panelId?: string | null;
  panelTitle?: string | null;
  producerVersion: number;
  properties: Record<string, SelectionPropertyValue>;
  publishedAt: string;
  runtimeSec: number | null;
  sites: HyphaeonSite[];
  taxaCount: number;
}

export interface AssemblySelectionGene {
  assembly: string;
  bundleId: string;
  downloads: HyphaeonDownloads;
  geneUid: string;
  locusTag: string;
  producerVersion: number;
  properties: Record<string, SelectionPropertyValue>;
  publishedAt: string;
}

export interface AssemblySelectionResponse {
  accession: string;
  genes: AssemblySelectionGene[];
}
