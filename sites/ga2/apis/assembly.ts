import type { ORGANISM_PLOIDY } from "@repo/shared/apis/schema-types";

export interface GA2AssemblyEntity {
  accession: string;
  annotationStatus: string | null;
  chromosomes: number | null;
  coverage: string | null;
  galaxyDatacacheUrl: string | null;
  gcPercent: number | null;
  geneModelUrl: string | null;
  image: ImageData | null;
  isRef: "No" | "Yes";
  length: number;
  level: string;
  lineageTaxonomyIds: string[];
  ncbiTaxonomyId: string;
  ploidy: ORGANISM_PLOIDY[];
  releaseDate: string;
  scaffoldCount: number | null;
  scaffoldL50: number | null;
  scaffoldN50: number | null;
  speciesTaxonomyId: string;
  strainName: string | null;
  taxonomicGroup: string[];
  taxonomicLevelClass: string | null;
  taxonomicLevelDomain: string | null;
  taxonomicLevelFamily: string | null;
  taxonomicLevelGenus: string | null;
  taxonomicLevelKingdom: string | null;
  taxonomicLevelOrder: string | null;
  taxonomicLevelPhylum: string | null;
  taxonomicLevelSpecies: string;
  taxonomicLevelStrain: string | null;
  thumbnailUrl: string | null;
  tolId: string;
  ucscBrowserUrl: string | null;
}

export interface ImageData {
  credit: string | null;
  license: string | null;
  sourceName: string | null;
  sourceUrl: string | null;
  url: string;
}
