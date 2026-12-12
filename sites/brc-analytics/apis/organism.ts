import { type BRCDataCatalogGenome } from "./assembly";
import { type OUTBREAK_PRIORITY } from "./schema-types";

export interface BRCDataCatalogOrganism {
  assemblyCount: number;
  assemblyTaxonomyIds: string[];
  genomes: BRCDataCatalogGenome[];
  ncbiTaxonomyId: string;
  otherNames: string[];
  otherTaxa: string[] | null;
  priority: OUTBREAK_PRIORITY | null;
  priorityPathogenName: string | null;
  taxonomicGroup: string[];
  taxonomicLevelClass: string | null;
  taxonomicLevelDomain: string | null;
  taxonomicLevelFamily: string | null;
  taxonomicLevelGenus: string | null;
  taxonomicLevelIsolate: string[];
  taxonomicLevelKingdom: string | null;
  taxonomicLevelOrder: string | null;
  taxonomicLevelPhylum: string | null;
  taxonomicLevelRealm: string | null;
  taxonomicLevelSerotype: string[];
  taxonomicLevelSpecies: string;
  taxonomicLevelStrain: string[];
}
