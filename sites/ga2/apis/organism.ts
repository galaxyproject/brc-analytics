import { type GA2AssemblyEntity, type ImageData } from "./assembly";

export interface GA2OrganismEntity {
  assemblyCount: number;
  assemblyTaxonomyIds: string[];
  genomes: GA2AssemblyEntity[];
  image: ImageData | null;
  maxScaffoldN50: number | null;
  ncbiTaxonomyId: string;
  taxonomicGroup: string[];
  taxonomicLevelClass: string | null;
  taxonomicLevelDomain: string | null;
  taxonomicLevelFamily: string | null;
  taxonomicLevelGenus: string | null;
  taxonomicLevelKingdom: string | null;
  taxonomicLevelOrder: string | null;
  taxonomicLevelPhylum: string | null;
  taxonomicLevelSpecies: string;
  thumbnailUrl: string | null;
  tolId: string;
}
